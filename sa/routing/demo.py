"""Deterministic Router used by the demo workbench."""

from collections.abc import Sequence

from ..sources.trigger import Trigger
from .router import RoutingCandidate, RoutingDecision


class DemoRouter:
    def route(self, trigger: Trigger, candidates: Sequence[RoutingCandidate]) -> RoutingDecision:
        """优先使用显式新建指令，多个候选时让用户选择任务。

        Args:
            trigger: 演示指令或澄清答复。
            candidates: 同一线程的可选任务。

        Returns:
            根据指令和候选数量确定的分派决定。
        """
        instruction = trigger.content.rsplit("\nuser：", 1)[-1].strip()
        for prefix in ("另建任务：", "另建任务:"):
            if instruction.startswith(prefix) and instruction[len(prefix) :].strip():
                return RoutingDecision("new", None, "为独立目标建立演示任务")
        if len(candidates) == 1:
            return RoutingDecision("existing", candidates[0]["id"], "演示模式沿用当前任务")
        if candidates:
            for task in candidates:
                if instruction == task["id"]:
                    return RoutingDecision("existing", task["id"], "按所选 Task ID 归入原任务")
            options = [f"{task['id']} · {task['instruction'][:40]}" for task in candidates]
            return RoutingDecision("clarify", None, "请回复本次要补充的 Task ID。\n" + "\n".join(options))
        return RoutingDecision("new", None, "为演示指令建立任务")
