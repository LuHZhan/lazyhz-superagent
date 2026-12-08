"""Local, transactional business state. Native Codex history stays with Codex."""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from .materials import SCHEMA as MATERIALS_SCHEMA
from .materials import TaskMaterials


def identifier() -> str:
    return str(uuid.uuid4())


def now() -> str:
    return datetime.now(UTC).isoformat()


def can_follow_up(row: sqlite3.Row) -> bool:
    return bool(row["stage"] == "work" and row["status"] == "completed" and row["worker_id"]
                and row["assignment_id"] and row["session_id"] and not row["question_id"]
                and not row["run_id"] and not row["hold_reason"])


SCHEMA = """
CREATE TABLE IF NOT EXISTS listeners (
    source_instance TEXT PRIMARY KEY, since REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS issues (
    source_instance TEXT NOT NULL, issue TEXT NOT NULL,
    in_scope INTEGER NOT NULL, closed INTEGER NOT NULL,
    PRIMARY KEY(source_instance,issue)
);
CREATE TABLE IF NOT EXISTS coding_inbox (
    source_instance TEXT NOT NULL, issue TEXT NOT NULL, data TEXT NOT NULL,
    visible INTEGER NOT NULL, draft TEXT, draft_at REAL, draft_id TEXT,
    PRIMARY KEY(source_instance,issue)
);
CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY, source TEXT NOT NULL, source_instance TEXT NOT NULL,
    issue TEXT NOT NULL, title TEXT NOT NULL, instruction TEXT NOT NULL, description TEXT NOT NULL,
    stage TEXT NOT NULL, status TEXT NOT NULL, worker_id TEXT, assignment_id TEXT,
    session_id TEXT, question_id TEXT, run_id TEXT, error TEXT, hold_reason TEXT,
    workspace_kind TEXT, merge_mode TEXT NOT NULL DEFAULT 'review'
);
CREATE INDEX IF NOT EXISTS tasks_awaiting_router ON tasks(stage,status)
WHERE stage='route' AND status='queued';
CREATE TABLE IF NOT EXISTS events (
    source_instance TEXT NOT NULL, event_id TEXT NOT NULL,
    task_id TEXT NOT NULL REFERENCES tasks(id), data TEXT NOT NULL,
    priority INTEGER NOT NULL, state TEXT NOT NULL, worker_input TEXT NOT NULL,
    run_id TEXT, native_session TEXT, native_turn TEXT,
    PRIMARY KEY(source_instance,event_id)
);
CREATE INDEX IF NOT EXISTS events_queue ON events(task_id,state,priority);
CREATE TABLE IF NOT EXISTS task_aliases (
    draft_id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id)
);
CREATE INDEX IF NOT EXISTS aliases_by_task ON task_aliases(task_id);
CREATE TABLE IF NOT EXISTS threads (
    task_id TEXT NOT NULL REFERENCES tasks(id), source_instance TEXT NOT NULL,
    thread_id TEXT NOT NULL, PRIMARY KEY(task_id,source_instance,thread_id)
);
CREATE INDEX IF NOT EXISTS thread_tasks ON threads(source_instance,thread_id);
CREATE TABLE IF NOT EXISTS messages (
    id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id),
    role TEXT NOT NULL, text TEXT NOT NULL, at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS task_messages ON messages(task_id);
CREATE TABLE IF NOT EXISTS repository_requests (
    task_id TEXT NOT NULL REFERENCES tasks(id), repo_id TEXT NOT NULL,
    reason TEXT NOT NULL, status TEXT NOT NULL, config TEXT NOT NULL,
    question_id TEXT UNIQUE, decision TEXT, decision_cursor INTEGER,
    branch TEXT, base_sha TEXT, worktree_path TEXT, error TEXT,
    PRIMARY KEY(task_id,repo_id)
);
CREATE TABLE IF NOT EXISTS workspace_operations (
    id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id),
    run_id TEXT NOT NULL, tool TEXT NOT NULL, arguments TEXT NOT NULL,
    state TEXT NOT NULL, result TEXT, started_at TEXT NOT NULL, finished_at TEXT
);
CREATE INDEX IF NOT EXISTS workspace_operations_by_task ON workspace_operations(task_id);
CREATE TABLE IF NOT EXISTS permission_progress (
    task_id TEXT PRIMARY KEY REFERENCES tasks(id), cursor INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS repository_permissions (
    task_id TEXT NOT NULL REFERENCES tasks(id), repo_id TEXT NOT NULL, config TEXT NOT NULL,
    read_effect TEXT NOT NULL, write_effect TEXT NOT NULL, revision INTEGER NOT NULL,
    read_revision INTEGER NOT NULL DEFAULT 0, write_revision INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(task_id,repo_id)
);
CREATE TABLE IF NOT EXISTS permission_batches (
    id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id), run_id TEXT NOT NULL,
    cursor INTEGER NOT NULL, context TEXT NOT NULL, configs TEXT NOT NULL,
    state TEXT NOT NULL, native_session TEXT, native_turn TEXT, result TEXT,
    question_id TEXT, error TEXT
);
CREATE INDEX IF NOT EXISTS permission_batches_by_task ON permission_batches(task_id,state);
""" + MATERIALS_SCHEMA


class Store:
    def __init__(self, directory: Path):
        directory = Path(directory)
        directory.mkdir(parents=True, exist_ok=True)
        self._guard = threading.RLock()
        self._lockfile = (directory / "backend.lock").open("a+b")
        self._closed = False
        try:
            if os.name == "nt":
                import msvcrt

                self._lockfile.seek(0)
                msvcrt.locking(self._lockfile.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(self._lockfile, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            self._lockfile.close()
            raise RuntimeError("此任务目录已有 SA 后台运行") from error

        try:
            self._db = sqlite3.connect(directory / "tasks.sqlite3", check_same_thread=False)
            self._db.row_factory = sqlite3.Row
            self._db.execute("PRAGMA foreign_keys=ON")
            self._db.execute("PRAGMA journal_mode=WAL")
            version = self._db.execute("PRAGMA user_version").fetchone()[0]
            if version not in (0, 1, 2, 3, 4, 5):
                raise ValueError("无法识别此 SA 数据库版本")
            self._db.executescript(SCHEMA)
            with self.transaction() as db:
                task_columns = {r[1] for r in db.execute("PRAGMA table_info(tasks)")}
                if "workspace_kind" not in task_columns:
                    db.execute("ALTER TABLE tasks ADD COLUMN workspace_kind TEXT")
                if "merge_mode" not in task_columns:
                    db.execute("ALTER TABLE tasks ADD COLUMN merge_mode TEXT NOT NULL DEFAULT 'review'")
                columns = {r[1] for r in db.execute("PRAGMA table_info(repository_requests)")}
                for name, definition in (("access", "TEXT NOT NULL DEFAULT 'write'"),
                                         ("granted_access", "TEXT"),
                                         ("granted_decision", "TEXT"), ("granted_cursor", "INTEGER"),
                                         ("request_cursor", "INTEGER NOT NULL DEFAULT 0"),
                                         ("workspace_kind", "TEXT NOT NULL DEFAULT 'worktree'")):
                    if name not in columns:
                        db.execute(f"ALTER TABLE repository_requests ADD COLUMN {name} {definition}")
                db.execute("UPDATE repository_requests SET granted_access=access WHERE status='ready' AND granted_access IS NULL")
                db.execute("UPDATE repository_requests SET granted_decision=decision,granted_cursor=decision_cursor WHERE status='ready' AND granted_cursor IS NULL")
                permission_columns = {r[1] for r in db.execute("PRAGMA table_info(repository_permissions)")}
                for name in ("read_revision", "write_revision"):
                    if name not in permission_columns:
                        db.execute(f"ALTER TABLE repository_permissions ADD COLUMN {name} INTEGER NOT NULL DEFAULT 0")
                        db.execute(f"UPDATE repository_permissions SET {name}=revision")
                db.execute("UPDATE workspace_operations SET state='uncertain' WHERE state='running'")
                db.execute("PRAGMA user_version=5")
                self._recover_claims(db)
        except BaseException:
            self.close()
            raise

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        with self._guard, self._db:
            yield self._db

    def listening_since(self, source_instance: str) -> float:
        with self.transaction() as db:
            db.execute("INSERT OR IGNORE INTO listeners VALUES (?,?)", (source_instance, time.time()))
            return db.execute("SELECT since FROM listeners WHERE source_instance=?", (source_instance,)).fetchone()[0]

    def tracked_issue_codes(self, source_instance: str) -> set[str]:
        with self.transaction() as db:
            rows = db.execute("""SELECT DISTINCT t.issue FROM tasks t
                              WHERE t.source_instance=? AND t.source='coding' AND t.stage!='skipped'
                              AND t.status!='completed' AND NOT EXISTS (
                                  SELECT 1 FROM issues i WHERE i.source_instance=t.source_instance
                                  AND i.issue=t.issue AND i.in_scope=0)""", (source_instance,))
            return {row["issue"] for row in rows}

    def recorded_event_ids(self, source_instance: str, event_ids: list[str]) -> set[str]:
        recorded = set()
        with self.transaction() as db:
            for start in range(0, len(event_ids), 500):
                batch = event_ids[start:start + 500]
                placeholders = ",".join("?" for _ in batch)
                rows = db.execute(f"SELECT event_id FROM events WHERE source_instance=? "
                                  f"AND event_id IN ({placeholders})", (source_instance, *batch))
                recorded.update(row["event_id"] for row in rows)
        return recorded

    @staticmethod
    def _recover_claims(db: sqlite3.Connection) -> None:
        # WorkerRuntime must record this attempt's session before sending turn/start.
        claims = db.execute("""SELECT t.id,t.run_id,t.status,t.hold_reason,e.state,e.native_session
                            FROM tasks t LEFT JOIN events e ON e.task_id=t.id AND e.run_id=t.run_id
                            WHERE t.run_id IS NOT NULL""").fetchall()
        for claim in claims:
            permission = db.execute("SELECT * FROM permission_batches WHERE task_id=? AND run_id=? AND state='running'",
                                    (claim["id"], claim["run_id"])).fetchone()
            permission_sent = permission is not None and permission["native_session"] is not None
            if permission:
                db.execute("UPDATE permission_batches SET state=? WHERE id=?",
                           ("uncertain" if permission_sent else "failed", permission["id"]))
            if claim["state"] == "running" and claim["native_session"] is None and not permission_sent:
                state = "superseded" if claim["status"] == "queued" else "ready"
                status = "paused" if claim["hold_reason"] else "queued"
                error = claim["hold_reason"]
            else:
                state, status = "uncertain", "uncertain"
                error = "上次执行中断，请核对原 Worker 会话和输入投递记录"
            db.execute("UPDATE events SET state=? WHERE task_id=? AND run_id=? AND state='running'",
                       (state, claim["id"], claim["run_id"]))
            db.execute("UPDATE tasks SET status=?,error=?,run_id=NULL WHERE id=?",
                       (status, error, claim["id"]))

    @staticmethod
    def add_message(db: sqlite3.Connection, task_id: str, role: str, text: str) -> str:
        message_id = identifier()
        db.execute("INSERT INTO messages VALUES (?,?,?,?,?)", (message_id, task_id, role, text, now()))
        return message_id

    @staticmethod
    def task_labels(db: sqlite3.Connection, task_id: str) -> list[dict]:
        """Keep each source Thread's latest accepted snapshot across local continuations."""
        threads = set()
        labels = {}
        for row in db.execute("SELECT data FROM events WHERE task_id=? ORDER BY rowid DESC", (task_id,)):
            event = json.loads(row["data"])
            # Old events without labels do not replace a later, explicit snapshot.
            if event.get("source") != "coding" or "labels" not in event:
                continue
            thread = (event["source_instance"], event["thread_id"])
            if thread in threads:
                continue
            threads.add(thread)
            for label in event["labels"]:
                key = (label["id"], label["name"], label["color"])
                labels.setdefault(key, label)
        return list(labels.values())

    @staticmethod
    def task_view(db: sqlite3.Connection, row: sqlite3.Row) -> dict:
        evidence = db.execute("""SELECT 1 FROM events WHERE task_id=? AND state='uncertain'
                              AND native_session=? AND native_turn IS NOT NULL AND run_id IS NOT NULL LIMIT 1""",
                              (row["id"], row["session_id"])).fetchone()
        permission_evidence = db.execute("""SELECT 1 FROM permission_batches WHERE task_id=?
            AND state='uncertain' AND native_session IS NOT NULL AND native_turn IS NOT NULL""", (row["id"],)).fetchone()
        messages = db.execute(
            "SELECT id,role,text,at FROM messages WHERE task_id=? ORDER BY rowid", (row["id"],)
        )
        aliases = db.execute("SELECT draft_id FROM task_aliases WHERE task_id=? ORDER BY rowid", (row["id"],))
        pending = db.execute("SELECT count(*) FROM events WHERE task_id=? AND state='ready'", (row["id"],)).fetchone()[0]
        repositories = [dict(entry) for entry in db.execute(
            """SELECT repo_id AS repoId, reason, status, question_id AS questionId, branch,
                      base_sha AS baseSha, worktree_path AS worktreePath, error,
                      CASE WHEN json_valid(config) THEN json_extract(config,'$[2]') END AS baseBranch,
                      access, granted_access AS grantedAccess, workspace_kind AS workspaceKind
               FROM repository_requests WHERE task_id=? ORDER BY rowid""", (row["id"],))]
        repository_question = any(item["status"] == "pending" and item["questionId"] == row["question_id"]
                                  for item in repositories)
        blocked = db.execute("""SELECT 1 FROM issues WHERE source_instance=? AND issue=?
                             AND (closed=1 OR in_scope=0)""", (row["source_instance"], row["issue"])).fetchone()
        return {
            "workspaceKind": row["workspace_kind"],
            "mergeMode": row["merge_mode"],
            "id": row["id"], "source": row["source"], "issue": row["issue"],
            "attachments": TaskMaterials.view(db, row["id"]),
            "labels": Store.task_labels(db, row["id"]),
            "title": row["title"], "instruction": row["instruction"], "description": row["description"],
            "status": row["status"], "error": row["error"],
            "canFollowUp": can_follow_up(row) and not blocked,
            "retryable": row["status"] == "failed",
            "reconcilable": row["status"] == "uncertain" and bool(evidence or permission_evidence),
            "workerId": row["worker_id"], "assignmentId": row["assignment_id"],
            "runId": row["run_id"],
            "threadId": row["session_id"], "questionId": row["question_id"],
            "repositories": repositories, "questionKind": "repository" if repository_question else None,
            "permissions": [dict(item) for item in db.execute(
                """SELECT repo_id AS repositoryId,read_effect AS read,write_effect AS write,revision
                   FROM repository_permissions WHERE task_id=? ORDER BY repo_id""", (row["id"],))],
            "workspaceOperations": [dict(op) | {"result": json.loads(op["result"]) if op["result"] else None}
                for op in db.execute("""SELECT id,tool,state,result,started_at AS startedAt,finished_at AS finishedAt
                                      FROM workspace_operations WHERE task_id=? ORDER BY rowid DESC LIMIT 30""", (row["id"],))],
            "mergedTaskIds": [a["draft_id"] for a in aliases], "pendingInputs": pending,
            "messages": [dict(message) for message in messages],
        }

    def tasks(self) -> list[dict]:
        with self.transaction() as db:
            return [self.task_view(db, row) for row in db.execute("SELECT * FROM tasks ORDER BY rowid")]

    def close(self) -> None:
        with self._guard:
            if self._closed:
                return
            self._closed = True
            if hasattr(self, "_db"):
                self._db.close()
            self._lockfile.close()
