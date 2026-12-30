"""保存 SA 的本地业务状态，原生会话历史由 Codex 管理。"""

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
from .task_views import TaskView, iter_task_views
from .verification_schema import SCHEMA as VERIFICATION_SCHEMA
from .verification_schema import migrate_acceptance_sets, recover_steps


def identifier() -> str:
    return str(uuid.uuid4())


def now() -> str:
    return datetime.now(UTC).isoformat()


SCHEMA = (
    """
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
    workspace_kind TEXT, merge_mode TEXT NOT NULL DEFAULT 'review',
    worker_type_id TEXT NOT NULL DEFAULT 'codex',
    worker_type_name TEXT, worker_config_id TEXT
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
CREATE TABLE IF NOT EXISTS acp_sessions (
    worker_type_id TEXT NOT NULL, session_id TEXT NOT NULL,
    task_id TEXT NOT NULL REFERENCES tasks(id), worker_id TEXT NOT NULL, assignment_id TEXT NOT NULL,
    PRIMARY KEY(worker_type_id,session_id)
);
CREATE TABLE IF NOT EXISTS worker_deliveries (
    task_id TEXT NOT NULL REFERENCES tasks(id), run_id TEXT NOT NULL,
    worker_id TEXT NOT NULL, assignment_id TEXT NOT NULL,
    worker_type_id TEXT NOT NULL, config_id TEXT NOT NULL,
    phase TEXT NOT NULL CHECK(phase IN ('work','permission')),
    batch_id TEXT REFERENCES permission_batches(id), session_id TEXT NOT NULL,
    proposal TEXT, completed INTEGER NOT NULL DEFAULT 0, native_turn TEXT,
    PRIMARY KEY(task_id,run_id,phase)
);
CREATE TABLE IF NOT EXISTS task_attachments (
    id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id),
    source_instance TEXT NOT NULL, reference_key TEXT NOT NULL, reference TEXT NOT NULL,
    name TEXT NOT NULL, kind TEXT NOT NULL, status TEXT NOT NULL,
    mime_type TEXT, content BLOB, error TEXT
);
CREATE INDEX IF NOT EXISTS attachments_by_task ON task_attachments(task_id);
"""
    + VERIFICATION_SCHEMA
)


class Store:
    def __init__(self, directory: Path, *, read_only: bool = False) -> None:
        """独占数据目录后打开数据库，在同一启动事务内完成迁移和中断恢复。

        Args:
            directory: 本实例的数据库和进程锁目录。
            read_only: 独立复跑只读已有任务库，保留进程锁并跳过迁移及中断恢复。

        Raises:
            RuntimeError: 已有 SA 后台占用该目录。
            ValueError: 数据库版本无法识别。
            sqlite3.Error: 打开数据库、迁移或恢复失败。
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
        self._acquire_directory_lock()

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
            if version not in (0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11):
                raise ValueError("无法识别此 SA 数据库版本")
            with self.transaction() as db:
                self._migrate(db, version)
                db.execute("PRAGMA user_version=11")
                recover_steps(db, now())
                recover_claims(db)
        except BaseException:
            self.close()
            raise

    def _acquire_directory_lock(self) -> None:
        """设备或进程重启后，由操作系统释放的文件锁仍可重新领取。

        Raises:
            RuntimeError: 数据目录无法独占，关闭本次打开的锁文件。
        """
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

    @staticmethod
    def _migrate(db: sqlite3.Connection, version: int) -> None:
        """在启动事务中补齐旧表字段并回填已授权的仓库信息。

        Args:
            db: 已启用外键的数据库连接。
            version: 启动前读取的数据库版本号。
        """
        # 在脚本内显式开启事务，让建表、迁移和版本号更新一起提交或回滚。
        db.executescript("BEGIN IMMEDIATE;\n" + SCHEMA)
        if version < 7:
            migrate_acceptance_sets(db)
        if version < 8:
            columns = {row["name"] for row in db.execute("PRAGMA table_info(task_acceptance_criteria)")}
            if "guidance_json" not in columns:
                db.execute("ALTER TABLE task_acceptance_criteria ADD COLUMN guidance_json TEXT")
        # VaC 分支的 v9 可能已有规格，多 Worker 分支的 v10 仍需要补列。
        if version < 11:
            columns = {row["name"] for row in db.execute("PRAGMA table_info(task_acceptance_criteria)")}
            if "vac_json" not in columns:
                db.execute("ALTER TABLE task_acceptance_criteria ADD COLUMN vac_json TEXT")
        task_columns = {row["name"] for row in db.execute("PRAGMA table_info(tasks)")}
        if "workspace_kind" not in task_columns:
            db.execute("ALTER TABLE tasks ADD COLUMN workspace_kind TEXT")
        if "merge_mode" not in task_columns:
            db.execute("ALTER TABLE tasks ADD COLUMN merge_mode TEXT NOT NULL DEFAULT 'review'")
        if "worker_type_id" not in task_columns:
            db.execute("ALTER TABLE tasks ADD COLUMN worker_type_id TEXT NOT NULL DEFAULT 'codex'")
            db.execute("UPDATE tasks SET worker_type_id='demo' WHERE source='demo'")
        if "worker_config_id" not in task_columns:
            db.execute("ALTER TABLE tasks ADD COLUMN worker_config_id TEXT")
            db.execute("ALTER TABLE tasks ADD COLUMN worker_type_name TEXT")
        Store._migrate_repository_access(db)

    @staticmethod
    def _migrate_repository_access(db: sqlite3.Connection) -> None:
        """保留旧版工作区审批结果，并用原权限修订号初始化独立的读写版本。

        Args:
            db: 启动迁移事务的连接，不能在此单独提交。
        """
        columns = {row["name"] for row in db.execute("PRAGMA table_info(repository_requests)")}
        for name, definition in (
            ("access", "TEXT NOT NULL DEFAULT 'write'"),
            ("granted_access", "TEXT"),
            ("granted_decision", "TEXT"),
            ("granted_cursor", "INTEGER"),
            ("request_cursor", "INTEGER NOT NULL DEFAULT 0"),
            ("workspace_kind", "TEXT NOT NULL DEFAULT 'worktree'"),
        ):
            if name not in columns:
                db.execute(f"ALTER TABLE repository_requests ADD COLUMN {name} {definition}")
        db.execute(
            "UPDATE repository_requests SET granted_access=access WHERE status='ready' AND granted_access IS NULL"
        )
        db.execute(
            "UPDATE repository_requests SET granted_decision=decision,granted_cursor=decision_cursor WHERE status='ready' AND granted_cursor IS NULL"
        )
        permission_columns = {row["name"] for row in db.execute("PRAGMA table_info(repository_permissions)")}
        for name in ("read_revision", "write_revision"):
            if name not in permission_columns:
                db.execute(f"ALTER TABLE repository_permissions ADD COLUMN {name} INTEGER NOT NULL DEFAULT 0")
                db.execute(f"UPDATE repository_permissions SET {name}=revision")

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """串行使用共享连接，正常退出时提交，异常时回滚。

        Yields:
            当前业务操作使用的 SQLite 连接。
        """
        with self._guard, self._db:
            yield self._db

    def router_thinking_enabled(self) -> bool:
        """读取 Router 推理开关。

        Returns:
            本地保存的设置，尚未设置时默认开启。
        """
        with self.transaction() as db:
            row = db.execute("SELECT enabled FROM workbench_preferences WHERE name='router_thinking'").fetchone()
        return row is None or bool(row["enabled"])

    def set_router_thinking(self, enabled: bool) -> None:
        """保存 Router 推理偏好。

        Args:
            enabled: 后续路由是否开启推理。
        """
        with self.transaction() as db:
            db.execute(
                """INSERT INTO workbench_preferences(name, enabled) VALUES ('router_thinking', ?)
                       ON CONFLICT(name) DO UPDATE SET enabled=excluded.enabled""",
                (enabled,),
            )

    def listening_since(self, source_instance: str) -> float:
        """取得信源监听起点，首次访问时持久化当前时间。

        Args:
            source_instance: 独立记录监听起点的信源实例。

        Returns:
            该实例开始监听的时间戳。
        """
        with self.transaction() as db:
            return EventDAO.ensure_listening_since(db, source_instance)

    def tracked_issue_codes(self, source_instance: str) -> set[str]:
        """查询仍需向信源回查的在途工单。

        Args:
            source_instance: 待同步的信源实例。

        Returns:
            可能需要更新处理范围或关闭状态的工单编号。
        """
        with self.transaction() as db:
            return IssueDAO.list_tracked_codes(db, source_instance)

    def recorded_event_ids(self, source_instance: str, event_ids: list[str]) -> set[str]:
        """按信源实例筛出已受理的事件。

        Args:
            source_instance: 事件所属的信源实例。
            event_ids: 本次扫描的候选事件编号。

        Returns:
            已保存的事件编号集合。
        """
        with self.transaction() as db:
            return EventDAO.find_recorded_ids(db, source_instance, event_ids)

    @staticmethod
    def add_message(db: sqlite3.Connection, task_id: str, role: str, text: str) -> str:
        """在调用方事务中追加消息并分配编号。

        Args:
            db: 当前业务事务的连接。
            task_id: 所属任务。
            role: 消息发送方。
            text: 需持久化的消息正文。

        Returns:
            可用于关联附件或问题的消息编号。
        """
        message_id = identifier()
        ConversationDAO.insert_message(db, message_id, task_id, role, text, now())
        return message_id

    def tasks(self) -> list[TaskView]:
        """在同一事务中读取已持久化的任务视图。

        Returns:
            按创建顺序排列的任务，不包含本次执行临时加载的图片。
        """
        with self.transaction() as db:
            return [view for _, view in iter_task_views(db)]

    def close(self) -> None:
        """关闭数据库并释放目录锁，允许启动失败后重复清理。"""
        with self._guard:
            if self._closed:
                return
            self._closed = True
            if hasattr(self, "_db"):
                self._db.close()
            self._lockfile.close()
