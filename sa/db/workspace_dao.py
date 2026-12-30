"""任务关联的 Git 仓库申请与工作区操作记录。"""

import json
import sqlite3
from typing import TypedDict


class RepositoryView(TypedDict):
    """工作台上的仓库申请与实际授予的访问范围。"""

    repoId: str
    reason: str
    status: str
    questionId: str | None
    branch: str | None
    baseSha: str | None
    worktreePath: str | None
    error: str | None
    baseBranch: str | None
    access: str
    grantedAccess: str | None
    workspaceKind: str


class OperationView(TypedDict):
    id: str
    tool: str
    state: str
    result: dict[str, object] | None
    startedAt: str
    finishedAt: str | None


class WorkspaceDAO:
    @staticmethod
    def list_repository_requests(db: sqlite3.Connection, task_id: str) -> list[RepositoryView]:
        return [
            RepositoryView(**dict(entry))
            for entry in db.execute(
                """SELECT repo_id AS repoId, reason, status, question_id AS questionId, branch,
                      base_sha AS baseSha, worktree_path AS worktreePath, error,
                      CASE WHEN json_valid(config) THEN json_extract(config,'$[2]') END AS baseBranch,
                      access, granted_access AS grantedAccess, workspace_kind AS workspaceKind
               FROM repository_requests WHERE task_id=? ORDER BY rowid""",
                (task_id,),
            )
        ]

    @staticmethod
    def list_recent_operations(db: sqlite3.Connection, task_id: str, limit: int) -> list[OperationView]:
        rows = db.execute(
            """SELECT id,tool,state,result,started_at AS startedAt,finished_at AS finishedAt
                           FROM workspace_operations WHERE task_id=? ORDER BY rowid DESC LIMIT ?""",
            (task_id, limit),
        )
        return [dict(row) | {"result": json.loads(row["result"]) if row["result"] else None} for row in rows]

    @staticmethod
    def get_request_decision(db: sqlite3.Connection, task_id: str, question_id: str) -> str | None:
        """按任务和问题读取历史审批决定。

        Args:
            db: 当前事务的连接。
            task_id: 任务 ID。
            question_id: 问题消息 ID。

        Returns:
            审批结果，无申请或未答复时为 None。
        """
        row = WorkspaceDAO.get_question_request(db, task_id, question_id)
        return row["decision"] if row else None

    @staticmethod
    def has_pending_request(db: sqlite3.Connection, task_id: str, question_id: str) -> bool:
        row = db.execute(
            "SELECT 1 FROM repository_requests WHERE task_id=? AND question_id=? AND status='pending'",
            (task_id, question_id),
        ).fetchone()
        return row is not None

    @staticmethod
    def get_pending_question(db: sqlite3.Connection, task_id: str) -> sqlite3.Row | None:
        return db.execute(
            "SELECT question_id FROM repository_requests WHERE task_id=? AND status='pending'", (task_id,)
        ).fetchone()

    @staticmethod
    def has_run_operations(db: sqlite3.Connection, task_id: str, run_id: str) -> bool:
        row = db.execute(
            "SELECT 1 FROM workspace_operations WHERE task_id=? AND run_id=? LIMIT 1", (task_id, run_id)
        ).fetchone()
        return row is not None

    @staticmethod
    def has_active_requests(db: sqlite3.Connection, task_id: str) -> bool:
        row = db.execute(
            """SELECT 1 FROM repository_requests WHERE task_id=?
                          AND status IN ('pending','preparing','waiting_workspace') LIMIT 1""",
            (task_id,),
        ).fetchone()
        return row is not None

    @staticmethod
    def get_retry_snapshot(db: sqlite3.Connection, task_id: str) -> list[dict[str, object]]:
        """按稳定顺序保留全部申请字段供重试时比较。

        Args:
            db: 当前事务的连接。
            task_id: 任务 ID。

        Returns:
            仓库申请快照。
        """
        return [dict(row) for row in WorkspaceDAO.list_requests(db, task_id)]

    @staticmethod
    def list_requests(db: sqlite3.Connection, task_id: str) -> list[sqlite3.Row]:
        """按创建顺序读取仓库申请的全部字段。

        Args:
            db: 当前事务的连接。
            task_id: 任务 ID。

        Returns:
            含配置和授权记录的申请列表。
        """
        return db.execute("SELECT * FROM repository_requests WHERE task_id=? ORDER BY rowid", (task_id,)).fetchall()

    @staticmethod
    def complete_request_operations(db: sqlite3.Connection, task_id: str, finished_at: str) -> None:
        db.execute(
            """UPDATE workspace_operations SET state='completed',finished_at=?
                   WHERE task_id=? AND tool='workspace_request' AND state='pending'""",
            (finished_at, task_id),
        )

    @staticmethod
    def get_request(db: sqlite3.Connection, task_id: str, repo_id: str) -> sqlite3.Row | None:
        """按任务和仓库查询申请。

        Args:
            db: 当前事务的连接。
            task_id: 任务 ID。
            repo_id: 仓库 ID。

        Returns:
            含已授权范围的申请记录，无申请时为 None。
        """
        return db.execute(
            "SELECT * FROM repository_requests WHERE task_id=? AND repo_id=?", (task_id, repo_id)
        ).fetchone()

    @staticmethod
    def get_question_request(db: sqlite3.Connection, task_id: str, question_id: str) -> sqlite3.Row | None:
        """查找授权问题对应的申请。

        Args:
            db: 当前事务的连接。
            task_id: 任务 ID。
            question_id: 问题消息 ID。

        Returns:
            申请记录，问题不存在或属于其他任务时为 None。
        """
        return db.execute(
            "SELECT * FROM repository_requests WHERE task_id=? AND question_id=?", (task_id, question_id)
        ).fetchone()

    @staticmethod
    def create_request(
        db: sqlite3.Connection,
        task_id: str,
        repo_id: str,
        *,
        reason: str,
        config: str,
        access: str,
        workspace_kind: str,
        cursor: int,
    ) -> None:
        """记录首次申请时的仓库配置和指令位置。

        Args:
            db: 当前事务的连接。
            task_id: 任务 ID。
            repo_id: 仓库 ID。
            reason: 申请原因。
            config: 仓库配置标识。
            access: 申请的访问权限。
            workspace_kind: 任务使用的工作区类型。
            cursor: 申请时的指令游标。
        """
        db.execute(
            """INSERT INTO repository_requests
                   (task_id,repo_id,reason,status,config,access,workspace_kind,request_cursor)
                   VALUES (?,?,?,'preparing',?,?,?,?)""",
            (task_id, repo_id, reason, config, access, workspace_kind, cursor),
        )

    @staticmethod
    def renew_request(
        db: sqlite3.Connection, task_id: str, repo_id: str, access: str, reason: str, cursor: int
    ) -> None:
        """更新申请并清除上次答复，保留已授予的范围。

        Args:
            db: 当前事务的连接。
            task_id: 任务 ID。
            repo_id: 仓库 ID。
            access: 申请的访问权限。
            reason: 申请原因。
            cursor: 重新申请时的指令游标。
        """
        db.execute(
            """UPDATE repository_requests SET access=?,reason=?,decision=NULL,decision_cursor=NULL,
                   question_id=NULL,status='preparing',request_cursor=? WHERE task_id=? AND repo_id=?""",
            (access, reason, cursor, task_id, repo_id),
        )

    @staticmethod
    def ask_permission(db: sqlite3.Connection, task_id: str, repo_id: str, question_id: str) -> None:
        """将申请关联到新的授权问题并清除旧答复。

        Args:
            db: 当前事务的连接。
            task_id: 任务 ID。
            repo_id: 仓库 ID。
            question_id: 问题消息 ID。
        """
        db.execute(
            """UPDATE repository_requests SET status='pending',question_id=?,decision=NULL,
                   decision_cursor=NULL,error=NULL WHERE task_id=? AND repo_id=?""",
            (question_id, task_id, repo_id),
        )

    @staticmethod
    def record_decision(
        db: sqlite3.Connection, task_id: str, repo_id: str, decision: str, cursor: int, status: str
    ) -> None:
        """记录审批结果和答复时的事件位置。

        Args:
            db: 当前事务的连接。
            task_id: 任务 ID。
            repo_id: 仓库 ID。
            decision: 用户的审批决定。
            cursor: 审批时的任务事件游标。
            status: 目标状态。
        """
        db.execute(
            """UPDATE repository_requests SET decision=?,decision_cursor=?,status=?
                   WHERE task_id=? AND repo_id=?""",
            (decision, cursor, status, task_id, repo_id),
        )

    @staticmethod
    def set_preparation_status(
        db: sqlite3.Connection, task_id: str, repo_id: str, status: str, error: str | None = None
    ) -> None:
        """更新准备状态，重新准备时清除旧错误。

        Args:
            db: 当前事务的连接。
            task_id: 任务 ID。
            repo_id: 仓库 ID。
            status: 目标状态。
            error: 失败原因。
        """
        db.execute(
            "UPDATE repository_requests SET status=?,error=? WHERE task_id=? AND repo_id=?",
            (status, error, task_id, repo_id),
        )

    @staticmethod
    def finish_preparation(
        db: sqlite3.Connection, task_id: str, repo_id: str, branch: str, base_sha: str, path: str
    ) -> None:
        """工作区准备完成后保存路径、基线和生效的授权。

        Args:
            db: 当前事务的连接。
            task_id: 任务 ID。
            repo_id: 仓库 ID。
            branch: 工作分支。
            base_sha: 基线提交 SHA。
            path: 工作区路径。
        """
        db.execute(
            """UPDATE repository_requests SET status='ready',branch=?,base_sha=?,worktree_path=?,error=NULL,
                   granted_access=access,granted_decision=decision,granted_cursor=decision_cursor
                   WHERE task_id=? AND repo_id=?""",
            (branch, base_sha, path, task_id, repo_id),
        )

    @staticmethod
    def get_task_operation(db: sqlite3.Connection, task_id: str, op_id: str) -> sqlite3.Row | None:
        """按任务范围查询工具调用结果。

        Args:
            db: 当前事务的连接。
            task_id: 任务 ID。
            op_id: 工具调用 ID。

        Returns:
            操作记录，找不到或属于其他任务时为 None。
        """
        return db.execute("SELECT * FROM workspace_operations WHERE task_id=? AND id=?", (task_id, op_id)).fetchone()

    @staticmethod
    def get_operation(db: sqlite3.Connection, op_id: str) -> sqlite3.Row | None:
        """按全局调用 ID 检查操作是否已登记。

        Args:
            db: 当前事务的连接。
            op_id: 工具调用 ID。

        Returns:
            已有操作记录，首次调用时为 None。
        """
        return db.execute("SELECT * FROM workspace_operations WHERE id=?", (op_id,)).fetchone()

    @staticmethod
    def defer_request(
        db: sqlite3.Connection,
        op_id: str,
        task_id: str,
        run_id: str,
        tool: str,
        arguments: str,
        result: dict[str, object],
        started_at: str,
    ) -> None:
        """保存等待审批的工具结果，重复调用保留原记录。

        Args:
            db: 当前事务的连接。
            op_id: 工具调用 ID。
            task_id: 任务 ID。
            run_id: 本次运行 ID。
            tool: 工具名称。
            arguments: 序列化的工具参数。
            result: 工具返回结果。
            started_at: 开始时间。
        """
        db.execute(
            """INSERT OR IGNORE INTO workspace_operations
                   (id,task_id,run_id,tool,arguments,state,result,started_at) VALUES (?,?,?,?,?,'pending',?,?)""",
            (op_id, task_id, run_id, tool, arguments, json.dumps(result, ensure_ascii=False), started_at),
        )

    @staticmethod
    def start_operation(
        db: sqlite3.Connection, op_id: str, task_id: str, run_id: str, tool: str, arguments: str, started_at: str
    ) -> None:
        """执行工具前登记运行中的操作。

        Args:
            db: 当前事务的连接。
            op_id: 工具调用 ID。
            task_id: 任务 ID。
            run_id: 本次运行 ID。
            tool: 工具名称。
            arguments: 序列化的工具参数。
            started_at: 开始时间。
        """
        db.execute(
            """INSERT INTO workspace_operations(id,task_id,run_id,tool,arguments,state,started_at)
                   VALUES (?,?,?,?,?,'running',?)""",
            (op_id, task_id, run_id, tool, arguments, started_at),
        )

    @staticmethod
    def mark_operation_uncertain(db: sqlite3.Connection, op_id: str, finished_at: str) -> None:
        """标记异常中断且结果未知的操作。

        Args:
            db: 当前事务的连接。
            op_id: 工具调用 ID。
            finished_at: 结束时间。
        """
        db.execute("UPDATE workspace_operations SET state='uncertain',finished_at=? WHERE id=?", (finished_at, op_id))

    @staticmethod
    def finish_operation(
        db: sqlite3.Connection, op_id: str, state: str, result: dict[str, object], finished_at: str
    ) -> None:
        """保存工具的最终状态和结果。

        Args:
            db: 当前事务的连接。
            op_id: 工具调用 ID。
            state: 操作状态。
            result: 工具返回结果。
            finished_at: 结束时间。
        """
        db.execute(
            "UPDATE workspace_operations SET state=?,result=?,finished_at=? WHERE id=?",
            (state, json.dumps(result, ensure_ascii=False), finished_at, op_id),
        )

    @staticmethod
    def list_deferred_results(db: sqlite3.Connection, task_id: str, session_id: str, turn_id: str) -> list[sqlite3.Row]:
        """仅查询指定原生回合中待处理的仓库申请。

        Args:
            db: 当前事务的连接。
            task_id: 任务 ID。
            session_id: 原生会话 ID。
            turn_id: 原生回合 ID。

        Returns:
            匹配回合的申请结果，供调用方核对是否唯一。
        """
        return db.execute(
            """SELECT o.result FROM workspace_operations o JOIN events e
                          ON o.task_id=e.task_id AND o.run_id=e.run_id
                          WHERE o.task_id=? AND o.tool='workspace_request' AND o.state='pending'
                          AND e.native_session=? AND e.native_turn=?""",
            (task_id, session_id, turn_id),
        ).fetchall()
