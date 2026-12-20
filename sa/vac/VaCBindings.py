"""Android 设备能力由管理员的项目 Skill 声明，模型不能提交选择器或权限。"""

import re

from .VaCCompiler import STEP_LIMIT

READS = {"find_element", "read_position", "read_visibility", "wait_until_visible", "check_visibility"}
GESTURES = {"tap": 2, "swipe": 4, "back": 0}
LINKS = {"tap_outside": "outside", "swipe_down": "handle", "open_dialog": "entry",
         "open_item_and_return": "detail", "check_visibility": "container"}
ACTIONS = READS | GESTURES.keys() | LINKS.keys() | {"tap_element", "press_back"}


def check_bindings(config: dict, tools: list[str]) -> None:
    """检查本地 Skill 的标识绑定与底层权限，禁止从模型输入提升权限。

    Args:
        config: Skill 的 vac 字段。
        tools: 已登记的普通设备工具。

    Raises:
        ValueError: 目标、权限、行为或坐标范围无效。
    """
    if (not isinstance(config, dict) or not {"package", "screen", "targets", "actions"} <= config.keys()
            or config.keys() - {"package", "screen", "targets", "actions", "region"}
            or not isinstance(config["package"], str) or not config["package"].strip()
            or not isinstance(config["screen"], str) or not isinstance(config["targets"], dict)
            or config["screen"] not in config["targets"]):
        raise ValueError("VaC 需要包名、页面标记、目标和行为授权")
    actions = config["actions"]
    if (not isinstance(actions, list) or not actions
            or not all(isinstance(a, str) and a in ACTIONS for a in actions)
            or "device_ui_tree" not in tools or (set(actions) - READS and "device_action" not in tools)):
        raise ValueError("VaC 行为无效或缺少底层设备权限")
    targets = config["targets"]
    for name, spec in targets.items():
        if (not isinstance(name, str) or not re.fullmatch(r"[\w.-]{1,100}", name)
                or not isinstance(spec, dict) or spec.keys() - {"id", "description", *LINKS.values()}
                or len({"id", "description"} & spec.keys()) != 1
                or any(not isinstance(v, str) or not v.strip() for v in spec.values())
                or any(spec[k] not in targets or spec[k] == name for k in spec.keys() & LINKS.values())):
            raise ValueError("VaC 目标需要唯一 resource-id 或 content-desc，关联目标须已登记")
    if "region" in config or {"tap", "swipe"} & set(actions):
        area = config.get("region")
        if (not isinstance(area, list) or len(area) != 4
                or any(type(p) is not int or not 0 <= p <= 16384 for p in area)
                or area[0] >= area[2] or area[1] >= area[3]):
            raise ValueError("VaC 原始坐标操作需要有效的授权区域 region")


def device_schema(config: dict) -> dict:
    """按授权发布可选步骤、目标、参数及独立断言的 JSON 结构。

    Args:
        config: 已冻结的设备能力。

    Returns:
        vac_device 的 request 参数定义。
    """
    target = {"type": "string", "enum": list(config["targets"])}
    choices = []
    for name in config["actions"]:
        fields = {"action": {"type": "string", "enum": [name]}}
        if name not in GESTURES:
            allowed = [k for k, spec in config["targets"].items() if name not in LINKS or LINKS[name] in spec]
            if not allowed:
                continue
            fields["target"] = {"type": "string", "enum": allowed}
        elif GESTURES[name]:
            fields["coordinates"] = dict(type="array", items={"type": "integer"},
                                         minItems=GESTURES[name], maxItems=GESTURES[name])
        choices.append(dict(type="object", properties=fields, required=list(fields), additionalProperties=False))
    if not choices:
        raise ValueError("VaC 没有绑定可执行的目标")
    props = ["visible"]
    if "read_position" in config["actions"]:
        props.append("position_unchanged")
    rule = dict(target=target, property={"type": "string", "enum": props}, expected={"type": "boolean"})
    return dict(type="object", required=["steps", "expect"], additionalProperties=False, properties={
        "steps": dict(type="array", minItems=1, maxItems=STEP_LIMIT, items={"anyOf": choices}),
        "expect": dict(type="array", minItems=1, items=dict(
            type="object", required=list(rule), properties=rule, additionalProperties=False)),
    })
