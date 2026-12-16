"""任务关联的 Git 仓库申请与工作区操作记录。"""

import json
import sqlite3


class WorkspaceDAO:
    @staticmethod
    def list_repository_requests(db: sqlite3.Connection, task_id: str) -> list[dict]:
        return [dict(entry) for entry in db.execute(
            """SELECT repo_id AS repoId, reason, status, question_id AS questionId, branch,
                      base_sha AS baseSha, worktree_path AS worktreePath, error,
                      CASE WHEN json_valid(config) THEN json_extract(config,'$[2]') END AS baseBranch,
                      access, granted_access AS grantedAccess, workspace_kind AS workspaceKind
               FROM repository_requests WHERE task_id=? ORDER BY rowid""", (task_id,))]

    @staticmethod
    def list_recent_operations(db: sqlite3.Connection, task_id: str, limit: int) -> list[dict]:
        rows = db.execute("""SELECT id,tool,state,result,started_at AS startedAt,finished_at AS finishedAt
                           FROM workspace_operations WHERE task_id=? ORDER BY rowid DESC LIMIT ?""", (task_id, limit))
        return [dict(row) | {"result": json.loads(row["result"]) if row["result"] else None} for row in rows]

    @staticmethod
    def get_request_decision(db: sqlite3.Connection, task_id: str, question_id: str) -> str | None:
        row = db.execute("SELECT decision FROM repository_requests WHERE task_id=? AND question_id=?",
                         (task_id, question_id)).fetchone()
        return row["decision"] if row else None

    @staticmethod
    def has_pending_request(db: sqlite3.Connection, task_id: str, question_id: str) -> bool:
        row = db.execute("SELECT 1 FROM repository_requests WHERE task_id=? AND question_id=? AND status='pending'",
                         (task_id, question_id)).fetchone()
        return row is not None

    @staticmethod
    def get_pending_question(db: sqlite3.Connection, task_id: str) -> sqlite3.Row | None:
        return db.execute("SELECT question_id FROM repository_requests WHERE task_id=? AND status='pending'",
                          (task_id,)).fetchone()

    @staticmethod
    def has_run_operations(db: sqlite3.Connection, task_id: str, run_id: str) -> bool:
        row = db.execute("SELECT 1 FROM workspace_operations WHERE task_id=? AND run_id=? LIMIT 1",
                         (task_id, run_id)).fetchone()
        return row is not None

    @staticmethod
    def has_active_requests(db: sqlite3.Connection, task_id: str) -> bool:
        row = db.execute("""SELECT 1 FROM repository_requests WHERE task_id=?
                          AND status IN ('pending','preparing','waiting_workspace') LIMIT 1""", (task_id,)).fetchone()
        return row is not None

    @staticmethod
    def get_retry_snapshot(db: sqlite3.Connection, task_id: str) -> list[dict]:
        rows = db.execute("SELECT * FROM repository_requests WHERE task_id=? ORDER BY rowid", (task_id,))
        return [dict(row) for row in rows]

    @staticmethod
    def complete_request_operations(db: sqlite3.Connection, task_id: str, finished_at: str) -> None:
        db.execute("""UPDATE workspace_operations SET state='completed',finished_at=?
                   WHERE task_id=? AND tool='workspace_request' AND state='pending'""", (finished_at, task_id))
