"""构造受限的执行输入，发送 Worker 回合并持久化投递结果。"""

from __future__ import annotations

import logging
import sqlite3
import traceback
from dataclasses import asdict, dataclass
from functools import partial
from time import monotonic

from ..db.event_dao import EventDAO
from ..db.store import Store, now
from ..db.task_dao import TaskDAO
from ..db.task_views import TaskView
from ..db.workspace_dao import WorkspaceDAO
from ..errors import BackendError
from ..observability import TraceSink, trace_emit_safe
from ..workers.runtime import DeliveryUncertain, WorkerInput, WorkerOutput
from ..workers.tools import WorkerIdentity
from ..workers.worker import Workers
from .materials import TaskMaterials
from .models import Run
from .workspaces import TaskWorkspaces


def build_worker_input(view: TaskView) -> WorkerInput:
    """按执行契约摘取当前任务字段，不向 Runtime 传递工作台历史和操作记录。

    Args:
        view: 已按当前仓库配置补充有效权限和申请进度的任务视图。

    Returns:
        供执行或只读核对的输入。执行前单独加载最新材料，恢复时无需重新下载。

    Raises:
        BackendError: 任务缺少可核对的委派身份。
    """
    assignment = WorkerIdentity.from_task(view).as_assignment()
    return {
        **assignment,
        "runId": view["runId"],
        "threadId": view["threadId"],
        "issue": view["issue"],
        "title": view["title"],
        "description": view["description"],
        "instruction": view["instruction"],
        "labels": view["labels"],
        "workspaceKind": view["workspaceKind"],
        "repositoryCatalog": view.get("repositoryCatalog", []),
        "repositoryRequests": view.get("repositoryRequests", []),
        "permissions": [
            {"repositoryId": item["repositoryId"], "read": item["read"], "write": item["write"]}
            for item in view["permissions"]
        ],
    }


def _is_delivery_uncertain(error: Exception, delivery: sqlite3.Row) -> bool:
    """判断失败后能否排除 Worker 已收到输入的可能。

    Args:
        error: 本次材料准备、执行或输出校验抛出的异常。
        delivery: 同一事务内读取的当前尝试的原生会话和回合记录。

    Returns:
        可能已送达时返回 True，必须先核对原回合，不能直接重发。
    """
    if isinstance(error, DeliveryUncertain) or delivery["native_turn"] is not None:
        return True
    # 后端可明确报告发送前失败。内部异常在会话已登记后无法提供相同保证。
    return not isinstance(error, BackendError) and delivery["native_session"] is not None


def validate_output(output: WorkerOutput) -> None:
    """检查回合输出及仓库申请字段，不合规时保留投递记录供核对。

    Args:
        output: 后端已结束的回合结果。

    Raises:
        DeliveryUncertain: 回合可能已执行，但输出不能安全发布。
    """
    if (
        not isinstance(output, WorkerOutput)
        or output.kind not in ("question", "result", "repository_request")
        or not isinstance(output.text, str)
        or not output.text.strip()
    ):
        raise DeliveryUncertain("Worker 已执行，但返回内容无法确认为问题或结果")
    if output.kind == "repository_request" and (
        not isinstance(output.repository_id, str)
        or not 0 < len(output.repository_id) <= 128
        or len(output.text) > 4000
        or output.access not in ("read", "write")
    ):
        raise DeliveryUncertain("Worker 的仓库请求缺少有效仓库标识或原因过长")


def publish_output(workspaces: TaskWorkspaces, db: sqlite3.Connection, task_id: str, answer: WorkerOutput) -> None:
    """在同一事务中提交仓库申请或助手消息，并根据问题和剩余输入决定后续状态。

    Args:
        workspaces: 当前任务的工作区授权和申请入口。
        db: 原运行归属已复核的提交事务。
        task_id: 接收回合结果的任务。
        answer: 已校验的 Worker 输出。
    """
    if answer.kind == "repository_request":
        workspaces.request(db, task_id, answer.repository_id, answer.text, answer.access)
        WorkspaceDAO.complete_request_operations(db, task_id, now())
        return
    message_id = Store.add_message(db, task_id, "assistant", answer.text)
    waiting = answer.kind == "question"
    more = EventDAO.has_ready_events(db, task_id)
    status = "waiting" if waiting else ("queued" if more else "completed")
    TaskDAO.apply_run_result(db, task_id, status=status, question_id=message_id if waiting else None)


@dataclass(frozen=True)
class TaskExecution:
    """保存会话回执，区分执行失败和结果提交失败。"""

    store: Store
    workers: Workers
    workspaces: TaskWorkspaces
    materials: TaskMaterials
    trace: TraceSink | None

    def execute(self, run: Run) -> None:
        """发送已获授权的输入，成功返回后在独立事务中提交。

        Args:
            run: 已通过工作区准备和权限检查的运行。
        """
        try:
            answer = self._run_worker(run)
        except Exception as error:  # noqa: BLE001 - 所有后端异常都必须核对是否已经投递。
            self._record_worker_failure(run, error)
            return
        # Worker 已返回，提交失败不能改记为发送失败。
        self._commit_worker_output(run, answer)

    def _save_worker_session(self, run: Run, session_id: str, native_turn_id: str | None = None) -> None:
        """先登记会话，再在收到回执时补记回合 ID。暂停后仍需保留已发送的回执。

        Args:
            run: 需要绑定会话的执行尝试。
            session_id: 后端确认的会话。
            native_turn_id: 已接收输入的原生回合，发送前为空。

        Raises:
            BackendError: 会话标识无效、与任务不符或已禁止继续投递。
            DeliveryUncertain: 后端确认的回合标识无效。
        """
        task_id = run.task["id"]
        if not isinstance(session_id, str) or not session_id.strip():
            raise BackendError("未取得有效 Worker 会话标识")
        if native_turn_id is not None and (not isinstance(native_turn_id, str) or not native_turn_id.strip()):
            raise DeliveryUncertain("原生回合标识无法核对")
        with self.store.transaction() as db:
            row = TaskDAO.get_by_id(db, task_id)
            if row["session_id"] and row["session_id"] != session_id:
                raise BackendError("返回的 Worker 会话与原任务不一致")
            if row["run_id"] != run.id or (native_turn_id is None and row["status"] != "running"):
                raise BackendError("任务已暂停，停止投递")
            TaskDAO.save_session(db, task_id, session_id)
            EventDAO.save_session(db, task_id, run.id, session_id, native_turn_id)
        trace_emit_safe(
            self.trace,
            "worker.session",
            component="worker",
            task_id=task_id,
            run_id=run.id,
            session_id=session_id,
            turn_id=native_turn_id,
        )

    def _run_worker(self, run: Run) -> WorkerOutput:
        """在数据库事务外准备材料，单独组装本轮输入并校验返回值。

        Args:
            run: 已完成权限核对的尝试。

        Returns:
            仍需检查任务状态后才能发布的 Worker 输出。

        Raises:
            BackendError: 无法准备输入、执行失败或输出不符合契约。
        """
        task_id = run.task["id"]
        self.materials.prepare(task_id)
        manifest, images = self.materials.worker_input(task_id)
        worker_input = build_worker_input(run.task)
        worker_input["attachments"] = manifest
        worker_input["inputImages"] = images
        worker = self.workers.get(worker_input)
        save_session = partial(self._save_worker_session, run)
        started = monotonic()
        trace_emit_safe(
            self.trace,
            "worker.started",
            component="worker",
            task_id=task_id,
            run_id=run.id,
            session_id=run.task.get("threadId"),
            data={"text": run.text, "backend": worker.runtime_name, "assignmentId": run.task.get("assignmentId")},
        )
        returned = False
        try:
            answer = worker.execute(worker_input, run.text, save_session)
            validate_output(answer)
            returned = True
            return answer
        finally:
            # 本地调用已结束不等于模型成功，也不意味着随后结果一定被业务采用。
            trace_emit_safe(
                self.trace,
                "worker.ended",
                component="worker",
                task_id=task_id,
                run_id=run.id,
                session_id=run.task.get("threadId"),
                data={
                    "durationMs": round((monotonic() - started) * 1000),
                    "status": "returned" if returned else "error",
                    "boundary": "runtime_call",
                },
            )

    def _record_worker_failure(self, run: Run, error: Exception) -> None:
        """仅更新当前尝试，区分明确失败、投递不确定和已被取代的输入。

        Args:
            run: 失败的执行尝试。
            error: 本次调用抛出的异常，内部异常只记录类型和代码位置。
        """
        task_id = run.task["id"]
        with self.store.transaction() as db:
            task = TaskDAO.get_run_delivery(db, task_id, run.id)
            if task is None or task["run_id"] != run.id:
                return
            uncertain = _is_delivery_uncertain(error, task)
            if isinstance(error, BackendError):
                message = str(error)
            else:
                frame = traceback.extract_tb(error.__traceback__)[-1]
                # 任务告警沿用服务入口的日志分类，避免已有过滤规则漏报。
                logging.getLogger("sa.tasks.service").error(
                    "Worker %s at %s:%d (%s), task %s",
                    type(error).__name__,
                    frame.filename,
                    frame.lineno,
                    frame.name,
                    task_id,
                )
                detail = "请核对原回合的投递结果" if uncertain else "本轮输入尚未投递"
                message = f"Worker 内部错误（{type(error).__name__}），{detail}"
            if task["status"] != "running" and not uncertain:
                EventDAO.set_delivery_state(db, run.event.source_instance, run.event.event_id, "superseded")
                TaskDAO.release_run(db, task_id)
                return
            EventDAO.set_delivery_state(
                db, run.event.source_instance, run.event.event_id, "uncertain" if uncertain else "ready"
            )
            status = "uncertain" if uncertain else "failed"
            TaskDAO.end_run(db, task_id, status=status, error=message)
        trace_emit_safe(
            self.trace,
            "worker.failed",
            component="worker",
            task_id=task_id,
            run_id=run.id,
            session_id=task["native_session"],
            turn_id=task["native_turn"],
            data={"status": status, "error": message},
        )

    def _commit_worker_output(self, run: Run, answer: WorkerOutput) -> None:
        """在同一事务内确认投递并复核权限，丢弃已过期的输出。

        Args:
            run: 已返回的执行尝试。
            answer: 校验通过的输出。
        """
        task_id = run.task["id"]
        with self.store.transaction() as db:
            task = TaskDAO.get_by_id(db, task_id)
            if task["run_id"] != run.id:
                return
            EventDAO.set_delivery_state(db, run.event.source_instance, run.event.event_id, "done")
            if task["status"] != "running":
                TaskDAO.release_run(db, task_id)
                return
            if self.workspaces.permissions.pending(db, task):
                # 后来的用户指令优先，旧回合的提问或仓库申请不能恢复已收紧的权限。
                self.store.add_message(db, task_id, "system", "旧回合已结束；先核对新指令的权限意图，再继续任务。")
                TaskDAO.end_run(db, task_id, status="queued")
                return
            publish_output(self.workspaces, db, task_id, answer)
        trace_emit_safe(
            self.trace,
            "worker.completed",
            component="worker",
            task_id=task_id,
            run_id=run.id,
            session_id=task["session_id"],
            data={"output": asdict(answer)},
        )
