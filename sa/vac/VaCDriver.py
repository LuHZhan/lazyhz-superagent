"""驱动声明已授权的动作与属性读取方式。所有断言共用一次最终采集。"""

from collections.abc import Callable, Mapping
from typing import Protocol, TypeVar

from .VaCContext import DriverState, StateValue, VaCContext
from .VaCIR import ActionStep, ExpectedAssertion, Observations

Snapshot = TypeVar("Snapshot")
ActionHandler = Callable[[ActionStep, DriverState[StateValue]], Mapping[str, object] | None]
PropertyReader = Callable[[Snapshot, str, DriverState[StateValue]], bool | None]


class PreconditionNotMet(Exception):
    """当前场景无法可靠执行计划，保留已有记录并报告待定。"""


class VaCDriver(Protocol[Snapshot, StateValue]):
    """驱动按名称提供动作和属性读取函数，读取函数不接收预期值。"""

    actions: dict[str, ActionHandler[StateValue]]
    readers: dict[str, PropertyReader[Snapshot, StateValue]]
    check_active: Callable[[], None]

    def require_step(self, step: ActionStep) -> None:
        """在操作设备前校验动作及其目标。

        Args:
            step: 已匹配动作名称的待执行步骤。

        Raises:
            ValueError: 步骤参数无效或目标未授权。
        """
        ...

    def require_rule(self, rule: ExpectedAssertion, steps: list[ActionStep]) -> None:
        """检查断言授权以及对先前步骤的依赖。

        Args:
            rule: 已匹配属性名称的断言。
            steps: 本次请求的有序步骤，供核对采集前提。

        Raises:
            ValueError: 断言不受支持或缺少必要的准备步骤。
        """
        ...

    def capture(self) -> Snapshot:
        """在所有动作执行后采集一次设备状态。

        Returns:
            供本次全部断言共享的最终快照。

        Raises:
            PreconditionNotMet: 场景不满足可靠采集的前提。
        """
        ...


def collect_observations(
    driver: VaCDriver[Snapshot, StateValue],
    ctx: VaCContext[StateValue],
    rules: list[ExpectedAssertion],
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
