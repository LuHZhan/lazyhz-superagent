"""任务计时的旁路观察：只读取业务事实，丢失观察不影响任务执行。"""

from __future__ import annotations

import json
import math
import threading
import uuid
from datetime import datetime

from ..db.conversation_dao import ConversationDAO
from ..db.event_dao import EventDAO
from ..db.permission_dao import PermissionDAO
from ..db.task_dao import TaskDAO
from ..db.workspace_dao import WorkspaceDAO
from ..observability import safe_emit


def editing_intervals(value: object, question_at: str, received_at: str) -> list[dict] | None:
    """验证浏览器报告的编辑区间；它是估计值，绝不是键盘活动记录。"""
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


class TaskTiming:
    """仅缓存已观察的状态；重新启动后不补造历史执行区间。"""

    def __init__(self):
        self._guard = threading.RLock()
        self._states: dict[str, tuple] = {}
        self._queues: dict[str, tuple[str, str]] = {}
        self._questions: dict[str, str] = {}

    def observe(self, store, trace, task_id: str, *, reason: str) -> None:
        """在同一事务内读取任务、问题和队列状态，事务结束后再记录变化。

        Args:
            store: 任务存储。
            trace: 接收计时事件的观察器。
            task_id: 任务 ID。
            reason: 触发观察的业务动作。
        """
        try:
            if trace is None or getattr(trace, "enabled", True) is False:
                return
            with store.transaction() as db:
                row = TaskDAO.get_by_id(db, task_id)
                if row is None:
                    return
                data = {"status": row["status"], "stage": row["stage"],
                        "questionId": row["question_id"], "reason": reason}
                session_id, run_id = row["session_id"], row["run_id"]
                question_id = row["question_id"]
                question_at = ConversationDAO.get_message_time(db, task_id, question_id)
                if question_at is not None:
                    data["questionAt"] = question_at
                    if row["stage"] == "clarify":
                        data["questionKind"] = "router"
                    elif WorkspaceDAO.get_question_request(db, task_id, question_id):
                        data["questionKind"] = "repository"
                    elif PermissionDAO.has_question(db, task_id, question_id):
                        data["questionKind"] = "permission"
                    else:
                        data["questionKind"] = "worker"
                pending = EventDAO.get_ready_key(db, task_id)
            # 全部业务读取结束后才调用观察者，记录失败不能回滚业务事务。
            with self._guard:
                state = (data["status"], data["stage"], data["questionId"], run_id)
                if self._states.get(task_id) != state:
                    safe_emit(trace, "task.state", task_id=task_id, run_id=run_id,
                              session_id=session_id, data=data)
                    self._states[task_id] = state
                if question_at is not None and self._questions.get(task_id) != data["questionId"]:
                    safe_emit(trace, "task.waiting", task_id=task_id, session_id=session_id, data=data)
                    self._questions[task_id] = data["questionId"]
                elif question_at is None:
                    self._questions.pop(task_id, None)
                if data["status"] == "queued" and pending:
                    signature = json.dumps([data["stage"], pending["source_instance"], pending["event_id"]])
                    current = self._queues.get(task_id)
                    if current is None or current[0] != signature:
                        queue_id = uuid.uuid4().hex
                        self._queues[task_id] = (signature, queue_id)
                        safe_emit(trace, "task.queued", task_id=task_id, session_id=session_id,
                                  data={**data, "queueId": queue_id, "sourceInstance": pending["source_instance"],
                                        "eventId": pending["event_id"]})
                else:
                    self._queues.pop(task_id, None)
        except Exception:
            # 包括 SQLite 查询和第三方观察器在内，计时不能成为主流程依赖。
            return

    def claimed(self, trace, task_id: str, run_id: str, *, phase: str,
                source_instance: str, event_id: str) -> None:
        try:
            if trace is None or getattr(trace, "enabled", True) is False:
                return
            with self._guard:
                queue = self._queues.pop(task_id, None)
                safe_emit(trace, "task.claimed", task_id=task_id, run_id=run_id,
                          data={"queueId": queue[1] if queue else None, "stage": phase,
                                "sourceInstance": source_instance, "eventId": event_id})
        except Exception:
            return

    def observe_issue(self, store, trace, source_instance: str, issue: str) -> None:
        """逐个观察指定工单关联的任务。

        Args:
            store: 任务存储。
            trace: 接收计时事件的观察器。
            source_instance: 信源实例标识。
            issue: 工单编号。
        """
        try:
            if trace is None or getattr(trace, "enabled", True) is False:
                return
            with store.transaction() as db:
                ids = TaskDAO.list_issue_ids(db, source_instance, issue)
            for task_id in ids:
                self.observe(store, trace, task_id, reason="issue_changed")
        except Exception:
            return

    def reply(self, store, trace, task_id: str, question_id: str, value: object, received_at: str) -> None:
        """以已提交的助手问题为起点记录用户答复和编辑区间。

        Args:
            store: 任务存储。
            trace: 接收计时事件的观察器。
            task_id: 任务 ID。
            question_id: 问题消息 ID。
            value: 浏览器提供的编辑时间区间。
            received_at: 收到用户答复的时间。
        """
        try:
            if trace is None or getattr(trace, "enabled", True) is False:
                return
            with store.transaction() as db:
                question_at = ConversationDAO.get_message_time(db, task_id, question_id, role="assistant")
            if question_at is None:
                return
            with self._guard:
                if self._questions.get(task_id) != question_id:
                    # 快速回复或跨进程恢复时，起点仍来自已提交的问题记录。
                    safe_emit(trace, "task.waiting", task_id=task_id,
                              data={"questionId": question_id, "questionAt": question_at,
                                    "reason": "reply_observed", "status": "answered"})
                    self._questions[task_id] = question_id
            intervals = editing_intervals(value, question_at, received_at)
            if intervals is not None:
                safe_emit(trace, "task.editing", task_id=task_id,
                          data={"questionId": question_id, "questionAt": question_at,
                                "receivedAt": received_at, "intervals": intervals,
                                "durationMs": round(sum(i["endAt"] - i["startAt"] for i in intervals)),
                                "measurement": "browser_reported", "estimated": True})
        except Exception:
            return
