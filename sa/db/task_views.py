"""组装任务的持久化视图，供工作台和执行流程共用。"""

import sqlite3
from collections.abc import Iterator

from ..tasks.materials import TaskMaterials
from ..tasks.rules import can_follow_up, check_block_reason
from .conversation_dao import ConversationDAO
from .event_dao import EventDAO
from .issue_dao import IssueDAO
from .permission_dao import PermissionDAO
from .task_dao import TaskDAO
from .verification_schema import locked
from .workspace_dao import WorkspaceDAO


def build_task_view(db: sqlite3.Connection, row: sqlite3.Row) -> dict:
    task_id = row["id"]
    reconcilable = row["status"] == "uncertain" and (
        EventDAO.get_uncertain_delivery(db, task_id, row["session_id"]) is not None
        or PermissionDAO.has_recoverable_batch(db, task_id)
    )
    repositories = WorkspaceDAO.list_repository_requests(db, task_id)
    repository_question = any(item["status"] == "pending" and item["questionId"] == row["question_id"]
                              for item in repositories)
    verifying = locked(db, task_id)
    can_continue = can_follow_up(row) and not verifying
    if can_continue:
        status = IssueDAO.get_status(db, row["source_instance"], row["issue"])
        can_continue = status is None or check_block_reason(status.in_scope, status.closed) is None
    return {
        "workspaceKind": row["workspace_kind"],
        "verificationActive": verifying,
        "mergeMode": row["merge_mode"],
        "id": row["id"], "source": row["source"], "issue": row["issue"],
        "attachments": TaskMaterials.view(db, row["id"]),
        "labels": EventDAO.list_task_labels(db, row["id"]),
        "title": row["title"], "instruction": row["instruction"], "description": row["description"],
        "status": row["status"], "error": row["error"],
        "canFollowUp": can_continue,
        "retryable": row["status"] == "failed",
        "reconcilable": reconcilable,
        "workerId": row["worker_id"], "assignmentId": row["assignment_id"],
        "runId": row["run_id"],
        "threadId": row["session_id"], "questionId": row["question_id"],
        "repositories": repositories, "questionKind": "repository" if repository_question else None,
        "permissions": PermissionDAO.list_by_task(db, task_id),
        "workspaceOperations": WorkspaceDAO.list_recent_operations(db, task_id, limit=30),
        "mergedTaskIds": TaskDAO.list_aliases(db, task_id),
        "pendingInputs": EventDAO.count_ready(db, task_id),
        "messages": [dict(message) for message in ConversationDAO.list_messages(db, task_id)],
    }


def iter_task_views(db: sqlite3.Connection) -> Iterator[tuple[sqlite3.Row, dict]]:
    """按创建顺序提供原始行和视图，供调用方在同一事务内补充工作区信息。"""
    for row in TaskDAO.list_all(db):
        yield row, build_task_view(db, row)
