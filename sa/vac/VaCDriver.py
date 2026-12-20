"""VaC 驱动接口、场景前提与跨环境通用的统一采集逻辑。"""

from collections.abc import Callable
from typing import Protocol

from .VaCContext import VaCContext


class PreconditionNotMet(Exception):
    """当前场景无法可靠执行计划，保留已有记录并报告待定。"""


class VaCDriver(Protocol):
    """受测环境提供已授权的行为与读取函数，读取时只接收属性和目标。"""

    actions: dict[str, Callable]
    readers: dict[str, Callable]
    check_active: Callable[[], None]

    def require_step(self, step: dict) -> None: ...
    def require_rule(self, rule: dict, steps: list[dict]) -> None: ...
    def capture(self) -> object: ...


def collect_observations(driver: VaCDriver, ctx: VaCContext, rules: list[dict]) -> dict:
    """在同一份最终依据中按目标和属性去重采集，不向读取函数传预期。

    Args:
        driver: 负责采集并保存原始依据的驱动。
        ctx: 当前调用的可复用状态。
        rules: 已校验的断言列表。

    Returns:
        以目标和属性为键的实测值，未知值为 None。
    """
    fields = dict.fromkeys((rule["target"], rule["property"]) for rule in rules)
    source = driver.capture()
    return {(target, prop): driver.readers[prop](source, target, ctx.state) for target, prop in fields}
