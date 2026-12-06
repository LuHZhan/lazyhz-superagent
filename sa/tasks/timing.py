"""任务计时的旁路观察：只读取业务事实，丢失观察不影响任务执行。"""

from __future__ import annotations

import json
import math
import threading
import uuid
from datetime import datetime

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
        try:
            if trace is None or getattr(trace, "enabled", True) is False:
                return
            with store.transaction() as db:
                row = db.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
                if row is None:
                    return
                data = {"status": row["status"], "stage": row["stage"],
                        "questionId": row["question_id"], "reason": reason}
                session_id, run_id = row["session_id"], row["run_id"]
                question = db.execute("SELECT at FROM messages WHERE id=? AND task_id=?",
                                      (row["question_id"], task_id)).fetchone()
                if question:
                    data["questionAt"] = question["at"]
                    data["questionKind"] = ("router" if row["stage"] == "clarify" else
                        "repository" if db.execute("SELECT 1 FROM repository_requests WHERE task_id=? AND question_id=?",
                                                   (task_id, row["question_id"])).fetchone() else
                        "permission" if db.execute("SELECT 1 FROM permission_batches WHERE task_id=? AND question_id=?",
                                                   (task_id, row["question_id"])).fetchone() else "worker")
                pending = db.execute("""SELECT source_instance,event_id FROM events WHERE task_id=? AND state='ready'
                                        ORDER BY priority DESC,rowid LIMIT 1""", (task_id,)).fetchone()
            # 全部业务读取结束后才调用观察者，记录失败不能回滚业务事务。
            with self._guard:
                state = (data["status"], data["stage"], data["questionId"], run_id)
                if self._states.get(task_id) != state:
                    safe_emit(trace, "task.state", task_id=task_id, run_id=run_id,
                              session_id=session_id, data=data)
                    self._states[task_id] = state
                if question and self._questions.get(task_id) != data["questionId"]:
                    safe_emit(trace, "task.waiting", task_id=task_id, session_id=session_id, data=data)
                    self._questions[task_id] = data["questionId"]
                elif not question:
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
        try:
            if trace is None or getattr(trace, "enabled", True) is False:
                return
            with store.transaction() as db:
                ids = [row["id"] for row in db.execute(
                    "SELECT id FROM tasks WHERE source_instance=? AND issue=?", (source_instance, issue))]
            for task_id in ids:
                self.observe(store, trace, task_id, reason="issue_changed")
        except Exception:
            return

    def reply(self, store, trace, task_id: str, question_id: str, value: object, received_at: str) -> None:
        try:
            if trace is None or getattr(trace, "enabled", True) is False:
                return
            with store.transaction() as db:
                question = db.execute("SELECT at FROM messages WHERE task_id=? AND id=? AND role='assistant'",
                                      (task_id, question_id)).fetchone()
            if not question:
                return
            with self._guard:
                if self._questions.get(task_id) != question_id:
                    # 快速回复或跨进程恢复时，起点仍来自已提交的问题记录。
                    safe_emit(trace, "task.waiting", task_id=task_id,
                              data={"questionId": question_id, "questionAt": question["at"],
                                    "reason": "reply_observed", "status": "answered"})
                    self._questions[task_id] = question_id
            intervals = editing_intervals(value, question["at"], received_at)
            if intervals is not None:
                safe_emit(trace, "task.editing", task_id=task_id,
                          data={"questionId": question_id, "questionAt": question["at"],
                                "receivedAt": received_at, "intervals": intervals,
                                "durationMs": round(sum(i["endAt"] - i["startAt"] for i in intervals)),
                                "measurement": "browser_reported", "estimated": True})
        except Exception:
            return
