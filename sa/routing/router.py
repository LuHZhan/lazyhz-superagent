"""Decide which Task should receive an input."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal, Protocol, TypedDict

from ..sources.trigger import Trigger


class RoutingCandidate(TypedDict):
    """同一信源线程内可供 Router 选择的任务摘要。"""

    id: str
    title: str
    status: str
    instruction: str


@dataclass(frozen=True)
class RoutingDecision:
    action: Literal["new", "existing", "clarify"]
    task_id: str | None
    summary: str


class Router(Protocol):
    def route(self, trigger: Trigger, candidates: Sequence[RoutingCandidate]) -> RoutingDecision:
        """根据输入和候选摘要决定任务归属。

        Args:
            trigger: 待分派的事件。
            candidates: 已按来源和工作区筛选的任务。

        Returns:
            新建、归入已有任务或请求澄清的决定。
        """
        ...
