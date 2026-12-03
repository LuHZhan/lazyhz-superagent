"""Route an explicitly created local task without a model decision."""

from .router import RoutingDecision


class LocalRouter:
    def route(self, trigger, candidates) -> RoutingDecision:
        # Each authenticated create request owns a new Thread. Subsequent answers
        # use the task/question IDs and bypass routing through the normal pipeline.
        if trigger.source != "local" or candidates:
            raise ValueError("本地任务入口需要独立的新任务；答复请关联原任务的问题")
        return RoutingDecision("new", None, "本人在工作台明确创建独立任务")
