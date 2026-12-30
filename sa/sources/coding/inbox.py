"""Reviewable CODING defects and optional instructions from owner comments."""

import json
from typing import TYPE_CHECKING, TypedDict
from urllib.parse import quote

from ...db.coding_inbox_dao import CodingInboxDAO
from ..trigger import IssueLabel, Trigger

if TYPE_CHECKING:
    from ...db.store import Store


class Defect(TypedDict):
    """信源同步至工作台的缺陷摘要。"""

    issue: str
    title: str
    description: str
    assigneeId: str
    labels: list[IssueLabel]
    url: str


class DefectView(Defect):
    closed: bool
    taskId: str | None
    draftId: str | None
    suggestedInstruction: str


def approval_event(issue: str) -> str:
    return f"workbench-approval:{issue}"


class DefectInbox:
    def __init__(self, store: "Store") -> None:
        self.store = store

    def sync(self, instance: str, defects: list[Defect]) -> None:
        """用本轮同步结果更新可见缺陷。

        Args:
            instance: 信源实例标识。
            defects: 信源当前返回的全部缺陷。
        """
        with self.store.transaction() as db:
            CodingInboxDAO.sync_defects(db, instance, defects)

    def suggest(self, trigger: Trigger, created: float) -> None:
        """将本人较新的评论保存为可选指令。

        Args:
            trigger: 本人评论对应的事件。
            created: 评论创建时间戳。
        """
        with self.store.transaction() as db:
            CodingInboxDAO.save_suggestion(db, trigger, created)

    def snapshot(self, instance: str, issue: str | None = None) -> list[DefectView]:
        """组合工作台所需的缺陷、受理状态和指令建议。

        Args:
            instance: 信源实例标识。
            issue: 仅查看该工单，传入 None 时列出全部可见缺陷。

        Returns:
            按工单编号倒序排列的可见缺陷。
        """
        with self.store.transaction() as db:
            rows = CodingInboxDAO.list_visible(db, instance, issue, approval_event(""))
            return [
                {
                    **json.loads(row["data"]),
                    "closed": bool(row["closed"]),
                    "taskId": row["task_id"],
                    "draftId": row["draft_id"],
                    "suggestedInstruction": json.loads(row["draft"])["content"] if row["draft"] else "",
                }
                for row in rows
            ]

    def draft(self, instance: str, issue: str, draft_id: str | None) -> Trigger | None:
        """核对工作台提交的草稿版本并还原原始事件。

        Args:
            instance: 信源实例标识。
            issue: 工单编号。
            draft_id: 工作台展示的评论 ID，无建议时为 None。

        Returns:
            建议指令的事件，没有草稿时为 None。

        Raises:
            ValueError: 缺陷已不可见或建议指令已更新。
        """
        with self.store.transaction() as db:
            row = CodingInboxDAO.get_draft(db, instance, issue)
        if row is None or row["draft_id"] != draft_id:
            raise ValueError("缺陷指令已更新，请刷新后重新核对")
        return Trigger(**json.loads(row["draft"])) if row["draft"] else None


def defect_url(instance: str, project: str, issue: str) -> str:
    host = instance.removeprefix("coding:").split("/", 1)[0]
    return f"https://{host}/p/{quote(project, safe='')}/bug-tracking/issues/{issue}"
