"""任务计时的旁路观察：只读取业务事实，丢失观察不影响任务执行。"""

from __future__ import annotations

import math
import sqlite3
import threading
import uuid
from datetime import datetime
from typing import Literal, NamedTuple, TypedDict

from ..db.conversation_dao import ConversationDAO
from ..db.event_dao import EventDAO
from ..db.permission_dao import PermissionDAO
from ..db.store import Store
from ..db.task_dao import TaskDAO
from ..db.workspace_dao import WorkspaceDAO
from ..observability import TraceSink, trace_emit_safe, trace_isolate


class _TaskState(NamedTuple):
    """只有这些字段的变化才需要发送新的状态事件。"""

    status: str
    stage: str
    question_id: str | None
    run_id: str | None


class _QueueEntry(NamedTuple):
    """同一任务的队首事件和阶段保持不变时，沿用原排队编号。"""

    stage: str
    source_instance: str
    event_id: str
    queue_id: str


class _EditingInterval(TypedDict):
    startAt: float
    endAt: float


def trace_editing_intervals(value: object, question_at: str, received_at: str) -> list[_EditingInterval] | None:
    """校验浏览器估算的编辑区间，并将结束时间限制在答复接收时间内。

    Args:
        value: 浏览器提交的毫秒时间区间。
        question_at: 服务端保存的问题时间。
        received_at: 服务端收到答复的时间。

    Returns:
        按时间排列的不重叠区间，格式或时间范围无效时返回 None。
    """
    try:
        if not isinstance(value, dict) or set(value) != {"intervals"}:
            return None
        intervals = value["intervals"]
        if not isinstance(intervals, list) or not 1 <= len(intervals) <= 128:
            return None
        lower = datetime.fromisoformat(question_at).timestamp() * 1000
        upper = datetime.fromisoformat(received_at).timestamp() * 1000
        previous = lower
        result = []
        for interval in intervals:
            if not isinstance(interval, dict) or set(interval) != {"startAt", "endAt"}:
                return None
            start, end = interval["startAt"], interval["endAt"]
            if any(type(v) not in (int, float) or not math.isfinite(v) or v < 0 for v in (start, end)):
                return None
            # 允许浏览器时钟略快；归一化后不把区间延长到答复接收之后。
            if start < previous or end < start or end > upper + 5000:
                return None
            start, end = min(start, upper), min(end, upper)
            if end < lower:
                return None
            result.append({"startAt": start, "endAt": end})
            previous = end
        return result
    except (ValueError, TypeError, OverflowError):
        return None


def _question_kind(
    db: sqlite3.Connection,
    task_id: str,
    question_id: str,
    stage: str,
) -> Literal["router", "repository", "permission", "worker"]:
    """按业务阶段和关联记录区分计时事件中的等待原因。

    Args:
        db: 与任务状态查询共享的事务。
        task_id: 任务 ID。
        question_id: 已持久化的问题消息编号。
        stage: 提问时的任务阶段。

    Returns:
        路由澄清、仓库审批、权限澄清或普通 Worker 提问。
    """
    if stage == "clarify":
        return "router"
    if WorkspaceDAO.get_question_request(db, task_id, question_id):
        return "repository"
    if PermissionDAO.has_question(db, task_id, question_id):
        return "permission"
    return "worker"


class TraceTaskTiming:
    """仅缓存已观察的状态；重新启动后不补造历史执行区间。"""

    def __init__(self) -> None:
        """初始化进程内缓存，首次观察以已提交的业务状态为准，不补造历史时间。"""
        self._guard = threading.RLock()
        self._states: dict[str, _TaskState] = {}
        self._queues: dict[str, _QueueEntry] = {}
        self._questions: dict[str, str] = {}

    def observe(self, store: Store, trace: TraceSink | None, task_id: str, *, reason: str) -> None:
        """在同一事务内读取任务、问题和队列状态，事务结束后再记录变化。

        Args:
            store: 任务存储。
            trace: 接收计时事件的观察器。
            task_id: 任务 ID。
            reason: 触发观察的业务动作。
        """
        with trace_isolate("task.observe"):
            if trace is None or getattr(trace, "enabled", True) is False:
                return
            with store.transaction() as db:
                row = TaskDAO.get_by_id(db, task_id)
                if row is None:
                    return
                state = _TaskState(row["status"], row["stage"], row["question_id"], row["run_id"])
                data: dict[str, object] = {
                    "status": state.status,
                    "stage": state.stage,
                    "questionId": state.question_id,
                    "reason": reason,
                }
                session_id = row["session_id"]
                question_id = state.question_id
                question_at = ConversationDAO.get_message_time(db, task_id, question_id)
                if question_at is not None and question_id is not None:
                    data["questionAt"] = question_at
                    data["questionKind"] = _question_kind(db, task_id, question_id, state.stage)
                pending = EventDAO.get_ready_key(db, task_id)
            # 全部业务读取结束后才调用观察者，记录失败不能回滚业务事务。
            with self._guard:
                if self._states.get(task_id) != state:
                    trace_emit_safe(
                        trace, "task.state", task_id=task_id, run_id=state.run_id, session_id=session_id, data=data
                    )
                    self._states[task_id] = state
                if question_id is not None and question_at is not None and self._questions.get(task_id) != question_id:
                    trace_emit_safe(trace, "task.waiting", task_id=task_id, session_id=session_id, data=data)
                    self._questions[task_id] = question_id
                elif question_at is None:
                    self._questions.pop(task_id, None)
                if state.status != "queued" or pending is None:
                    self._queues.pop(task_id, None)
                    return
                current = self._queues.get(task_id)
                source, event = pending["source_instance"], pending["event_id"]
                same_queue = (
                    current is not None
                    and current.stage == state.stage
                    and current.source_instance == source
                    and current.event_id == event
                )
                if same_queue:
                    return
                queue = _QueueEntry(state.stage, source, event, uuid.uuid4().hex)
                self._queues[task_id] = queue
                trace_emit_safe(
                    trace,
                    "task.queued",
                    task_id=task_id,
                    session_id=session_id,
                    data={**data, "queueId": queue.queue_id, "sourceInstance": source, "eventId": event},
                )

    def claimed(
        self, trace: TraceSink | None, task_id: str, run_id: str, *, phase: str, source_instance: str, event_id: str
    ) -> None:
        """移除本次排队记录并将排队编号关联到实际运行。

        Args:
            trace: 接收计时事件的观察器。
            task_id: 已被领取的任务 ID。
            run_id: 本次运行标识。
            phase: 领取时的任务阶段。
            source_instance: 待投递事件的信源实例。
            event_id: 被领取的事件 ID。
        """
        with trace_isolate("task.claimed"):
            if trace is None or getattr(trace, "enabled", True) is False:
                return
            with self._guard:
                queue = self._queues.pop(task_id, None)
                trace_emit_safe(
                    trace,
                    "task.claimed",
                    task_id=task_id,
                    run_id=run_id,
                    data={
                        "queueId": queue.queue_id if queue else None,
                        "stage": phase,
                        "sourceInstance": source_instance,
                        "eventId": event_id,
                    },
                )

    def observe_issue(self, store: Store, trace: TraceSink | None, source_instance: str, issue: str) -> None:
        """逐个观察指定工单关联的任务。

        Args:
            store: 任务存储。
            trace: 接收计时事件的观察器。
            source_instance: 信源实例标识。
            issue: 工单编号。
        """
        with trace_isolate("task.observe_issue"):
            if trace is None or getattr(trace, "enabled", True) is False:
                return
            with store.transaction() as db:
                ids = TaskDAO.list_issue_ids(db, source_instance, issue)
            for task_id in ids:
                self.observe(store, trace, task_id, reason="issue_changed")

    def reply(
        self, store: Store, trace: TraceSink | None, task_id: str, question_id: str, value: object, received_at: str
    ) -> None:
        """以已提交的助手问题为起点记录用户答复和编辑区间。

        Args:
            store: 任务存储。
            trace: 接收计时事件的观察器。
            task_id: 任务 ID。
            question_id: 问题消息 ID。
            value: 浏览器提供的编辑时间区间。
            received_at: 收到用户答复的时间。
        """
        with trace_isolate("task.reply"):
            if trace is None or getattr(trace, "enabled", True) is False:
                return
            with store.transaction() as db:
                question_at = ConversationDAO.get_message_time(db, task_id, question_id, role="assistant")
            if question_at is None:
                return
            with self._guard:
                if self._questions.get(task_id) != question_id:
                    # 快速回复或跨进程恢复时，起点仍来自已提交的问题记录。
                    trace_emit_safe(
                        trace,
                        "task.waiting",
                        task_id=task_id,
                        data={
                            "questionId": question_id,
                            "questionAt": question_at,
                            "reason": "reply_observed",
                            "status": "answered",
                        },
                    )
                    self._questions[task_id] = question_id
            intervals = trace_editing_intervals(value, question_at, received_at)
            if intervals is not None:
                trace_emit_safe(
                    trace,
                    "task.editing",
                    task_id=task_id,
                    data={
                        "questionId": question_id,
                        "questionAt": question_at,
                        "receivedAt": received_at,
                        "intervals": intervals,
                        "durationMs": round(sum(i["endAt"] - i["startAt"] for i in intervals)),
                        "measurement": "browser_reported",
                        "estimated": True,
                    },
                )
