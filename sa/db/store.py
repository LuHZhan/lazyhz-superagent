"""Local, transactional business state. Native Codex history stays with Codex."""

from __future__ import annotations

import os
import sqlite3
import threading
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from .conversation_dao import ConversationDAO
from .event_dao import EventDAO
from .issue_dao import IssueDAO
from .recovery import recover_claims
from .task_views import iter_task_views
from .verification_schema import SCHEMA as VERIFICATION_SCHEMA
from .verification_schema import migrate_acceptance_sets, recover_steps


def identifier() -> str:
    return str(uuid.uuid4())


def now() -> str:
    return datetime.now(UTC).isoformat()


SCHEMA = """
CREATE TABLE IF NOT EXISTS ontology_versions (
    kind TEXT NOT NULL CHECK(kind IN ('domain','project')),
    scope TEXT NOT NULL, version INTEGER NOT NULL CHECK(version >= 1),
    content TEXT NOT NULL, digest TEXT NOT NULL, created_at TEXT NOT NULL,
    PRIMARY KEY(kind, scope, version)
);
CREATE TABLE IF NOT EXISTS workbench_preferences (
    name TEXT PRIMARY KEY, enabled INTEGER NOT NULL CHECK (enabled IN (0, 1))
);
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
CREATE TABLE IF NOT EXISTS message_attachments (
    message_id TEXT NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    reference_key TEXT NOT NULL,
    PRIMARY KEY(message_id, reference_key)
);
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
CREATE TABLE IF NOT EXISTS task_attachments (
    id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id),
    source_instance TEXT NOT NULL, reference_key TEXT NOT NULL, reference TEXT NOT NULL,
    name TEXT NOT NULL, kind TEXT NOT NULL, status TEXT NOT NULL,
    mime_type TEXT, content BLOB, error TEXT
);
CREATE INDEX IF NOT EXISTS attachments_by_task ON task_attachments(task_id);
""" + VERIFICATION_SCHEMA


class Store:
    def __init__(self, directory: Path, *, read_only: bool = False):
        """独占任务目录。独立复跑只读已有库，不触发迁移、恢复或调度。

        Args:
            directory: 本机 SA 任务数据目录。
            read_only: 只读模式下保留后台互斥锁并禁止修改任务库。
        """
        directory = Path(directory)
        if read_only:
            if not (directory / "tasks.sqlite3").is_file():
                raise ValueError("找不到原始 SA 任务库")
        else:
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
            if read_only:
                uri = (directory / "tasks.sqlite3").resolve().as_uri() + "?mode=ro"
                self._db = sqlite3.connect(uri, uri=True, check_same_thread=False)
                self._db.row_factory = sqlite3.Row
                return
            self._db = sqlite3.connect(directory / "tasks.sqlite3", check_same_thread=False)
            self._db.row_factory = sqlite3.Row
            self._db.execute("PRAGMA foreign_keys=ON")
            self._db.execute("PRAGMA journal_mode=WAL")
            version = self._db.execute("PRAGMA user_version").fetchone()[0]
            if version not in (0, 1, 2, 3, 4, 5, 6, 7, 8, 9):
                raise ValueError("无法识别此 SA 数据库版本")
            with self.transaction() as db:
                # 在脚本内显式开启事务，让建表、迁移和版本号更新一起提交或回滚。
                db.executescript("BEGIN IMMEDIATE;\n" + SCHEMA)
                if version < 7:
                    migrate_acceptance_sets(db)
                if version < 8:
                    columns = {row["name"] for row in db.execute("PRAGMA table_info(task_acceptance_criteria)")}
                    if "guidance_json" not in columns:
                        db.execute("ALTER TABLE task_acceptance_criteria ADD COLUMN guidance_json TEXT")
                if version < 9:
                    columns = {row["name"] for row in db.execute("PRAGMA table_info(task_acceptance_criteria)")}
                    if "vac_json" not in columns:
                        db.execute("ALTER TABLE task_acceptance_criteria ADD COLUMN vac_json TEXT")
                task_columns = {row["name"] for row in db.execute("PRAGMA table_info(tasks)")}
                if "workspace_kind" not in task_columns:
                    db.execute("ALTER TABLE tasks ADD COLUMN workspace_kind TEXT")
                if "merge_mode" not in task_columns:
                    db.execute("ALTER TABLE tasks ADD COLUMN merge_mode TEXT NOT NULL DEFAULT 'review'")
                columns = {row["name"] for row in db.execute("PRAGMA table_info(repository_requests)")}
                for name, definition in (("access", "TEXT NOT NULL DEFAULT 'write'"),
                                         ("granted_access", "TEXT"),
                                         ("granted_decision", "TEXT"), ("granted_cursor", "INTEGER"),
                                         ("request_cursor", "INTEGER NOT NULL DEFAULT 0"),
                                         ("workspace_kind", "TEXT NOT NULL DEFAULT 'worktree'")):
                    if name not in columns:
                        db.execute(f"ALTER TABLE repository_requests ADD COLUMN {name} {definition}")
                db.execute("UPDATE repository_requests SET granted_access=access WHERE status='ready' AND granted_access IS NULL")
                db.execute("UPDATE repository_requests SET granted_decision=decision,granted_cursor=decision_cursor WHERE status='ready' AND granted_cursor IS NULL")
                permission_columns = {row["name"] for row in db.execute("PRAGMA table_info(repository_permissions)")}
                for name in ("read_revision", "write_revision"):
                    if name not in permission_columns:
                        db.execute(f"ALTER TABLE repository_permissions ADD COLUMN {name} INTEGER NOT NULL DEFAULT 0")
                        db.execute(f"UPDATE repository_permissions SET {name}=revision")
                db.execute("PRAGMA user_version=9")
                recover_steps(db, now())
                recover_claims(db)
        except BaseException:
            self.close()
            raise

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        with self._guard, self._db:
            yield self._db

    def router_thinking_enabled(self) -> bool:
        with self.transaction() as db:
            row = db.execute("SELECT enabled FROM workbench_preferences WHERE name='router_thinking'").fetchone()
        return row is None or bool(row["enabled"])

    def set_router_thinking(self, enabled: bool) -> None:
        with self.transaction() as db:
            db.execute("""INSERT INTO workbench_preferences(name, enabled) VALUES ('router_thinking', ?)
                       ON CONFLICT(name) DO UPDATE SET enabled=excluded.enabled""", (enabled,))

    def listening_since(self, source_instance: str) -> float:
        with self.transaction() as db:
            return EventDAO.ensure_listening_since(db, source_instance)

    def tracked_issue_codes(self, source_instance: str) -> set[str]:
        with self.transaction() as db:
            return IssueDAO.list_tracked_codes(db, source_instance)

    def recorded_event_ids(self, source_instance: str, event_ids: list[str]) -> set[str]:
        with self.transaction() as db:
            return EventDAO.find_recorded_ids(db, source_instance, event_ids)

    @staticmethod
    def add_message(db: sqlite3.Connection, task_id: str, role: str, text: str) -> str:
        message_id = identifier()
        ConversationDAO.insert_message(db, message_id, task_id, role, text, now())
        return message_id

    def tasks(self) -> list[dict]:
        with self.transaction() as db:
            return [view for _, view in iter_task_views(db)]

    def close(self) -> None:
        with self._guard:
            if self._closed:
                return
            self._closed = True
            if hasattr(self, "_db"):
                self._db.close()
            self._lockfile.close()
