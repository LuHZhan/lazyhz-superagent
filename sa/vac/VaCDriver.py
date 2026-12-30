"""驱动声明已授权的动作与属性读取方式。所有断言共用一次最终采集。"""

from collections.abc import Callable
from typing import Protocol, TypeVar

from .VaCContext import DriverState, VaCContext
from .VaCIR import ActionStep, ExpectedAssertion, Observations

Snapshot = TypeVar("Snapshot")
ActionHandler = Callable[[ActionStep, DriverState], dict | None]
PropertyReader = Callable[[Snapshot, str, DriverState], bool | None]


class PreconditionNotMet(Exception):
    """当前场景无法可靠执行计划，保留已有记录并报告待定。"""


class VaCDriver(Protocol[Snapshot]):
    """驱动按名称提供动作和属性读取函数，读取函数不接收预期值。"""

    actions: dict[str, ActionHandler]
    readers: dict[str, PropertyReader[Snapshot]]
    check_active: Callable[[], None]

    def require_step(self, step: ActionStep) -> None: ...
    def require_rule(self, rule: ExpectedAssertion, steps: list[ActionStep]) -> None: ...
    def capture(self) -> Snapshot: ...


def collect_observations(
    driver: VaCDriver[Snapshot], ctx: VaCContext, rules: list[ExpectedAssertion],
) -> Observations:
    """在同一份最终快照上按声明顺序读取属性，重复断言只采集一次。

    Args:
        driver: 负责采集并保存原始依据的驱动。
        ctx: 本次检查的中间状态。
        rules: 已校验的预期断言。

    Returns:
        以目标和属性名为键的实测值，无法确认时为 None。
    """
    requested_properties = dict.fromkeys((rule["target"], rule["property"]) for rule in rules)
    snapshot = driver.capture()
    observations: Observations = {}
    for target, property_name in requested_properties:
        read_property = driver.readers[property_name]
        try:
            observations[target, property_name] = read_property(snapshot, target, ctx.state)
        except PreconditionNotMet:
            # 局部定位缺口不能抹掉同一帧中已经实测的业务差异。
            observations[target, property_name] = None
    return observations
