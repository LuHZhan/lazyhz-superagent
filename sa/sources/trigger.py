"""Normalized input from a source thread."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TypedDict


class IssueLabel(TypedDict):
    """来自信源的标签，仅用于描述问题。"""

    id: str
    name: str
    color: str


@dataclass(frozen=True)
class Trigger:
    source: str
    source_instance: str
    event_id: str
    thread_id: str
    issue: str
    title: str
    actor_id: str
    content: str
    task_id: str | None = None
    reply_to: str | None = None
    description: str = ""
    attachments: list[dict[str, object]] = field(default_factory=list)
    labels: list[IssueLabel] = field(default_factory=list)
    workspace_kind: str | None = None
    merge_mode: str = "review"
    criteria_draft: str = ""
    # 仅记录创建时的显式选择，缺省与回复都不指定类型。
    worker_type_id: str | None = None
