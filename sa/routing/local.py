"""Route an explicitly created local task without a model decision."""

from collections.abc import Sequence

from ..sources.trigger import Trigger
from .router import RoutingCandidate, RoutingDecision


class LocalRouter:
    def route(self, trigger: Trigger, candidates: Sequence[RoutingCandidate]) -> RoutingDecision:
        """为工作台主动创建的任务分配独立线程，已有任务的答复由受理入口处理。

        Args:
            trigger: 本地创建事件。
            candidates: 独立线程不应有候选任务。

        Returns:
            新建任务的分派决定。

        Raises:
            ValueError: 事件并非本地创建或已关联其他任务。
        """
        if trigger.source != "local" or candidates:
            raise ValueError("本地任务入口需要独立的新任务；答复请关联原任务的问题")
        return RoutingDecision("new", None, "本人在工作台明确创建独立任务")
