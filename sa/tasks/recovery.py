"""仅在投递状态被确认后恢复执行，保留原始会话和回合记录。"""

from __future__ import annotations

import json
import sqlite3
import threading
from dataclasses import dataclass

from ..db.delivery_dao import DeliveryDAO
from ..db.event_dao import EventDAO
from ..db.permission_dao import PermissionDAO
from ..db.store import Store
from ..db.task_dao import TaskDAO
from ..db.task_views import TaskView, build_task_view
from ..db.workspace_dao import WorkspaceDAO
from ..errors import BackendError
from ..observability import TraceSink, trace_emit_safe
from ..workers.runtime import WorkerOutput
from ..workers.worker import Workers
from .execution import build_worker_input, publish_output, validate_output
from .rules import get_block_reason
from .trace_timing import TraceTaskTiming
from .workspaces import TaskWorkspaces


@dataclass(frozen=True)
class TaskRecovery:
    """重试明确失败的输入，只读核对未知的执行结果。"""

    store: Store
    workers: Workers
    workspaces: TaskWorkspaces
    route_ready: threading.Event
    trace_timing: TraceTaskTiming
    trace: TraceSink | None

    def retry(self, task_id: str) -> str:
        """仅对明确失败的任务重新排队，路由阶段同时唤醒 Router。

        Args:
            task_id: 请求重试的任务。

        Returns:
            已重新排队的任务 ID。

        Raises:
            ValueError: 任务不存在或上次投递尚未确认失败。
        """
        with self.store.transaction() as db:
            task = TaskDAO.get_by_id(db, task_id)
            if not task or task["status"] != "failed":
                raise ValueError("仅能重试已确认失败且可重新投递的任务")
            TaskDAO.requeue(db, task_id)
        if task["stage"] == "route":
            self.route_ready.set()
        trace_emit_safe(self.trace, "task.retry", task_id=task_id, data={"stage": task["stage"]})
        self.trace_timing.observe(self.store, self.trace, task_id, reason="retry")
        return task_id

    def reconcile(self, task_id: str) -> bool:
        """只读查询执行回合或本地回执，写入前复核任务归属。

        Args:
            task_id: 需要核对未知结果的任务。

        Returns:
            原投递已确认且结果已落库时为 True，无法确认时不会重新发送。

        Raises:
            ValueError: 任务不存在。
            BackendError: 绑定身份或后端输出无效。
        """
        with self.store.transaction() as db:
            task = TaskDAO.get_by_id(db, task_id)
            if task is None:
                raise ValueError("任务不存在")
            if task["status"] != "uncertain":
                return False
            event = EventDAO.get_uncertain_delivery(db, task_id, task["session_id"])
            if not event:
                return False
            receipt = DeliveryDAO.get_completed(
                db, task_id, event["run_id"], event["native_session"], event["native_turn"]
            )
            snapshot = build_task_view(db, task)
            self.workspaces.worker_context(task, snapshot, db)
        if receipt is not None:
            output = WorkerOutput(**json.loads(receipt))
        elif event["native_turn"]:
            worker_input = build_worker_input(snapshot)
            output = self.workers.get(worker_input).recover(worker_input, event["native_session"], event["native_turn"])
        else:
            return False
        if output is None:
            return False
        validate_output(output)
        with self.store.transaction() as db:
            task = TaskDAO.get_by_id(db, task_id)
            if task["status"] != "uncertain" or task["session_id"] != event["native_session"]:
                return False
            if receipt is not None and receipt != DeliveryDAO.get_completed(
                db, task_id, event["run_id"], event["native_session"], event["native_turn"]
            ):
                return False
            if not EventDAO.confirm_delivery(
                db, task_id, event["run_id"], event["native_session"], event["native_turn"]
            ):
                return False
            reason = task["hold_reason"] or get_block_reason(db, task["source_instance"], task["issue"])
            if reason:
                TaskDAO.end_run(db, task_id, status="paused", error=reason)
            elif self.workspaces.permissions.pending(db, task):
                self.store.add_message(db, task_id, "system", "原回合已核对；先处理新指令的权限意图。")
                TaskDAO.end_run(db, task_id, status="queued")
            else:
                publish_output(self.workspaces, db, task_id, output)
        trace_emit_safe(
            self.trace,
            "worker.reconciled",
            task_id=task_id,
            run_id=event["run_id"],
            session_id=event["native_session"],
            turn_id=event["native_turn"],
            data={"reason": "history_verified", "originalEndAt": None},
        )
        self.trace_timing.observe(self.store, self.trace, task_id, reason="reconciled")
        return True

    def retry_interrupted(self, task_id: str, expected_turn_id: str) -> str:
        """仅在本人确认后继续中断回合，保留旧投递，用内部事件避免重复解释权限。

        Args:
            task_id: 待继续的任务。
            expected_turn_id: 本人明确选择继续的原生回合标识。

        Returns:
            已重新排队的任务 ID。

        Raises:
            ValueError: 回合不匹配、已有副作用或核对期间任务和权限发生变化。
            BackendError: 后端无法确认原回合仅包含用户输入。
        """
        if not isinstance(expected_turn_id, str) or not expected_turn_id.strip():
            raise ValueError("必须指定本人确认继续的原生回合 ID")

        def capture_retry_snapshot(
            db: sqlite3.Connection,
        ) -> tuple[sqlite3.Row, sqlite3.Row, TaskView, dict[str, object]]:
            """核对重发前提并保留两次事务之间必须保持不变的业务记录。

            Args:
                db: 读取重试依据的当前事务。

            Returns:
                任务、唯一待核对事件、工作台视图和用于比较的快照。

            Raises:
                ValueError: 任务不可继续或原回合已有操作和权限变更。
            """
            task = TaskDAO.get_by_id(db, task_id)
            if (
                not task
                or task["status"] != "uncertain"
                or task["stage"] != "work"
                or task["run_id"] is not None
                or not task["worker_id"]
                or not task["assignment_id"]
                or not task["session_id"]
                or task["hold_reason"]
                or get_block_reason(db, task["source_instance"], task["issue"])
            ):
                raise ValueError("任务已改变或暂停，不能继续原中断回合")
            event_rows = EventDAO.list_by_task(db, task_id)
            pending = [row for row in event_rows if row["state"] not in ("done", "superseded")]
            if (
                len(pending) != 1
                or pending[0]["state"] != "uncertain"
                or not pending[0]["run_id"]
                or pending[0]["native_session"] != task["session_id"]
                or pending[0]["native_turn"] != expected_turn_id
            ):
                raise ValueError("待恢复投递不唯一、原回合不匹配或已有新输入，不能重新发送")
            event = pending[0]
            if (
                WorkspaceDAO.has_run_operations(db, task_id, event["run_id"])
                or WorkspaceDAO.has_active_requests(db, task_id)
                or PermissionDAO.has_unresolved_batches(db, task_id)
                or self.workspaces.permissions.pending(db, task)
            ):
                raise ValueError("原回合含操作、待处理申请或未核对权限，不能重新发送")
            view = build_task_view(db, task)
            self.workspaces.worker_context(task, view, db)
            version = {"task": dict(task), "events": [dict(row) for row in event_rows], "view": view}
            version["permissions"] = PermissionDAO.get_retry_snapshot(db, task_id)
            version["requests"] = WorkspaceDAO.get_retry_snapshot(db, task_id)
            return task, event, view, version

        with self.store.transaction() as db:
            _, event, view, before = capture_retry_snapshot(db)
        worker_input = build_worker_input(view)
        worker = self.workers.get(worker_input)
        if worker.confirm_interrupted(worker_input, event["native_session"], expected_turn_id) is not True:
            raise BackendError("原回合尚未确认中断、历史不完整或已有执行内容，不能重新发送")
        with self.store.transaction() as db:
            task, event, _, current = capture_retry_snapshot(db)
            if current != before:
                raise ValueError("核对期间任务或权限已改变，不能重新发送")
            EventDAO.set_delivery_state(db, event["source_instance"], event["event_id"], "superseded")
            self.workspaces.enqueue(db, task, "sa:continuation", event["worker_input"])
            self.store.add_message(
                db,
                task_id,
                "system",
                "已按本人明确要求继续；原回合已确认中断且无执行内容，保留原投递记录及已核对权限。",
            )
        self.trace_timing.observe(self.store, self.trace, task_id, reason="retry_interrupted")
        return task_id
