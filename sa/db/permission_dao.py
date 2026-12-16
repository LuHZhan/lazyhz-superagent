"""任务的仓库权限查询与权限解析批次读写。"""

import sqlite3


class PermissionDAO:
    @staticmethod
    def get_by_repository(db: sqlite3.Connection, task_id: str, repo_id: str) -> sqlite3.Row | None:
        return db.execute("SELECT * FROM repository_permissions WHERE task_id=? AND repo_id=?",
                          (task_id, repo_id)).fetchone()

    @staticmethod
    def list_by_task(db: sqlite3.Connection, task_id: str) -> list[dict]:
        rows = db.execute("""SELECT repo_id AS repositoryId,read_effect AS read,write_effect AS write,revision
                           FROM repository_permissions WHERE task_id=? ORDER BY repo_id""", (task_id,))
        return [dict(row) for row in rows]

    @staticmethod
    def has_recoverable_batch(db: sqlite3.Connection, task_id: str) -> bool:
        row = db.execute("""SELECT 1 FROM permission_batches WHERE task_id=? AND state='uncertain'
                          AND native_session IS NOT NULL AND native_turn IS NOT NULL LIMIT 1""", (task_id,)).fetchone()
        return row is not None

    @staticmethod
    def get_applied_question(db: sqlite3.Connection, task_id: str, question_id: str | None) -> sqlite3.Row | None:
        return db.execute("""SELECT b.run_id,m.text FROM permission_batches b JOIN messages m
                           ON b.question_id=m.id WHERE b.task_id=? AND b.question_id=? AND b.state='applied'""",
                          (task_id, question_id)).fetchone()

    @staticmethod
    def has_unresolved_batches(db: sqlite3.Connection, task_id: str) -> bool:
        row = db.execute("""SELECT 1 FROM permission_batches WHERE task_id=?
                          AND state IN ('running','uncertain') LIMIT 1""", (task_id,)).fetchone()
        return row is not None

    @staticmethod
    def get_retry_snapshot(db: sqlite3.Connection, task_id: str) -> dict[str, list[dict]]:
        """按稳定顺序保留所有字段，用于核对重试期间权限是否变化。"""
        return {
            "permission_progress": [dict(row) for row in db.execute(
                "SELECT * FROM permission_progress WHERE task_id=? ORDER BY rowid", (task_id,))],
            "repository_permissions": [dict(row) for row in db.execute(
                "SELECT * FROM repository_permissions WHERE task_id=? ORDER BY rowid", (task_id,))],
            "permission_batches": [dict(row) for row in db.execute(
                "SELECT * FROM permission_batches WHERE task_id=? ORDER BY rowid", (task_id,))],
        }

    @staticmethod
    def get_uncertain_batch(db: sqlite3.Connection, task_id: str) -> sqlite3.Row | None:
        return db.execute("SELECT * FROM permission_batches WHERE task_id=? AND state='uncertain'",
                          (task_id,)).fetchone()

    @staticmethod
    def get_batch(db: sqlite3.Connection, batch_id: str) -> sqlite3.Row | None:
        return db.execute("SELECT * FROM permission_batches WHERE id=?", (batch_id,)).fetchone()

    @staticmethod
    def save_batch_session(db: sqlite3.Connection, batch_id: str, session_id: str, turn_id: str | None) -> None:
        db.execute("UPDATE permission_batches SET native_session=?,native_turn=COALESCE(?,native_turn) WHERE id=?",
                   (session_id, turn_id, batch_id))

    @staticmethod
    def record_batch_error(db: sqlite3.Connection, batch_id: str, state: str, error: str) -> None:
        db.execute("UPDATE permission_batches SET state=?,error=? WHERE id=?", (state, error, batch_id))
