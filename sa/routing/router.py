"""Decide which Task should receive an input."""

from dataclasses import dataclass
from typing import Literal, Protocol

from ..sources.trigger import Trigger


@dataclass(frozen=True)
class RoutingDecision:
    action: Literal["new", "existing", "clarify"]
    task_id: str | None
    summary: str


class Router(Protocol):
    def route(self, trigger: Trigger, candidates: list[dict]) -> RoutingDecision: ...
