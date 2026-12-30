"""受限的 VaC 顺序程序。前置动作和最终期望由确认的规格决定。"""

import re
from copy import deepcopy
from typing import cast

from .VaCCompiler import STEP_LIMIT
from .VaCIR import AcceptanceSpec, VaCIR

READS = {"find", "bounds", "visible", "wait_until", "require", "read_position"}
GESTURES = {"tap", "swipe", "back"}
DIRECTIONS = ("up", "down", "left", "right")


def _is_target(value: object) -> bool:
    """只允许短逻辑名，不能指定路径、包名限定资源或原始坐标。"""
    return isinstance(value, str) and re.fullmatch(r"[\w.-]{1,100}", value) is not None


def ensure_gesture(step: object) -> None:
    """检查已规范化的触发动作，禁止未知字段和自我排除。"""
    if not isinstance(step, dict) or not _is_target(step.get("target")):
        raise ValueError("触发动作需要有效目标")
    action = step.get("action")
    fields = {"action", "target"}
    if action == "tap" and "exclude" in step:
        fields.add("exclude")
        if not _is_target(step["exclude"]) or step["exclude"] == step["target"]:
            raise ValueError("排除区域必须是另一个已登记目标")
    elif action == "swipe":
        fields.add("direction")
        if step.get("direction") not in DIRECTIONS:
            raise ValueError("滑动需要明确方向")
    elif action not in ("back", "tap"):
        raise ValueError("只允许 tap、swipe 或 back 触发")
    if step.keys() != fields:
        raise ValueError("触发动作字段无效")


def validate_spec(spec: object) -> AcceptanceSpec:
    """校验用户确认的验收规格，拒绝动作、观察对象和预期之间的歧义。

    Args:
        spec: 单个验收项附带的设备要求，trigger 为 null 表示只核对状态。

    Returns:
        与输入隔离的规格副本。

    Raises:
        ValueError: 参数、依赖或触发关系无效。
    """
    fields = {"step_id", "screen", "target", "prepare", "trigger", "property", "expected"}
    if (
        not isinstance(spec, dict)
        or spec.keys() != fields
        or not isinstance(spec["step_id"], str)
        or not re.fullmatch(r"[\w.:-]{1,200}", spec["step_id"])
        or not _is_target(spec["screen"])
        or not _is_target(spec["target"])
        or not isinstance(spec["prepare"], list)
        or len(spec["prepare"]) > STEP_LIMIT - 3
        or not all(_is_target(name) for name in spec["prepare"])
        or spec["property"] not in ("visible", "position_unchanged")
        or type(spec["expected"]) is not bool
    ):
        raise ValueError("VaC 规格需要节点、页面、目标、准备列表、触发方式、属性与布尔预期")
    target, trigger = spec["target"], spec["trigger"]
    if target in spec["prepare"]:
        raise ValueError("准备阶段不能操作核对目标")
    if trigger is not None:
        ensure_gesture(trigger)
        if trigger["target"] in spec["prepare"]:
            raise ValueError("准备动作不能重复触发目标")
        if ("exclude" in trigger and trigger["exclude"] != target) or (
            trigger["action"] == "back" and trigger["target"] != target
        ):
            raise ValueError("排除区域和返回键必须绑定核对目标")
    return cast(AcceptanceSpec, deepcopy(spec))


def compile_program(request: object) -> dict[str, object]:
    """仅编译受限的区域表达式，保留目标引用，坐标必须由驱动现场计算。

    Args:
        request: Tester 交回的未信任程序。

    Returns:
        可由 VaC 通用预检继续检查的 IR。

    Raises:
        ValueError: 存在非白名单表达式、坐标、额外参数或越界步骤。
    """
    if (
        not isinstance(request, dict)
        or set(request) != {"steps", "expect"}
        or not isinstance(request["steps"], list)
        or not 1 <= len(request["steps"]) <= STEP_LIMIT
        or not isinstance(request["expect"], list)
        or len(request["expect"]) != 1
    ):
        raise ValueError("VaC 程序需要 1–32 步和唯一的验收断言")
    steps = []
    for raw in request["steps"]:
        if not isinstance(raw, dict) or not _is_target(raw.get("target")) or not isinstance(raw.get("action"), str):
            raise ValueError("程序步骤需要动作与目标")
        step = dict(raw)
        action = step["action"]
        if action in READS:
            if step.keys() != {"action", "target"}:
                raise ValueError("读取步骤只接受目标")
        else:
            if "exclude" in step:
                raise ValueError("程序须用 safe_point 和 subtract 明确区域")
            if action == "tap" and "point" in step:
                point = step.pop("point")
                match point:
                    case {"safe_point": {"subtract": [{"bounds": _}, {"bounds": excluded}]}}:
                        expected = {"safe_point": {"subtract": [{"bounds": step["target"]}, {"bounds": excluded}]}}
                        if point != expected:
                            raise ValueError("区域表达式必须绑定点击目标且不得添加字段")
                        step["exclude"] = excluded
                    case _:
                        raise ValueError("点击区域只接受 safe_point(subtract(bounds, bounds))")
            ensure_gesture(step)
        steps.append(step)
    return {"steps": steps, "expect": deepcopy(request["expect"])}


def ensure_acceptance(plan: VaCIR, spec: AcceptanceSpec) -> None:
    """整批执行和报告复核共用的规格检查，比较完整操作序列和唯一断言。

    Args:
        plan: 已编译的程序。
        spec: 从已确认清单取出的验收规格。

    Raises:
        ValueError: 预期被改写、触发顺序不符或缺少必要的状态取证。
    """
    expected = {k: spec[k] for k in ("target", "property", "expected")}
    if plan["expect"] != [expected] or type(plan["expect"][0]["expected"]) is not bool:
        raise ValueError("断言必须与已确认的目标、属性和预期一致")
    steps = plan["steps"]
    interactions = [(i, step) for i, step in enumerate(steps) if step["action"] not in READS]
    required = [{"action": "tap", "target": name} for name in spec["prepare"]]
    trigger = spec["trigger"]
    if trigger is not None:
        required.append(trigger)
    if [step for _, step in interactions] != required:
        raise ValueError("指定的准备与触发动作必须按顺序执行一次，禁止替代或补救")
    start = interactions[len(spec["prepare"]) - 1][0] + 1 if spec["prepare"] else 0
    end = interactions[-1][0] if trigger else len(steps)
    if trigger and not any(
        step["target"] == spec["target"] and step["action"] in ("wait_until", "require") for step in steps[start:end]
    ):
        raise ValueError("准备完成后须在触发前确认验收目标可见")
    if spec["property"] == "position_unchanged":
        baseline = [i for i, step in enumerate(steps) if step == {"action": "read_position", "target": spec["target"]}]
        if len(baseline) != 1 or not start <= baseline[0] < end:
            raise ValueError("位置基线必须在准备完成后、触发前采集一次")
    if trigger and any(
        step["action"] in ("require", "wait_until", "find", "bounds", "read_position") for step in steps[end + 1 :]
    ):
        raise ValueError("触发后仅允许读取可见性，不得增加通过前提")
