"""Task ownership, durable input delivery and the local Worker scheduler."""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import traceback
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, replace
from typing import Protocol

from .backends import BackendError, DeliveryUncertain, RoutingDecision, SessionRecorder, WorkerOutput
from .store import Store, identifier


@dataclass(frozen=True)
class Trigger:
    source: str
    source_instance: str
    event_id: str
    thread_id: str
    issue: str
    title: str
    actor_id: str
    content: str
    task_id: str | None = None
    reply_to: str | None = None
    description: str = ""


class Router(Protocol):
    def route(self, trigger: Trigger, candidates: list[dict]) -> RoutingDecision: ...


class WorkerRuntime(Protocol):
    """Persist each attempt's session before sending; record the native turn ID on acknowledgement."""

    def run_turn(self, task: dict, text: str, session_id: str | None,
                 save_session: SessionRecorder) -> WorkerOutput: ...

    def read_turn(self, task: dict, session_id: str, turn_id: str) -> WorkerOutput | None: ...


@dataclass(frozen=True)
class Run:
    id: str
    task: dict
    event: Trigger
    text: str


def _block_reason(db: sqlite3.Connection, instance: str, issue: str, initial: bool = False) -> str | None:
    row = db.execute("SELECT in_scope,closed FROM issues WHERE source_instance=? AND issue=?",
                     (instance, issue)).fetchone()
    if row is None:
        return None
    if row["closed"]:
        return "受理前 BUG 已关闭" if initial else "BUG 已关闭，任务已保留"
    if not row["in_scope"]:
        return "处理人已转出范围，等待本人决定"
    return None


class TaskService:
    def __init__(self, store: Store, router: Router, worker: WorkerRuntime):
        self.store = store
        self.router = router
        self.worker = worker
        # The routing thread owns dispatch order; producers only persist inputs and signal it.
        self.route_ready = threading.Event()

    def observe_issue(self, source_instance: str, issue: str, in_scope: bool, closed: bool) -> None:
        with self.store.transaction() as db:
            db.execute("""INSERT INTO issues VALUES (?,?,?,?) ON CONFLICT(source_instance,issue)
                       DO UPDATE SET in_scope=excluded.in_scope,closed=excluded.closed""",
                       (source_instance, issue, in_scope, closed))
            reason = _block_reason(db, source_instance, issue)
            if reason:
                db.execute("""UPDATE tasks SET hold_reason=?,
                           status=CASE WHEN status='uncertain' THEN status ELSE 'paused' END,
                           error=CASE WHEN status='uncertain' THEN error ELSE ? END
                           WHERE source_instance=? AND issue=? AND stage!='skipped'
                           AND status IN ('queued','running','waiting','failed','uncertain','paused')""",
                           (reason, reason, source_instance, issue))

    def tasks(self) -> list[dict]:
        return self.store.tasks()

    def accept(self, trigger: Trigger) -> str:
        if not all(isinstance(v, str) and v.strip() for v in
                   (trigger.source, trigger.source_instance, trigger.event_id, trigger.thread_id,
                    trigger.actor_id, trigger.content)):
            raise ValueError("事件缺少身份、来源或正文")
        is_reply = trigger.source == "localhost"
        with self.store.transaction() as db:
            old = db.execute("""SELECT task_id,data FROM events WHERE source_instance=? AND event_id=?""",
                             (trigger.source_instance, trigger.event_id)).fetchone()
            if old:
                if is_reply and json.loads(old["data"]) != asdict(trigger):
                    raise ValueError("原问题已收到其他答复")
                task_id = old["task_id"]
            elif is_reply:
                task_id = self._reply(db, trigger)
                priority = 1
            else:
                if trigger.task_id or trigger.reply_to:
                    raise ValueError("外部指令须由 Router 确定归属")
                task_id = identifier()
                blocked = _block_reason(db, trigger.source_instance, trigger.issue, initial=True)
                db.execute("""INSERT INTO tasks(id,source,source_instance,issue,title,instruction,description,
                           stage,status,error) VALUES (?,?,?,?,?,?,?,?,?,?)""",
                           (task_id, trigger.source, trigger.source_instance, trigger.issue,
                            trigger.title, trigger.content, trigger.description, "skipped" if blocked else "route",
                            "paused" if blocked else "queued", blocked))
                priority = 0
            if not old:
                self.store.add_message(db, task_id, "user", trigger.content)
                db.execute("INSERT OR IGNORE INTO threads VALUES (?,?,?)",
                           (task_id, trigger.source_instance, trigger.thread_id))
                db.execute("""INSERT INTO events(source_instance,event_id,task_id,data,priority,state,worker_input)
                           VALUES (?,?,?,?,?,?,?)""",
                           (trigger.source_instance, trigger.event_id, task_id,
                            json.dumps(asdict(trigger), ensure_ascii=False), priority, "ready", trigger.content))
        if not old:
            self.route_ready.set()
        return task_id

    @staticmethod
    def _reply(db: sqlite3.Connection, trigger: Trigger) -> str:
        task_id = trigger.task_id
        if not task_id or not trigger.reply_to:
            raise ValueError("答复必须关联任务和原问题")
        row = db.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        if not row or row["status"] not in ("waiting", "paused") or row["question_id"] != trigger.reply_to:
            raise ValueError("该任务当前没有此待答问题")
        stage = "route" if row["stage"] == "clarify" else "work"
        db.execute("""UPDATE tasks SET question_id=NULL,stage=?,
                   status=CASE WHEN status='paused' THEN 'paused' ELSE 'queued' END,
                   error=CASE WHEN status='paused' THEN error END WHERE id=?""",
                   (stage, task_id))
        return task_id

    def route_next(self) -> bool:
        """Dispatch the oldest pending input on the scheduler's single routing thread."""
        with self.store.transaction() as db:
            row = db.execute("""SELECT t.id FROM tasks t WHERE t.stage='route' AND t.status='queued'
                             ORDER BY (SELECT max(rowid) FROM events WHERE task_id=t.id) LIMIT 1""").fetchone()
            if row is None:
                return False
            task_id = row["id"]
            events = db.execute("SELECT data FROM events WHERE task_id=? ORDER BY rowid",
                                (task_id,)).fetchall()
            original = Trigger(**json.loads(events[0]["data"]))
            request = original
            if len(events) > 1:
                messages = db.execute("SELECT role,text FROM messages WHERE task_id=? ORDER BY rowid",
                                      (task_id,)).fetchall()
                request = replace(original, content="\n".join(m["role"] + "：" + m["text"] for m in messages))
            candidates = [dict(c) for c in db.execute("""SELECT t.id,t.title,t.status,t.instruction
                              FROM tasks t JOIN threads h ON t.id=h.task_id WHERE h.source_instance=?
                              AND h.thread_id=? AND t.id!=? AND (t.worker_id IS NOT NULL OR
                              (t.status='paused' AND t.stage IN ('clarify','route')))""",
                              (original.source_instance, original.thread_id, task_id))]
        try:
            decision = self.router.route(request, candidates)
            if decision.action not in {"new", "existing", "clarify"}:
                raise ValueError("Router 返回了无效的任务分派")
            if decision.action == "existing" and decision.task_id not in {c["id"] for c in candidates}:
                raise ValueError("Router 返回了不在候选范围内的任务")
            if decision.action == "clarify" and not decision.summary.strip():
                raise ValueError("Router 缺少需要澄清的问题")
        except Exception as error:
            with self.store.transaction() as db:
                db.execute("""UPDATE tasks SET status='failed',error=? WHERE id=? AND stage='route'
                           AND status='queued'""", (str(error), task_id))
            return True
        with self.store.transaction() as db:
            row = db.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
            if row["status"] != "queued":
                return True
            if decision.action == "clarify":
                question = self.store.add_message(db, task_id, "assistant", decision.summary)
                db.execute("UPDATE tasks SET stage='clarify',status='waiting',question_id=? WHERE id=?",
                           (question, task_id))
                return True
            # The clarification and the original instruction are delivered in a single Turn.
            if len(events) > 1:
                latest = json.loads(events[-1]["data"])
                key = (latest["source_instance"], latest["event_id"])
                db.execute("""UPDATE events SET state='done' WHERE task_id=? AND state='ready'
                           AND (source_instance,event_id) != (?,?)""", (task_id, *key))
                db.execute("UPDATE events SET worker_input=? WHERE source_instance=? AND event_id=?",
                           (request.content, *key))
            if decision.action == "existing":
                target = decision.task_id
                self._merge_input(db, task_id, target)
            else:
                target = task_id
                db.execute("UPDATE tasks SET worker_id=?,assignment_id=?,stage='work' WHERE id=?",
                           (identifier(), identifier(), target))
            return True

    @staticmethod
    def _merge_input(db: sqlite3.Connection, draft: str, target: str) -> None:
        task = db.execute("SELECT * FROM tasks WHERE id=?", (target,)).fetchone()
        if task["status"] in ("paused", "failed"):
            # Keep undelivered context together with the instruction that resumes this task.
            pending = db.execute("SELECT worker_input FROM events WHERE task_id=? AND state='ready' ORDER BY rowid",
                                 (target,)).fetchall()
            if pending:
                history = "\n".join(row["worker_input"] for row in pending)
                db.execute("UPDATE events SET state='superseded' WHERE task_id=? AND state='ready'", (target,))
                db.execute("""UPDATE events SET worker_input=? || worker_input WHERE rowid=(
                           SELECT max(rowid) FROM events WHERE task_id=? AND state='ready')""",
                           ("此前待处理输入：\n" + history + "\n本次指令：\n", draft))
        db.execute("INSERT OR IGNORE INTO threads SELECT ?,source_instance,thread_id FROM threads WHERE task_id=?",
                   (target, draft))
        db.execute("DELETE FROM threads WHERE task_id=?", (draft,))
        db.execute("UPDATE events SET task_id=? WHERE task_id=?", (target, draft))
        db.execute("UPDATE messages SET task_id=? WHERE task_id=?", (target, draft))
        db.execute("UPDATE task_aliases SET task_id=? WHERE task_id=?", (target, draft))
        db.execute("INSERT INTO task_aliases(draft_id,task_id) VALUES (?,?)", (draft, target))
        db.execute("DELETE FROM tasks WHERE id=?", (draft,))
        if _block_reason(db, task["source_instance"], task["issue"]):
            return
        db.execute("UPDATE tasks SET hold_reason=NULL WHERE id=?", (target,))
        # An earlier uncertain send must be reconciled before any later input can run.
        db.execute("""UPDATE tasks SET status='queued',stage=CASE WHEN worker_id IS NULL THEN 'route' ELSE stage END,
                   error=NULL,question_id=NULL WHERE id=? AND status IN ('completed','paused','failed')""", (target,))

    def retry(self, task_id: str) -> str:
        with self.store.transaction() as db:
            task = db.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
            if not task or task["status"] != "failed":
                raise ValueError("仅能重试已确认失败且可重新投递的任务")
            db.execute("UPDATE tasks SET status='queued',error=NULL WHERE id=?", (task_id,))
        if task["stage"] == "route":
            self.route_ready.set()
        return task_id

    def reconcile(self, task_id: str) -> bool:
        with self.store.transaction() as db:
            task = db.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
            if task is None:
                raise ValueError("任务不存在")
            if task["status"] != "uncertain":
                return False
            event = db.execute("""SELECT * FROM events WHERE task_id=? AND state='uncertain' AND run_id IS NOT NULL
                               AND native_session=? AND native_turn IS NOT NULL""", (task_id, task["session_id"])).fetchone()
            if not event:
                return False
            snapshot = self.store.task_view(db, task)
        output = self.worker.read_turn(snapshot, event["native_session"], event["native_turn"])
        if output is None:
            return False
        self._validate_output(output)
        with self.store.transaction() as db:
            task = db.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
            if task["status"] != "uncertain" or task["session_id"] != event["native_session"]:
                return False
            changed = db.execute("""UPDATE events SET state='done' WHERE task_id=? AND run_id=?
                                 AND native_session=? AND native_turn=? AND state='uncertain'""",
                                 (task_id, event["run_id"], event["native_session"], event["native_turn"]))
            if changed.rowcount != 1:
                return False
            reason = task["hold_reason"] or _block_reason(db, task["source_instance"], task["issue"])
            if reason:
                db.execute("UPDATE tasks SET status='paused',error=?,run_id=NULL WHERE id=?", (reason, task_id))
            else:
                self._publish_output(db, task_id, output)
            return True

    def claim(self, allow_new: bool) -> Run | None:
        with self.store.transaction() as db:
            event = db.execute("""SELECT e.* FROM events e JOIN tasks t ON e.task_id=t.id WHERE e.state='ready'
                               AND t.status='queued' AND t.stage='work' AND t.run_id IS NULL
                               AND (? OR e.priority=1) ORDER BY e.priority DESC,e.rowid LIMIT 1""",
                               (allow_new,)).fetchone()
            if not event:
                return None
            row = db.execute("SELECT * FROM tasks WHERE id=?", (event["task_id"],)).fetchone()
            task = self.store.task_view(db, row)
            task["continuation"] = bool(event["priority"])
            run_id = identifier()
            db.execute("UPDATE tasks SET status='running',run_id=? WHERE id=?", (run_id, task["id"]))
            db.execute("""UPDATE events SET state='running',run_id=?,native_session=NULL,native_turn=NULL
                       WHERE source_instance=? AND event_id=?""",
                       (run_id, event["source_instance"], event["event_id"]))
            return Run(run_id, task, Trigger(**json.loads(event["data"])), event["worker_input"])

    def execute(self, run: Run) -> None:
        task_id = run.task["id"]

        def save_session(session_id: str, native_turn_id: str | None = None) -> None:
            if not isinstance(session_id, str) or not session_id.strip():
                raise BackendError("未取得有效 Worker 会话标识")
            if native_turn_id is not None and (not isinstance(native_turn_id, str) or not native_turn_id.strip()):
                raise DeliveryUncertain("原生回合标识无法核对")
            with self.store.transaction() as db:
                row = db.execute("SELECT status,run_id,session_id FROM tasks WHERE id=?", (task_id,)).fetchone()
                if row["session_id"] and row["session_id"] != session_id:
                    raise BackendError("返回的 Worker 会话与原任务不一致")
                if row["run_id"] != run.id or (native_turn_id is None and row["status"] != "running"):
                    raise BackendError("任务已暂停，停止投递")
                db.execute("UPDATE tasks SET session_id=? WHERE id=?", (session_id, task_id))
                db.execute("""UPDATE events SET native_session=?,native_turn=COALESCE(?,native_turn)
                           WHERE task_id=? AND run_id=? AND state='running'""",
                           (session_id, native_turn_id, task_id, run.id))

        try:
            answer = self.worker.run_turn(run.task, run.text, run.task["threadId"], save_session)
            self._validate_output(answer)
        except Exception as error:
            with self.store.transaction() as db:
                task = db.execute("""SELECT t.status,t.run_id,e.native_session,e.native_turn FROM tasks t
                                  JOIN events e ON t.id=e.task_id WHERE t.id=? AND e.run_id=?""",
                                  (task_id, run.id)).fetchone()
                if task is None or task["run_id"] != run.id:
                    return
                internal = not isinstance(error, BackendError)
                uncertain = (isinstance(error, DeliveryUncertain) or task["native_turn"] is not None
                             or (internal and task["native_session"] is not None))
                if internal:
                    frame = traceback.extract_tb(error.__traceback__)[-1]
                    logging.getLogger(__name__).error(
                        "Worker %s at %s:%d (%s), task %s",
                        type(error).__name__, frame.filename, frame.lineno, frame.name, task_id)
                    detail = "请核对原回合的投递结果" if uncertain else "本轮输入尚未投递"
                    message = f"Worker 内部错误（{type(error).__name__}），{detail}"
                else:
                    message = str(error)
                if task["status"] != "running" and not uncertain:
                    db.execute("UPDATE events SET state='superseded' WHERE source_instance=? AND event_id=?",
                               (run.event.source_instance, run.event.event_id))
                    db.execute("UPDATE tasks SET run_id=NULL WHERE id=?", (task_id,))
                    return
                db.execute("UPDATE events SET state=? WHERE source_instance=? AND event_id=?",
                           ("uncertain" if uncertain else "ready", run.event.source_instance, run.event.event_id))
                db.execute("UPDATE tasks SET status=?,error=?,run_id=NULL WHERE id=?",
                           ("uncertain" if uncertain else "failed", message, task_id))
            return
        with self.store.transaction() as db:
            task = db.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
            if task["run_id"] != run.id:
                return
            db.execute("UPDATE events SET state='done' WHERE source_instance=? AND event_id=?",
                       (run.event.source_instance, run.event.event_id))
            if task["status"] != "running":
                db.execute("UPDATE tasks SET run_id=NULL WHERE id=?", (task_id,))
                return
            self._publish_output(db, task_id, answer)

    @staticmethod
    def _validate_output(output: WorkerOutput) -> None:
        if (not isinstance(output, WorkerOutput) or output.kind not in ("question", "result")
                or not isinstance(output.text, str) or not output.text.strip()):
            raise DeliveryUncertain("Worker 已执行，但返回内容无法确认为问题或结果")

    def _publish_output(self, db: sqlite3.Connection, task_id: str, answer: WorkerOutput) -> None:
        message_id = self.store.add_message(db, task_id, "assistant", answer.text)
        waiting = answer.kind == "question"
        more = db.execute("SELECT 1 FROM events WHERE task_id=? AND state='ready' LIMIT 1", (task_id,)).fetchone()
        status = "waiting" if waiting else ("queued" if more else "completed")
        db.execute("UPDATE tasks SET status=?,question_id=?,run_id=NULL,error=NULL WHERE id=?",
                   (status, message_id if waiting else None, task_id))


class Scheduler:
    def __init__(self, service: TaskService, slots: int = 3):
        if slots < 1:
            raise ValueError("普通执行名额至少为 1")
        self.service = service
        self.slots = slots
        self._wake = threading.Event()
        self._stopping = threading.Event()
        self._pool = ThreadPoolExecutor(max_workers=slots + 1, thread_name_prefix="sa-worker")
        self._thread = threading.Thread(target=self._run, name="sa-scheduler", daemon=True)
        self._router = threading.Thread(target=self._run_router, name="sa-router", daemon=True)

    def start(self) -> None:
        self._thread.start()
        self._router.start()
        self.service.route_ready.set()
        self.wake()

    def wake(self) -> None:
        self._wake.set()

    def _run_router(self) -> None:
        while not self._stopping.is_set():
            self.service.route_ready.wait()
            self.service.route_ready.clear()
            while not self._stopping.is_set() and self.service.route_next():
                self.wake()

    def _run(self) -> None:
        running = set()
        while not self._stopping.is_set():
            self._wake.wait()
            self._wake.clear()
            running = {future for future in running if not future.done()}
            while len(running) <= self.slots and not self._stopping.is_set():
                work = self.service.claim(allow_new=len(running) < self.slots)
                if work is None:
                    break
                future = self._pool.submit(self.service.execute, work)
                running.add(future)
                future.add_done_callback(lambda _: self.wake())

    def stop(self) -> None:
        self._stopping.set()
        self.service.route_ready.set()
        self.wake()

    def close(self) -> None:
        self.stop()
        if self._thread.ident is not None:
            self._thread.join()
        if self._router.ident is not None:
            self._router.join()
        self._pool.shutdown(wait=True)
