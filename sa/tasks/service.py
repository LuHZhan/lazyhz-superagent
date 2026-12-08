"""Task ownership and durable input delivery."""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import traceback
from dataclasses import asdict, dataclass, replace
from time import monotonic

from ..errors import BackendError
from ..observability import safe_emit
from ..repositories import RepositoryCatalog
from ..routing.router import Router
from ..sources.coding.inbox import approval_event
from ..sources.trigger import Trigger
from ..workers.runtime import DeliveryUncertain, WorkerOutput
from ..workers.worker import Workers
from .materials import TaskMaterials
from .store import Store, can_follow_up, identifier, now
from .timing import TaskTiming
from .workspaces import PREPARE, TaskWorkspaces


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
    def __init__(self, store: Store, router: Router, workers: Workers,
                 repositories: RepositoryCatalog | None = None, *, trace=None):
        self.store = store
        self.trace = trace
        self.timing = TaskTiming()
        self.router = router
        self.workers = workers
        self.workspaces = TaskWorkspaces(store, repositories)
        self.materials = TaskMaterials(store)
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
        self.timing.observe_issue(self.store, self.trace, source_instance, issue)

    def tasks(self) -> list[dict]:
        with self.store.transaction() as db:
            tasks = []
            for row in db.execute("SELECT * FROM tasks ORDER BY rowid"):
                task = self.store.task_view(db, row)
                self.workspaces.worker_context(row, task, db)
                tasks.append(task)
            return tasks

    def repository_decision(self, task_id: str, question: str, decision: str) -> None:
        with self.store.transaction() as db:
            before = db.execute("SELECT decision FROM repository_requests WHERE task_id=? AND question_id=?",
                                (task_id, question)).fetchone()
            self.workspaces.decide(db, task_id, question, decision)
        if before is None or before["decision"] != decision:
            safe_emit(self.trace, "permission.decision", task_id=task_id,
                      data={"questionId": question, "decision": decision})
            self.timing.observe(self.store, self.trace, task_id, reason="repository_decision")

    def accept(self, trigger: Trigger, *, editing: object = None) -> str:
        received_at = now()
        if not all(isinstance(v, str) and v.strip() for v in
                   (trigger.source, trigger.source_instance, trigger.event_id, trigger.thread_id,
                    trigger.actor_id, trigger.content)):
            raise ValueError("事件缺少身份、来源或正文")
        is_local = trigger.source == "localhost"
        is_reply = is_local and bool(trigger.reply_to)
        kind = "reply" if is_reply else "input" if is_local else "accepted"
        worker_input = trigger.content
        if trigger.workspace_kind not in (None, "clone", "worktree") or trigger.merge_mode not in ("review", "auto"):
            raise ValueError("工作区模式或 MR 交付方式无效")
        with self.store.transaction() as db:
            old = db.execute("""SELECT task_id,data FROM events WHERE source_instance=? AND event_id=?""",
                             (trigger.source_instance, trigger.event_id)).fetchone()
            if old:
                if is_local and asdict(Trigger(**json.loads(old["data"]))) != asdict(trigger):
                    raise ValueError("原问题已收到其他答复" if is_reply else "此后续指令的请求标识已使用")
                if trigger.source == "local" and asdict(Trigger(**json.loads(old["data"]))) != asdict(trigger):
                    raise ValueError("此请求已提交其他任务内容，请刷新后重新创建")
                task_id = old["task_id"]
            elif is_local:
                task_id = self._reply(db, trigger) if is_reply else self._follow_up(db, trigger)
                if is_reply:
                    worker_input = self._permission_reply_input(db, trigger, task_id)
                priority = 1
            else:
                if trigger.task_id or trigger.reply_to:
                    raise ValueError("外部指令须由 Router 确定归属")
                task_id = identifier()
                blocked = _block_reason(db, trigger.source_instance, trigger.issue, initial=True)
                if trigger.source == "coding" and trigger.event_id == approval_event(trigger.issue):
                    visible = db.execute("""SELECT 1 FROM coding_inbox WHERE source_instance=?
                                         AND issue=? AND visible=1""",
                                         (trigger.source_instance, trigger.issue)).fetchone()
                    if blocked or not visible:
                        raise ValueError(blocked or "缺陷已离开当前监听范围，请刷新后查看")
                db.execute("""INSERT INTO tasks(id,source,source_instance,issue,title,instruction,description,
                           stage,status,error,workspace_kind,merge_mode) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                           (task_id, trigger.source, trigger.source_instance, trigger.issue,
                            trigger.title, trigger.content, trigger.description, "skipped" if blocked else "route",
                            "paused" if blocked else "queued", blocked, trigger.workspace_kind, trigger.merge_mode))
                priority = 0
            if not old:
                self.materials.add(db, task_id, trigger.source_instance, trigger.attachments)
                self.store.add_message(db, task_id, "user", trigger.content)
                db.execute("INSERT OR IGNORE INTO threads VALUES (?,?,?)",
                           (task_id, trigger.source_instance, trigger.thread_id))
                db.execute("""INSERT INTO events(source_instance,event_id,task_id,data,priority,state,worker_input)
                           VALUES (?,?,?,?,?,?,?)""",
                           (trigger.source_instance, trigger.event_id, task_id,
                            json.dumps(asdict(trigger), ensure_ascii=False), priority, "ready", worker_input))
        if not old:
            safe_emit(self.trace, f"task.{kind}", task_id=task_id,
                      data={"title": trigger.title, "text": trigger.content, "source": trigger.source,
                            "sourceInstance": trigger.source_instance, "threadId": trigger.thread_id,
                            "eventId": trigger.event_id, "questionId": trigger.reply_to, "receivedAt": received_at})
            if is_reply:
                self.timing.reply(self.store, self.trace, task_id, trigger.reply_to, editing, received_at)
            self.timing.observe(self.store, self.trace, task_id, reason=kind)
            if not is_local or is_reply:
                self.route_ready.set()
        return task_id

    @staticmethod
    def _permission_reply_input(db: sqlite3.Connection, trigger: Trigger, task_id: str) -> str:
        # The permission interpreter runs outside the execution session.
        # A reply to its question must carry the instruction it held back.
        question = db.execute("""SELECT b.run_id,m.text FROM permission_batches b JOIN messages m
                               ON b.question_id=m.id WHERE b.task_id=? AND b.question_id=? AND b.state='applied'""",
                              (task_id, trigger.reply_to)).fetchone()
        if question is None:
            return trigger.content
        original = db.execute("""SELECT worker_input FROM events WHERE task_id=? AND run_id=?
                               AND state='done' AND native_turn IS NULL""", (task_id, question["run_id"])).fetchone()
        if original is None:
            raise ValueError("无法核对权限澄清对应的原指令，已保留原问题")
        return (f"继续执行以下待办指令：\n{original['worker_input']}\n\n"
                f"权限澄清：\n{question['text']}\n\n"
                f"你的答复：\n{trigger.content}")

    @staticmethod
    def _follow_up(db: sqlite3.Connection, trigger: Trigger) -> str:
        task_id = trigger.task_id
        if not task_id:
            raise ValueError("请在原任务内发送后续指令")
        row = db.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        if not row or not can_follow_up(row):
            raise ValueError("当前任务无法继续处理，请刷新任务状态")
        blocked = _block_reason(db, row["source_instance"], row["issue"])
        if blocked:
            raise ValueError(blocked)
        db.execute("UPDATE tasks SET status='queued',error=NULL WHERE id=?", (task_id,))
        return task_id

    @staticmethod
    def _reply(db: sqlite3.Connection, trigger: Trigger) -> str:
        task_id = trigger.task_id
        if not task_id or not trigger.reply_to:
            raise ValueError("答复必须关联任务和原问题")
        row = db.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        if not row or row["status"] not in ("waiting", "paused") or row["question_id"] != trigger.reply_to:
            raise ValueError("该任务当前没有此待答问题")
        if db.execute("SELECT 1 FROM repository_requests WHERE task_id=? AND question_id=? AND status='pending'",
                      (task_id, trigger.reply_to)).fetchone():
            raise ValueError("请在仓库授权问题上为本任务选择允许或拒绝")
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
                              AND h.thread_id=? AND t.id!=?
                              AND (? IS NULL OR (t.workspace_kind=? AND t.merge_mode=?))
                              AND (t.worker_id IS NOT NULL OR
                              (t.status='paused' AND t.stage IN ('clarify','route')))""",
                              (original.source_instance, original.thread_id, task_id,
                               original.workspace_kind, original.workspace_kind, original.merge_mode))]
        started = monotonic()
        routing_id = identifier()
        routed_event = json.loads(events[-1]["data"])
        self.timing.claimed(self.trace, task_id, routing_id, phase="route",
                            source_instance=routed_event["source_instance"], event_id=routed_event["event_id"])
        safe_emit(self.trace, "router.started", component="router", task_id=task_id, run_id=routing_id,
                  data={"instruction": request.content, "title": request.title, "candidates": candidates,
                        "backend": type(self.router).__name__})
        try:
            observed = getattr(type(self.router), "route_observed", None)
            decision = (observed(self.router, request, candidates, self.trace, task_id) if callable(observed)
                        else self.router.route(request, candidates))
            if decision.action not in {"new", "existing", "clarify"}:
                raise ValueError("Router 返回了无效的任务分派")
            if decision.action == "existing" and decision.task_id not in {c["id"] for c in candidates}:
                raise ValueError("Router 返回了不在候选范围内的任务")
            if decision.action == "clarify" and not decision.summary.strip():
                raise ValueError("Router 缺少需要澄清的问题")
        except Exception as error:  # noqa: BLE001 - Router failures become durable task failures.
            with self.store.transaction() as db:
                db.execute("""UPDATE tasks SET status='failed',error=? WHERE id=? AND stage='route'
                           AND status='queued'""", (str(error), task_id))
            safe_emit(self.trace, "router.failed", component="router", task_id=task_id, run_id=routing_id,
                      data={"errorType": type(error).__name__, "durationMs": round((monotonic() - started) * 1000)})
            self.timing.observe(self.store, self.trace, task_id, reason="router_failed")
            return True
        target = task_id
        with self.store.transaction() as db:
            row = db.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
            if row["status"] != "queued":
                applied = False
            elif decision.action == "clarify":
                applied = True
                question = self.store.add_message(db, task_id, "assistant", decision.summary)
                db.execute("UPDATE tasks SET stage='clarify',status='waiting',question_id=? WHERE id=?",
                           (question, task_id))
            else:
                applied = True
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
                    db.execute("UPDATE tasks SET worker_id=?,assignment_id=?,stage='work' WHERE id=?",
                               (identifier(), identifier(), target))
        safe_emit(self.trace, "router.completed", component="router", task_id=task_id, run_id=routing_id,
                  data={"decision": asdict(decision), "applied": applied, "targetTaskId": target,
                        "durationMs": round((monotonic() - started) * 1000)})
        self.timing.observe(self.store, self.trace, target, reason="router_completed")
        return True

    @staticmethod
    def _merge_input(db: sqlite3.Connection, draft: str, target: str) -> None:
        TaskMaterials.merge(db, draft, target)
        task = db.execute("SELECT * FROM tasks WHERE id=?", (target,)).fetchone()
        if task["status"] in ("paused", "failed"):
            # Keep undelivered context together with the instruction that resumes this task.
            pending = db.execute("""SELECT worker_input FROM events WHERE task_id=? AND state='ready'
                                 AND source_instance!=? ORDER BY rowid""", (target, PREPARE)).fetchall()
            if pending:
                history = "\n".join(row["worker_input"] for row in pending)
                db.execute("""UPDATE events SET state='superseded' WHERE task_id=? AND state='ready'
                           AND source_instance!=?""", (target, PREPARE))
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
        question = db.execute("SELECT question_id FROM repository_requests WHERE task_id=? AND status='pending'",
                              (target,)).fetchone()
        if question:
            db.execute("UPDATE tasks SET status='waiting',question_id=?,error=NULL WHERE id=?",
                       (question["question_id"], target))
            return
        # An earlier uncertain send must be reconciled before any later input can run.
        db.execute("""UPDATE tasks SET status='queued',stage=CASE WHEN worker_id IS NULL THEN 'route' ELSE stage END,
                   error=NULL,question_id=NULL WHERE id=? AND status IN ('completed','paused','failed','waiting')""", (target,))

    def retry(self, task_id: str) -> str:
        with self.store.transaction() as db:
            task = db.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
            if not task or task["status"] != "failed":
                raise ValueError("仅能重试已确认失败且可重新投递的任务")
            db.execute("UPDATE tasks SET status='queued',error=NULL WHERE id=?", (task_id,))
        if task["stage"] == "route":
            self.route_ready.set()
        safe_emit(self.trace, "task.retry", task_id=task_id, data={"stage": task["stage"]})
        self.timing.observe(self.store, self.trace, task_id, reason="retry")
        return task_id

    def reconcile(self, task_id: str) -> bool:
        permission_result = self._reconcile_permissions(task_id)
        if permission_result is not None:
            return permission_result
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
            self.workspaces.worker_context(task, snapshot, db)
        output = self.workers.get(snapshot).recover(snapshot, event["native_session"], event["native_turn"])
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
            elif self.workspaces.permissions.pending(db, task):
                self.store.add_message(db, task_id, "system", "原回合已核对；先处理新指令的权限意图。")
                db.execute("UPDATE tasks SET status='queued',error=NULL,run_id=NULL WHERE id=?", (task_id,))
            else:
                self._publish_output(db, task_id, output)
        safe_emit(self.trace, "worker.reconciled", task_id=task_id, run_id=event["run_id"],
                  session_id=event["native_session"], turn_id=event["native_turn"],
                  data={"reason": "history_verified", "originalEndAt": None})
        self.timing.observe(self.store, self.trace, task_id, reason="reconciled")
        return True

    def retry_interrupted(self, task_id: str, expected_turn_id: str) -> str:
        """Continue only after the caller obtains an explicit user retry decision.

        This is deliberately separate from reconcile and the scheduler. Preserve
        the old attempt and use an internal input so interpreted permissions are
        neither replayed nor expanded.
        """
        if not isinstance(expected_turn_id, str) or not expected_turn_id.strip():
            raise ValueError("必须指定本人确认继续的原生回合 ID")

        def snapshot(db):
            task = db.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
            if (not task or task["status"] != "uncertain" or task["stage"] != "work"
                    or task["run_id"] is not None or not task["worker_id"] or not task["assignment_id"]
                    or not task["session_id"] or task["hold_reason"]
                    or _block_reason(db, task["source_instance"], task["issue"])):
                raise ValueError("任务已改变或暂停，不能继续原中断回合")
            event_rows = db.execute("SELECT * FROM events WHERE task_id=? ORDER BY rowid", (task_id,)).fetchall()
            pending = [row for row in event_rows if row["state"] not in ("done", "superseded")]
            if (len(pending) != 1 or pending[0]["state"] != "uncertain" or not pending[0]["run_id"]
                    or pending[0]["native_session"] != task["session_id"]
                    or pending[0]["native_turn"] != expected_turn_id):
                raise ValueError("待恢复投递不唯一、原回合不匹配或已有新输入，不能重新发送")
            event = pending[0]
            if (db.execute("SELECT 1 FROM workspace_operations WHERE task_id=? AND run_id=? LIMIT 1",
                           (task_id, event["run_id"])).fetchone()
                    or db.execute("""SELECT 1 FROM repository_requests WHERE task_id=?
                                  AND status IN ('pending','preparing','waiting_workspace')""",
                                  (task_id,)).fetchone()
                    or db.execute("SELECT 1 FROM permission_batches WHERE task_id=? AND state IN ('running','uncertain')",
                                  (task_id,)).fetchone()
                    or self.workspaces.permissions.pending(db, task)):
                raise ValueError("原回合含操作、待处理申请或未核对权限，不能重新发送")
            view = self.store.task_view(db, task)
            self.workspaces.worker_context(task, view, db)
            version = {"task": dict(task), "events": [dict(row) for row in event_rows], "view": view}
            for table in ("permission_progress", "repository_permissions", "permission_batches", "repository_requests"):
                version[table] = [dict(row) for row in db.execute(
                    f"SELECT * FROM {table} WHERE task_id=? ORDER BY rowid", (task_id,))]
            return task, event, view, version

        with self.store.transaction() as db:
            _, event, view, before = snapshot(db)
        if self.workers.get(view).confirm_interrupted(view, event["native_session"], expected_turn_id) is not True:
            raise BackendError("原回合尚未确认中断、历史不完整或已有执行内容，不能重新发送")
        with self.store.transaction() as db:
            task, event, _, current = snapshot(db)
            if current != before:
                raise ValueError("核对期间任务或权限已改变，不能重新发送")
            db.execute("UPDATE events SET state='superseded' WHERE source_instance=? AND event_id=?",
                       (event["source_instance"], event["event_id"]))
            self.workspaces._enqueue(db, task, "sa:continuation", event["worker_input"])
            self.store.add_message(db, task_id, "system",
                "已按本人明确要求继续；原回合已确认中断且无执行内容，保留原投递记录及已核对权限。")
        self.timing.observe(self.store, self.trace, task_id, reason="retry_interrupted")
        return task_id

    def _reconcile_permissions(self, task_id: str) -> bool | None:
        with self.store.transaction() as db:
            task = db.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
            if not task or task["status"] != "uncertain":
                return None
            batch = db.execute("SELECT * FROM permission_batches WHERE task_id=? AND state='uncertain'",
                               (task_id,)).fetchone()
            if batch is None:
                return None
            if not batch["native_session"] or not batch["native_turn"]:
                return False
            batch = dict(batch)
            snapshot = self.store.task_view(db, task)
        value = self.workers.get(snapshot).read_permissions(snapshot, batch["native_session"], batch["native_turn"])
        if value is None:
            return False
        with self.store.transaction() as db:
            task = db.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
            latest = db.execute("SELECT state FROM permission_batches WHERE id=?", (batch["id"],)).fetchone()
            if task["status"] != "uncertain" or latest["state"] != "uncertain":
                return False
            question = self.workspaces.permissions.apply(db, task, batch, value)
            db.execute("UPDATE events SET state=? WHERE task_id=? AND run_id=? AND state='uncertain'",
                       ("done" if question else "ready", task_id, batch["run_id"]))
            reason = task["hold_reason"] or _block_reason(db, task["source_instance"], task["issue"])
            db.execute("UPDATE tasks SET status=?,error=?,question_id=?,run_id=NULL WHERE id=?",
                       ("paused" if reason else ("waiting" if question else "queued"), reason, question, task_id))
        self.timing.observe(self.store, self.trace, task_id, reason="permissions_reconciled")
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
            self.workspaces.worker_context(row, task, db)
            task["continuation"] = bool(event["priority"])
            run_id = identifier()
            task["runId"] = run_id
            db.execute("UPDATE tasks SET status='running',run_id=? WHERE id=?", (run_id, task["id"]))
            db.execute("""UPDATE events SET state='running',run_id=?,native_session=NULL,native_turn=NULL
                       WHERE source_instance=? AND event_id=?""",
                       (run_id, event["source_instance"], event["event_id"]))
            run = Run(run_id, task, Trigger(**json.loads(event["data"])), event["worker_input"])
        self.timing.claimed(self.trace, task["id"], run_id, phase="work",
                            source_instance=event["source_instance"], event_id=event["event_id"])
        self.timing.observe(self.store, self.trace, task["id"], reason="claimed")
        return run

    def execute(self, run: Run) -> None:
        try:
            self._execute(run)
        finally:
            # 包括权限提问、工作区准备、暂停与过期结果，不依赖某条成功路径。
            self.timing.observe(self.store, self.trace, run.task["id"], reason="execution_returned")

    def _execute(self, run: Run) -> None:
        if not self.resolve_permissions(run):
            return
        if run.event.source_instance == PREPARE:
            self.workspaces.prepare(run)
            return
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
            safe_emit(self.trace, "worker.session", component="worker", task_id=task_id,
                      run_id=run.id, session_id=session_id, turn_id=native_turn_id)

        try:
            self.materials.prepare(task_id)
            manifest, images = self.materials.worker_input(task_id)
            run.task["attachments"], run.task["inputImages"] = manifest, images
            worker = self.workers.get(run.task)
            started = monotonic()
            safe_emit(self.trace, "worker.started", component="worker", task_id=task_id, run_id=run.id,
                      session_id=run.task.get("threadId"),
                      data={"text": run.text, "backend": worker.runtime_name,
                            "assignmentId": run.task.get("assignmentId")})
            returned = False
            try:
                answer = worker.execute(run.task, run.text, save_session)
                self._validate_output(answer)
                returned = True
            finally:
                # 本地调用已结束不等于模型成功，也不意味着随后结果一定被业务采用。
                safe_emit(self.trace, "worker.ended", component="worker", task_id=task_id, run_id=run.id,
                          session_id=run.task.get("threadId"),
                          data={"durationMs": round((monotonic() - started) * 1000),
                                "status": "returned" if returned else "error", "boundary": "runtime_call"})
        except Exception as error:  # noqa: BLE001 - Preserve uncertain delivery for every backend failure.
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
            safe_emit(self.trace, "worker.failed", component="worker", task_id=task_id, run_id=run.id,
                      session_id=task["native_session"], turn_id=task["native_turn"],
                      data={"status": "uncertain" if uncertain else "failed", "error": message})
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
            if self.workspaces.permissions.pending(db, task):
                # A later owner message supersedes this Turn's proposed question or
                # repository request; never let a stale output restore permission.
                self.store.add_message(db, task_id, "system", "旧回合已结束；先核对新指令的权限意图，再继续任务。")
                db.execute("UPDATE tasks SET status='queued',run_id=NULL,error=NULL WHERE id=?", (task_id,))
                return
            self._publish_output(db, task_id, answer)
        safe_emit(self.trace, "worker.completed", component="worker", task_id=task_id, run_id=run.id,
                  session_id=task["session_id"], data={"output": asdict(answer)})

    def resolve_permissions(self, run: Run) -> bool:
        """Interpret owner messages in a separate Worker step before any work tools."""
        with self.store.transaction() as db:
            row = db.execute("SELECT * FROM tasks WHERE id=?", (run.task["id"],)).fetchone()
            if row["run_id"] != run.id:
                return False
            if row["status"] != "running":
                # A pause/reopen can happen between claim and execution. Release
                # this stale claim so the explicit continuation can be selected.
                db.execute("UPDATE events SET state='superseded' WHERE task_id=? AND run_id=? AND state='running'",
                           (row["id"], run.id))
                db.execute("UPDATE tasks SET run_id=NULL WHERE id=?", (row["id"],))
                return False
            try:
                batch = self.workspaces.permissions.begin(db, row, run.id)
            except ValueError as error:
                db.execute("UPDATE events SET state='ready' WHERE task_id=? AND run_id=?", (row["id"], run.id))
                db.execute("UPDATE tasks SET status='failed',error=?,run_id=NULL WHERE id=?",
                           (f"权限解析未发送：{error}", row["id"]))
                return False
        if batch is None:
            return True
        completed = False
        safe_emit(self.trace, "permission.started", component="permission_interpreter", task_id=run.task["id"],
                  run_id=run.id, data={"batchId": batch["id"], "context": json.loads(batch["context"])})

        def save_permission(session_id: str, turn_id: str | None = None):
            if not isinstance(session_id, str) or not session_id.strip():
                raise BackendError("权限解析缺少有效会话标识")
            if turn_id is not None and (not isinstance(turn_id, str) or not turn_id.strip()):
                raise DeliveryUncertain("权限解析回合标识无效")
            with self.store.transaction() as db:
                current = db.execute("SELECT * FROM permission_batches WHERE id=?", (batch["id"],)).fetchone()
                task = db.execute("SELECT * FROM tasks WHERE id=?", (run.task["id"],)).fetchone()
                if current["native_session"] and current["native_session"] != session_id:
                    raise BackendError("权限解析会话不匹配")
                if task["run_id"] != run.id or (turn_id is None and task["status"] != "running"):
                    raise BackendError("任务已暂停，停止权限解析投递")
                db.execute("UPDATE permission_batches SET native_session=?,native_turn=COALESCE(?,native_turn) WHERE id=?",
                           (session_id, turn_id, batch["id"]))
            safe_emit(self.trace, "permission.session", component="permission_interpreter", task_id=run.task["id"],
                      run_id=run.id, session_id=session_id, turn_id=turn_id, data={"batchId": batch["id"]})
        try:
            interpreter = self.workers.get(run.task).interpret_permissions
            # The execution session/history and BUG description are intentionally
            # absent from context. The runtime only uses task for identity binding.
            identity = {key: run.task[key] for key in ("id", "workerId", "assignmentId")}
            value = interpreter(identity, json.loads(batch["context"]), save_permission)
            completed = True
            with self.store.transaction() as db:
                row = db.execute("SELECT * FROM tasks WHERE id=?", (run.task["id"],)).fetchone()
                if row["run_id"] != run.id:
                    raise BackendError("权限解析对应的任务执行已改变")
                question = self.workspaces.permissions.apply(db, row, batch, value)
                pending = self.workspaces.permissions.pending(db, row)
                reason = row["hold_reason"] or _block_reason(db, row["source_instance"], row["issue"])
                if question or pending or reason or row["status"] != "running":
                    db.execute("UPDATE events SET state=? WHERE task_id=? AND run_id=?",
                               ("done" if question else "ready", row["id"], run.id))
                    db.execute("UPDATE tasks SET status=?,run_id=NULL,question_id=?,error=? WHERE id=?",
                               ("paused" if reason or row["status"] == "paused" else ("waiting" if question else "queued"),
                                question, reason, row["id"]))
                    proceed = False
                else:
                    run.task.update(self.store.task_view(db, row))
                    self.workspaces.worker_context(row, run.task, db)
                    proceed = True
            # Report applied permissions only after the business transaction commits.
            safe_emit(self.trace, "permission.completed", component="permission_interpreter",
                      task_id=run.task["id"], run_id=run.id,
                      data={"batchId": batch["id"], "result": value, "questionId": question})
            return proceed
        except Exception as error:
            with self.store.transaction() as db:
                current = db.execute("SELECT * FROM permission_batches WHERE id=?", (batch["id"],)).fetchone()
                task = db.execute("SELECT * FROM tasks WHERE id=?", (run.task["id"],)).fetchone()
                if current["state"] == "applied":
                    raise
                uncertain = not completed and (current["native_session"] is not None or isinstance(error, DeliveryUncertain))
                detail = str(error) if isinstance(error, BackendError) else f"权限意图结果无法通过校验（{type(error).__name__}）"
                db.execute("UPDATE permission_batches SET state=?,error=? WHERE id=?",
                           ("uncertain" if uncertain else "failed", detail, batch["id"]))
                db.execute("UPDATE events SET state=? WHERE task_id=? AND run_id=?",
                           ("uncertain" if uncertain else "ready", run.task["id"], run.id))
                db.execute("UPDATE tasks SET status=?,error=?,run_id=NULL WHERE id=? AND run_id=?",
                           ("uncertain" if uncertain else ("paused" if task["hold_reason"] else "failed"),
                            task["hold_reason"] or detail, run.task["id"], run.id))
            safe_emit(self.trace, "permission.failed", component="permission_interpreter", task_id=run.task["id"],
                      run_id=run.id, data={"batchId": batch["id"], "error": detail, "uncertain": uncertain})
            return False

    @staticmethod
    def _validate_output(output: WorkerOutput) -> None:
        if (not isinstance(output, WorkerOutput) or output.kind not in ("question", "result", "repository_request")
                or not isinstance(output.text, str) or not output.text.strip()):
            raise DeliveryUncertain("Worker 已执行，但返回内容无法确认为问题或结果")
        if output.kind == "repository_request" and (
                not isinstance(output.repository_id, str) or not 0 < len(output.repository_id) <= 128
                or len(output.text) > 4000 or output.access not in ("read", "write")):
            raise DeliveryUncertain("Worker 的仓库请求缺少有效仓库标识或原因过长")

    def _publish_output(self, db: sqlite3.Connection, task_id: str, answer: WorkerOutput) -> None:
        if answer.kind == "repository_request":
            self.workspaces.request(db, task_id, answer.repository_id, answer.text, answer.access)
            db.execute("""UPDATE workspace_operations SET state='completed',finished_at=?
                          WHERE task_id=? AND tool='workspace_request' AND state='pending'""", (now(), task_id))
            return
        message_id = self.store.add_message(db, task_id, "assistant", answer.text)
        waiting = answer.kind == "question"
        more = db.execute("SELECT 1 FROM events WHERE task_id=? AND state='ready' LIMIT 1", (task_id,)).fetchone()
        status = "waiting" if waiting else ("queued" if more else "completed")
        db.execute("UPDATE tasks SET status=?,question_id=?,run_id=NULL,error=NULL WHERE id=?",
                   (status, message_id if waiting else None, task_id))
