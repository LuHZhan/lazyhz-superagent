"""在全新沙箱运行探索或正式程序。此模块不创建模型会话。"""

from collections.abc import Callable
from dataclasses import asdict
from typing import TypedDict

from ...devices.gateway import OBSERVE, DeviceClient, DeviceGateway, Save
from ...execution.docker import DockerExecutor
from ...execution.sandbox import execute_python
from ..protocol import PlanStep, check, nonempty


class Observation(TypedDict):
    """断言只关联本轮、在它之前采集的原始观察。"""

    passed: bool | None
    observed: str
    through: int


class Receipt(TypedDict):
    """宿主记录的完整操作序列和断言。"""

    events: list[dict[str, object]]
    checks: dict[str, Observation]
    error: str
    log: str


def check_profile(executor: DockerExecutor, config: PlanStep) -> None:
    """复核当前容器执行账户、资源限制和 Python 入口与冻结配置一致。"""
    if "sandbox_profile" in config:
        current = asdict(executor.catalog.get(config["environment"]))
        check(current == config["sandbox_profile"], "Python 沙箱执行环境已变化，请重新审批")


def run_program(
    executor: DockerExecutor,
    config: PlanStep,
    criteria: dict[str, str],
    source: str,
    device: DeviceClient,
    authorize: Callable[[], None],
    save: Save,
) -> Receipt:
    """执行一次程序。脚本异常、证据不全或缺少断言时禁止得出通过结论。

    Args:
        executor: 本机隔离执行器。
        config: 冻结的设备和镜像权限。
        criteria: 当前验收项。
        source: Python 源码。
        device: 已核对前台包、版本和实例的设备。
        authorize: 逐操作检查授权。
        save: 持久化本次原始回执的宿主函数。

    Returns:
        与本轮设备事件绑定的程序回执。
    """
    gate = DeviceGateway(device, config["package"], frozenset(config["device_actions"]), authorize, save)
    checks: dict[str, Observation] = {}

    def handle(event: list[object]) -> object:
        """只接受检查点和明确授权的设备操作。"""
        name, *args = event
        if name != "check":
            return gate.dispatch(str(name), args)
        check(len(args) == 3, "断言参数数量不正确")
        key, passed, observed = args
        check(isinstance(key, str) and key in criteria and key not in checks, "验收项未知或重复")
        check(
            (passed is None or type(passed) is bool) and nonempty(observed) and len(observed) <= 2000,
            "断言需要布尔值或 None，以及非空的真实观察",
        )
        check(gate.events and gate.events[-1]["action"] in OBSERVE, "断言前须采集本轮设备观察，不能止于操作回执")
        checks[key] = {"passed": passed, "observed": observed, "through": len(gate.events)}
        return None

    authorize()
    check_profile(executor, config)
    log = error = ""
    try:
        log = execute_python(executor, config["environment"], config["image_id"], config["sdk_id"], source, handle)
    except ValueError as exc:
        error = str(exc)[:5000] or "测试程序异常"
    authorize()
    return Receipt(events=gate.events, checks=checks, error=error, log=log)
