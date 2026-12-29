"""VaCCompiler 在执行任何行为前校验整份请求，返回隔离的计划。"""

from copy import deepcopy
from typing import cast

from .VaCContext import StateValue
from .VaCDriver import Snapshot, VaCDriver
from .VaCIR import VaCIR

STEP_LIMIT = 32


def validate_and_bind(request: object, driver: VaCDriver[Snapshot, StateValue]) -> VaCIR:
    """预检所有行为与断言依赖，保留原始步骤和预期的顺序。

    Args:
        request: Tester 提交的有序行为与独立断言。
        driver: 本次尝试的授权能力。

    Returns:
        与调用方隔离的执行计划。

    Raises:
        ValueError: 请求结构、授权或依赖不满足约束。
    """
    if not isinstance(request, dict) or set(request) != {"steps", "expect"}:
        raise ValueError("核验请求只接受 steps 和 expect")
    steps, assertions = request["steps"], request["expect"]
    if not isinstance(steps, list) or not 1 <= len(steps) <= STEP_LIMIT:
        raise ValueError(f"需要 1–{STEP_LIMIT} 个行为")
    if not isinstance(assertions, list) or not assertions:
        raise ValueError("至少声明一条独立断言")
    for step in steps:
        if (
            not isinstance(step, dict)
            or not isinstance(step.get("action"), str)
            or step["action"] not in driver.actions
        ):
            raise ValueError("行为未授权")
        driver.require_step(step)
    for assertion in assertions:
        if (
            not isinstance(assertion, dict)
            or set(assertion) != {"target", "property", "expected"}
            or not isinstance(assertion["target"], str)
            or not isinstance(assertion["property"], str)
            or assertion["property"] not in driver.readers
        ):
            raise ValueError("断言字段无效或属性未授权")
        driver.require_rule(assertion, steps)
    return cast(VaCIR, deepcopy(request))
