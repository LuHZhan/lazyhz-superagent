"""独立保存用户授权意图，区分权限决定与 Worker 的工作区申请。"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from typing import Literal

from ..db.event_dao import EventDAO
from ..db.permission_dao import PermissionBatch, PermissionDAO
from ..db.store import Store, identifier
from ..db.workspace_dao import WorkspaceDAO
from ..repositories.catalog import Repository
from ..workers.permissions import (
    Clarification,
    PermissionChange,
    PermissionContext,
    PermissionEffects,
    PermissionMessage,
    permission_context,
    validate_interpretation,
)


def config_identity(repo: Repository) -> str:
    """确定既有权限能否沿用的仓库配置。

    Args:
        repo: 已登记的目标仓库。

    Returns:
        本地路径、远端地址和基线分支组成的持久化配置标识。
    """
    return json.dumps([str(repo.clone_path), repo.remote_url, repo.base_branch], ensure_ascii=False)


class TaskPermissions:
    def __init__(self, store: Store, repositories: Callable[[sqlite3.Row], dict[str, Repository]]) -> None:
        self.store = store
        self.repositories = repositories

    def head(self, db: sqlite3.Connection, task: sqlite3.Row) -> int:
        """查询最近一条用户指令的位置，忽略内部事件。

        Args:
            db: 当前事务的连接。
            task: 当前任务。

        Returns:
            最新指令游标，尚无指令时为 0。
        """
        rows = EventDAO.list_owner_messages(db, task)
        return rows[-1]["cursor"] if rows else 0

    def pending(self, db: sqlite3.Connection, task: sqlite3.Row) -> bool:
        """检查已配置仓库的任务是否还有待解析指令。

        Args:
            db: 当前事务的连接。
            task: 当前任务。

        Returns:
            仍有未处理的用户指令时为 True。
        """
        if not self.repositories(task):
            return False
        return self.head(db, task) > PermissionDAO.get_progress(db, task["id"])

    def effects(self, db: sqlite3.Connection, task: sqlite3.Row, repo: Repository) -> PermissionEffects:
        """计算读写权限，旧授权仅对相同仓库配置有效。

        Args:
            db: 当前事务的连接。
            task: 当前任务。
            repo: 已登记的仓库配置。

        Returns:
            读和写各自的权限决定。
        """
        item = PermissionDAO.get_by_repository(db, task["id"], repo.id)
        if item:
            if item["config"] != config_identity(repo):
                return {"read": "ask", "write": "ask"}
            return {"read": item["read_effect"], "write": item["write_effect"]}
        # An explicit old approval survives migration; automatic write decisions
        # require interpretation of the original owner instruction first.
        old = WorkspaceDAO.get_request(db, task["id"], repo.id)
        approved = old and old["config"] == config_identity(repo) and old["granted_decision"] == "approve"
        return {
            "read": "allow" if repo.auto_read or repo.auto_repair or approved else "ask",
            "write": "allow" if approved and old["granted_access"] == "write" else "ask",
        }

    def begin(self, db: sqlite3.Connection, task: sqlite3.Row, run_id: str) -> PermissionBatch | None:
        """按完整消息划分权限批次，保存解析所需的上下文。

        Args:
            db: 当前事务的连接。
            task: 当前任务。
            run_id: 本次运行 ID。

        Returns:
            新批次，没有待处理指令或可用仓库时为 None。

        Raises:
            ValueError: 原批次未核对或首条指令无法完整纳入上下文。
        """
        cursor = PermissionDAO.get_progress(db, task["id"])
        rows = EventDAO.list_owner_messages(db, task, cursor)[:64]
        repos = self.repositories(task)
        if not rows or not repos:
            return None
        if PermissionDAO.has_unresolved_batches(db, task["id"]):
            raise ValueError("原权限解析尚未核对，不能重新发送")
        context: PermissionContext = {
            "messages": [],
            "repositories": [
                {"id": repo.id, "role": repo.role, "description": repo.description} for repo in repos.values()
            ],
            "current": [{"repository_id": repo.id, **self.effects(db, task, repo)} for repo in repos.values()],
            "clarifications": [],
        }
        for row in rows:
            value = json.loads(row["data"])
            key = f"event:{row['cursor']}"
            message: PermissionMessage = {"id": key, "text": value["content"]}
            clarification: list[Clarification] = []
            if value.get("reply_to"):
                question = PermissionDAO.get_question(db, task["id"], value["reply_to"])
                if question:
                    clarification = [{"message_id": key, "question": question["text"]}]
            candidate: PermissionContext = {
                **context,
                "messages": [*context["messages"], message],
                "clarifications": [*context.get("clarifications", []), *clarification],
            }
            # Never shorten an instruction: truncation can remove a negation or
            # change its repository scope. Advance only past complete messages.
            if len(json.dumps(candidate, ensure_ascii=False).encode("utf-8")) > 262144:
                if not context["messages"]:
                    raise ValueError("单条权限指令与仓库上下文超过 256 KiB，不能截断授权文字，请拆分指令")
                break
            if not isinstance(message["text"], str) or not 0 < len(message["text"]) <= 40000:
                if not context["messages"]:
                    raise ValueError("单条权限指令须为 1–40000 字，不能截断授权文字，请拆分指令")
                break
            context, cursor = candidate, row["cursor"]
        context = permission_context(context)
        configs = {key: config_identity(repo) for key, repo in repos.items()}
        return PermissionDAO.create_batch(db, identifier(), task["id"], run_id, cursor, context, configs)

    def apply(
        self, db: sqlite3.Connection, task: sqlite3.Row, batch: PermissionBatch | sqlite3.Row, value: object
    ) -> str | None:
        """核对批次归属与仓库配置，按指令先后更新权限。

        Args:
            db: 当前事务的连接。
            task: 当前任务。
            batch: 待核对的解析批次。
            value: 权限解析器返回的决定。

        Returns:
            需要用户澄清的问题 ID，无须提问时为 None。

        Raises:
            ValueError: 批次已失效、仓库配置已变化或解析结果无效。
        """
        current = PermissionDAO.get_batch(db, batch["id"])
        if not current or current["task_id"] != task["id"] or current["state"] not in ("running", "uncertain"):
            raise ValueError("权限解析批次已处理或不属于本任务")
        context = json.loads(current["context"])
        validated = validate_interpretation(context, value)
        repos = self.repositories(task)
        if {key: config_identity(repo) for key, repo in repos.items()} != json.loads(current["configs"]):
            raise ValueError("权限解析期间仓库配置已改变，请核对后重试")
        question_parts = []
        for decision in validated["decisions"]:
            revision = int(decision["message_id"].removeprefix("event:"))
            if decision["question"]:
                question_parts.append(decision["question"])
            for change in decision["changes"]:
                self._apply_change(db, task, repos[change["repository_id"]], revision, change)
        PermissionDAO.apply_batch(db, current, validated)
        # A newer accepted instruction takes precedence over asking an older question.
        if question_parts and not self.pending(db, task):
            question_id = self.store.add_message(db, task["id"], "assistant", "\n".join(dict.fromkeys(question_parts)))
            PermissionDAO.link_question(db, current["id"], question_id)
            return question_id
        return None

    def _apply_change(
        self,
        db: sqlite3.Connection,
        task: sqlite3.Row,
        repo: Repository,
        revision: int,
        change: PermissionChange,
    ) -> None:
        """合并单条指令，仅更新未被后续审批或更新指令覆盖的权限。

        Args:
            db: 当前批次事务。
            task: 授权所属任务。
            repo: 配置已经核对的仓库。
            revision: 指令对应的事件游标。
            change: 带有原文依据的读写意图。
        """
        effects = self.effects(db, task, repo)
        revisions = self._revisions(db, task["id"], repo)
        grant = WorkspaceDAO.get_request(db, task["id"], repo.id)
        for access in ("read", "write"):
            approved_later = (
                grant
                and grant["granted_decision"] == "approve"
                and grant["config"] == config_identity(repo)
                and (grant["granted_cursor"] or 0) >= revision
                and (access == "read" or grant["granted_access"] == "write")
            )
            action = change[access]
            if action != "keep" and not approved_later and revisions[access] < revision:
                effects[access] = action
                revisions[access] = revision
        if effects["read"] == "deny":
            effects["write"] = "deny"
            revisions["write"] = max(revisions.values())
        elif effects["read"] == "ask" and effects["write"] == "allow":
            # Unknown read access cannot leave write enabled, but must
            # never weaken an explicit write denial to a question.
            effects["write"] = "ask"
            revisions["write"] = max(revisions.values())
        PermissionDAO.save_effects(db, task["id"], repo.id, config_identity(repo), effects, revisions)

    @staticmethod
    def _revisions(db: sqlite3.Connection, task_id: str, repo: Repository) -> dict[str, int]:
        """按当前仓库配置核对读写权限的独立版本。

        Args:
            db: 当前权限事务。
            task_id: 任务编号。
            repo: 当前登记的仓库配置。

        Returns:
            按访问方式索引的版本，未授权或配置已变化时从零开始。
        """
        old = PermissionDAO.get_by_repository(db, task_id, repo.id)
        if old and old["config"] == config_identity(repo):
            return {access: old[access + "_revision"] for access in ("read", "write")}
        return {"read": 0, "write": 0}

    def decide(
        self,
        db: sqlite3.Connection,
        task: sqlite3.Row,
        repo: Repository,
        access: Literal["read", "write"],
        approved: bool,
    ) -> None:
        """按当前指令游标记录用户对仓库申请的决定。

        Args:
            db: 当前事务的连接。
            task: 当前任务。
            repo: 已登记的仓库配置。
            access: 申请的访问权限。
            approved: 允许本次申请时为 True，拒绝时为 False。
        """
        effects = self.effects(db, task, repo)
        revisions = self._revisions(db, task["id"], repo)
        cursor = self.head(db, task)
        if approved:
            effects["read"] = "allow"
            revisions["read"] = cursor
            if access == "write":
                effects["write"] = "allow"
                revisions["write"] = cursor
        else:
            effects[access] = "deny"
            revisions[access] = cursor
            if access == "read":
                effects["write"] = "deny"
                revisions["write"] = cursor
        PermissionDAO.save_effects(db, task["id"], repo.id, config_identity(repo), effects, revisions)
