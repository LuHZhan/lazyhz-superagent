"""管理独立的权限解析回合、批次回执与只读恢复。"""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import partial

from ..db.delivery_dao import DeliveryDAO
from ..db.event_dao import EventDAO
from ..db.permission_dao import PermissionBatch, PermissionDAO
from ..db.store import Store
from ..db.task_dao import TaskDAO
from ..db.task_views import build_task_view
from ..errors import BackendError
from ..observability import TraceSink, trace_emit_safe
from ..workers.permissions import PermissionResult
from ..workers.runtime import DeliveryUncertain
from ..workers.tools import WorkerIdentity
from ..workers.worker import Workers
from .models import Run
from .rules import get_block_reason
from .trace_timing import TraceTaskTiming
from .workspaces import TaskWorkspaces


@dataclass(frozen=True)
class PermissionResolution:
    """在开始、提交和核对时确认权限批次仍属于同一运行。"""

    store: Store
    workers: Workers
    workspaces: TaskWorkspaces
    trace_timing: TraceTaskTiming
    trace: TraceSink | None

    def _save_permission_session(
        self,
        run: Run,
        batch_id: str,
        session_id: str,
        turn_id: str | None = None,
    ) -> None:
        """先绑定权限会话，再记录投递回执，避免暂停后误发或重发。

        Args:
            run: 权限解析所属的执行。
            batch_id: 待投递批次。
            session_id: 独立权限会话。
            turn_id: 后端确认投递后返回的回合 ID。

        Raises:
            BackendError: 会话标识错误或任务已暂停。
            DeliveryUncertain: 投递回执中的回合标识不可用。
        """
        if not isinstance(session_id, str) or not session_id.strip():
            raise BackendError("权限解析缺少有效会话标识")
        if turn_id is not None and (not isinstance(turn_id, str) or not turn_id.strip()):
            raise DeliveryUncertain("权限解析回合标识无效")
        with self.store.transaction() as db:
            current = PermissionDAO.get_batch(db, batch_id)
            task = TaskDAO.get_by_id(db, run.task["id"])
            if current["native_session"] and current["native_session"] != session_id:
                raise BackendError("权限解析会话不匹配")
            if task["run_id"] != run.id or (turn_id is None and task["status"] != "running"):
                raise BackendError("任务已暂停，停止权限解析投递")
            PermissionDAO.save_batch_session(db, batch_id, session_id, turn_id)
        trace_emit_safe(
            self.trace,
            "permission.session",
            component="permission_interpreter",
            task_id=run.task["id"],
            run_id=run.id,
            session_id=session_id,
            turn_id=turn_id,
            data={"batchId": batch_id},
        )

    def resolve(self, run: Run) -> bool:
        """在工作区操作前单独解析用户指令，并处理未确认的投递。

        Args:
            run: 刚领取的任务执行。

        Returns:
            当前执行能否继续使用工作区工具。
        """
        with self.store.transaction() as db:
            row = TaskDAO.get_by_id(db, run.task["id"])
            if row["run_id"] != run.id:
                return False
            if row["status"] != "running":
                # 领取后可能发生暂停或重开，释放过期尝试才能领取后续指令。
                EventDAO.set_run_state(db, row["id"], run.id, "superseded", expected="running")
                TaskDAO.release_run(db, row["id"])
                return False
            try:
                # 已受理的任务可能在等待期间被禁用，准备工作区之前也要检查。
                if self.workers.ensure_active:
                    self.workers.ensure_active(WorkerIdentity.from_task(run.task))
                batch = self.workspaces.permissions.begin(db, row, run.id)
            except (BackendError, ValueError) as error:
                EventDAO.set_run_state(db, row["id"], run.id, "ready")
                TaskDAO.end_run(db, row["id"], status="failed", error=f"权限解析未发送：{error}")
                return False
        if batch is None:
            return True
        completed = False
        trace_emit_safe(
            self.trace,
            "permission.started",
            component="permission_interpreter",
            task_id=run.task["id"],
            run_id=run.id,
            data={"batchId": batch["id"], "context": json.loads(batch["context"])},
        )

        save_permission = partial(self._save_permission_session, run, batch["id"])
        try:
            # 解析回合使用独立身份，既不接收 BUG 描述，也不继承执行会话及历史。
            assignment = WorkerIdentity.from_task(run.task).as_assignment()
            interpreter = self.workers.get(assignment).interpret_permissions
            value = interpreter(assignment, json.loads(batch["context"]), save_permission)
            completed = True
            proceed, question = self._apply_permissions(run, batch, value)
            # 业务事务提交后才报告权限应用结果。
            trace_emit_safe(
                self.trace,
                "permission.completed",
                component="permission_interpreter",
                task_id=run.task["id"],
                run_id=run.id,
                data={"batchId": batch["id"], "result": value, "questionId": question},
            )
            return proceed
        except Exception as error:
            with self.store.transaction() as db:
                current = PermissionDAO.get_batch(db, batch["id"])
                task = TaskDAO.get_by_id(db, run.task["id"])
                if current["state"] == "applied":
                    raise
                # ACP 已封存的终态可用于核对。业务事务回滚后不能重新投递同一权限批次。
                confirmed = (
                    completed
                    and current["native_session"] is not None
                    and DeliveryDAO.get_completed(
                        db, run.task["id"], run.id, current["native_session"], current["native_turn"], batch["id"]
                    )
                    is not None
                )
                uncertain = confirmed or (
                    not completed and (current["native_session"] is not None or isinstance(error, DeliveryUncertain))
                )
                detail = (
                    str(error)
                    if isinstance(error, BackendError)
                    else f"权限意图结果无法通过校验（{type(error).__name__}）"
                )
                PermissionDAO.record_batch_error(db, batch["id"], "uncertain" if uncertain else "failed", detail)
                EventDAO.set_run_state(db, run.task["id"], run.id, "uncertain" if uncertain else "ready")
                status = "uncertain" if uncertain else ("paused" if task["hold_reason"] else "failed")
                TaskDAO.end_run_if_current(
                    db, run.task["id"], run.id, status=status, error=task["hold_reason"] or detail
                )
            trace_emit_safe(
                self.trace,
                "permission.failed",
                component="permission_interpreter",
                task_id=run.task["id"],
                run_id=run.id,
                data={"batchId": batch["id"], "error": detail, "uncertain": uncertain},
            )
            return False

    def _apply_permissions(
        self,
        run: Run,
        batch: PermissionBatch,
        value: PermissionResult,
    ) -> tuple[bool, str | None]:
        """在同一事务应用授权并判断本次执行能否继续。

        Args:
            run: 已领取的任务执行。
            batch: 交给 Worker 解析的原始批次。
            value: 需要结合最新任务状态复核的解析结果。

        Returns:
            是否继续当前执行，以及需要用户回答的问题 ID。

        Raises:
            BackendError: 解析期间原执行已被替换。
            ValueError: 权限结果或仓库配置未通过校验。
        """
        with self.store.transaction() as db:
            row = TaskDAO.get_by_id(db, run.task["id"])
            if row["run_id"] != run.id:
                raise BackendError("权限解析对应的任务执行已改变")
            question = self.workspaces.permissions.apply(db, row, batch, value)
            pending = self.workspaces.permissions.pending(db, row)
            reason = row["hold_reason"] or get_block_reason(db, row["source_instance"], row["issue"])
            if question or pending or reason or row["status"] != "running":
                EventDAO.set_run_state(db, row["id"], run.id, "done" if question else "ready")
                paused = reason or row["status"] == "paused"
                status = "paused" if paused else ("waiting" if question else "queued")
                TaskDAO.apply_run_result(db, row["id"], status=status, question_id=question, error=reason)
                return False, question
            run.task.update(build_task_view(db, row))
            self.workspaces.worker_context(row, run.task, db)
            return True, None

    def reconcile(self, task_id: str) -> bool | None:
        """在事务外只读核对权限回合，重新检查批次状态后才应用结果。

        Args:
            task_id: 可能存在未知权限投递的任务。

        Returns:
            成功处理时为 True，仍无法确认时为 False，没有待核对的权限批次时为 None。
        """
        with self.store.transaction() as db:
            task = TaskDAO.get_by_id(db, task_id)
            if not task or task["status"] != "uncertain":
                return None
            batch = PermissionDAO.get_uncertain_batch(db, task_id)
            if batch is None:
                return None
            if not batch["native_session"]:
                return False
            batch = dict(batch)
            receipt = DeliveryDAO.get_completed(
                db, task_id, batch["run_id"], batch["native_session"], batch["native_turn"], batch["id"]
            )
            snapshot = build_task_view(db, task)
        if receipt is not None:
            value = json.loads(receipt)
        elif batch["native_turn"]:
            assignment = WorkerIdentity.from_task(snapshot).as_assignment()
            worker = self.workers.get(assignment)
            value = worker.read_permissions(assignment, batch["native_session"], batch["native_turn"])
        else:
            return False
        if value is None:
            return False
        with self.store.transaction() as db:
            task = TaskDAO.get_by_id(db, task_id)
            latest = PermissionDAO.get_batch(db, batch["id"])
            if task["status"] != "uncertain" or latest is None or dict(latest) != batch:
                return False
            if receipt is not None and receipt != DeliveryDAO.get_completed(
                db, task_id, batch["run_id"], batch["native_session"], batch["native_turn"], batch["id"]
            ):
                return False
            question = self.workspaces.permissions.apply(db, task, batch, value)
            EventDAO.set_run_state(db, task_id, batch["run_id"], "done" if question else "ready", expected="uncertain")
            reason = task["hold_reason"] or get_block_reason(db, task["source_instance"], task["issue"])
            if reason:
                status = "paused"
            elif question:
                status = "waiting"
            else:
                status = "queued"
            TaskDAO.apply_run_result(db, task_id, status=status, question_id=question, error=reason)
        self.trace_timing.observe(self.store, self.trace, task_id, reason="permissions_reconciled")
        return True
