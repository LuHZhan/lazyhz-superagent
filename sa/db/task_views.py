"""组装任务的持久化视图，供工作台和执行流程共用。"""

import json
import sqlite3
from collections.abc import Iterator
from typing import NotRequired, TypedDict

from ..sources.trigger import IssueLabel
from ..tasks.materials import AttachmentView, TaskMaterials
from ..tasks.rules import can_follow_up, check_block_reason
from ..workers.runtime import RepositoryEntry, RepositoryRequest
from .conversation_dao import ConversationDAO, MessageView
from .event_dao import EventDAO
from .issue_dao import IssueDAO
from .permission_dao import PermissionDAO, PermissionView
from .task_dao import TaskDAO
from .verification_schema import is_verification_locked
from .workspace_dao import OperationView, RepositoryView, WorkspaceDAO


class _StepProgress(TypedDict):
    name: str
    repository: str | None
    status: str
    attemptId: NotRequired[str]


class _VerificationProgress(TypedDict):
    """尚未启动的方案只有状态和节点，没有本次运行的编号与提交。"""

    status: str
    steps: list[_StepProgress]
    id: NotRequired[str]
    commits: NotRequired[dict[str, str]]
    updatedAt: NotRequired[str]


class TaskView(TypedDict):
    """工作台任务及其关联数据。尚未分派时，执行身份可以为空。"""

    id: str
    source: str
    issue: str
    title: str
    instruction: str
    description: str
    status: str
    error: str | None
    workspaceKind: str | None
    mergeMode: str
    verificationActive: bool
    verification: _VerificationProgress | None
    attachments: list[AttachmentView]
    labels: list[IssueLabel]
    canFollowUp: bool
    retryable: bool
    reconcilable: bool
    workerId: str | None
    assignmentId: str | None
    workerTypeId: str
    workerTypeName: str | None
    workerConfigId: NotRequired[str | None]
    runId: str | None
    threadId: str | None
    questionId: str | None
    questionKind: str | None
    repositories: list[RepositoryView]
    permissions: list[PermissionView]
    workspaceOperations: list[OperationView]
    mergedTaskIds: list[str]
    pendingInputs: int
    messages: list[MessageView]
    projectId: NotRequired[str | None]
    repositoryCatalog: NotRequired[list[RepositoryEntry]]
    repositoryRequests: NotRequired[list[RepositoryRequest]]
    permissionsPending: NotRequired[bool]
    continuation: NotRequired[bool]


def _verification_progress(db: sqlite3.Connection, task_id: str) -> _VerificationProgress | None:
    """读取当前任务的计划和最近一轮验证摘要，不传输提示词、日志或证据。

    Args:
        db: 当前事务。
        task_id: 当前任务 ID。

    Returns:
        仅包含已保存计划或验证记录的摘要。没有配置时返回 None。
    """
    plan = db.execute("SELECT revision,steps_json FROM verification_plans WHERE task_id=?", (task_id,)).fetchone()
    run = db.execute(
        """SELECT v.*, a.revision AS current_revision, t.status AS task_status, t.instruction
           FROM verification_runs v JOIN tasks t ON t.id=v.task_id
           JOIN task_acceptance_sets a ON a.task_id=v.task_id
           WHERE v.task_id=? ORDER BY v.rowid DESC LIMIT 1""",
        (task_id,),
    ).fetchone()
    if not plan and not run:
        return None
    if run and run["status"] not in ("running", "inconclusive"):
        supplements = ConversationDAO.list_supplements(db, task_id, run["instruction"])
        if (
            run["plan_revision"] != (plan["revision"] if plan else 0)
            or run["criteria_revision"] != run["current_revision"]
            or run["task_status"] != "completed"
            or json.loads(run["context_json"])["supplements"] != supplements
        ):
            run = None

    if run:
        config = json.loads(run["plan_snapshot_json"])
        attempts = {
            index: {"attemptId": attempt, "status": status}
            for index, attempt, status in db.execute(
                """SELECT step_index,id,coalesce(result,status) FROM verification_steps
               WHERE run_id=? ORDER BY attempt_no""",
                (run["id"],),
            )
        }
        progress = {
            "id": run["id"],
            "status": run["status"],
            "commits": json.loads(run["repo_commits_json"]),
            "updatedAt": run["finished_at"] or run["started_at"],
        }
    elif plan:
        config = json.loads(plan["steps_json"])
        attempts = {}
        progress = {"status": "planned" if config else "skipped"}
    else:
        return None
    progress["steps"] = [
        {
            "name": step.get("name") or step["id"],
            "repository": step.get("repository_id"),
            **attempts.get(index, {"status": "idle"}),
        }
        for index, step in enumerate(config)
    ]
    return progress


def build_task_view(db: sqlite3.Connection, row: sqlite3.Row) -> TaskView:
    """组装工作台任务，将每条交接回复关联到使用它的最近一次验证。

    Args:
        db: 当前事务。
        row: 任务记录。

    Returns:
        包含消息、仓库和验证摘要的任务视图。旧记录缺少消息 ID 时不推断关联。
    """
    task_id = row["id"]
    reconcilable = row["status"] == "uncertain" and (
        EventDAO.get_uncertain_delivery(db, task_id, row["session_id"]) is not None
        or PermissionDAO.has_recoverable_batch(db, task_id)
    )
    repositories = WorkspaceDAO.list_repository_requests(db, task_id)
    repository_question = any(
        item["status"] == "pending" and item["questionId"] == row["question_id"] for item in repositories
    )
    verifying = is_verification_locked(db, task_id)
    messages = ConversationDAO.messages_with_attachments(db, task_id)
    replies = {m["id"]: m for m in messages if m["role"] == "assistant"}
    for run_id, link in db.execute(
        """SELECT id,json_extract(context_json,'$.chat_handoff') FROM verification_runs
           WHERE task_id=? ORDER BY rowid""",
        (task_id,),
    ):
        if link:
            handoff = json.loads(link)
            if message := replies.get(handoff["message_id"]):
                message["handoff"] = {"runId": run_id, "commits": handoff["commits"]}
    can_continue = can_follow_up(row) and not verifying
    if can_continue:
        status = IssueDAO.get_status(db, row["source_instance"], row["issue"])
        can_continue = status is None or check_block_reason(status.in_scope, status.closed) is None
    return {
        "workerTypeId": row["worker_type_id"],
        "workerTypeName": row["worker_type_name"],
        "workerConfigId": row["worker_config_id"],
        "workspaceKind": row["workspace_kind"],
        "verificationActive": verifying,
        "verification": _verification_progress(db, task_id),
        "mergeMode": row["merge_mode"],
        "id": row["id"],
        "source": row["source"],
        "issue": row["issue"],
        "attachments": TaskMaterials.view(db, row["id"]),
        "labels": EventDAO.list_task_labels(db, row["id"]),
        "title": row["title"],
        "instruction": row["instruction"],
        "description": row["description"],
        "status": row["status"],
        "error": row["error"],
        "canFollowUp": can_continue,
        "retryable": row["status"] == "failed",
        "reconcilable": reconcilable,
        "workerId": row["worker_id"],
        "assignmentId": row["assignment_id"],
        "runId": row["run_id"],
        "threadId": row["session_id"],
        "questionId": row["question_id"],
        "repositories": repositories,
        "questionKind": "repository" if repository_question else None,
        "permissions": PermissionDAO.list_by_task(db, task_id),
        "workspaceOperations": WorkspaceDAO.list_recent_operations(db, task_id, limit=30),
        "mergedTaskIds": TaskDAO.list_aliases(db, task_id),
        "pendingInputs": EventDAO.count_ready(db, task_id),
        "messages": messages,
    }


def iter_task_views(db: sqlite3.Connection) -> Iterator[tuple[sqlite3.Row, TaskView]]:
    """按创建顺序提供任务，在同一事务内补充工作区信息。

    Args:
        db: 迭代期间保持打开的只读查询连接。

    Yields:
        任务原始记录及其组装后的工作台视图。
    """
    for row in TaskDAO.list_all(db):
        yield row, build_task_view(db, row)
