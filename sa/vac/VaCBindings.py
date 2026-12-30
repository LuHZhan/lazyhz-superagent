"""校验平台绑定或项目预设的 Android 目标与动作权限。"""

import re
from typing import NotRequired, TypedDict

from .VaCCompiler import STEP_LIMIT
from .VaCIR import AcceptanceSpec

READ_ACTIONS = {"find_element", "read_position", "read_visibility", "wait_until_visible", "check_visibility"}
GESTURE_COORDINATE_COUNTS = {"tap": 2, "swipe": 4, "back": 0}
REQUIRED_TARGET_LINKS = {
    "tap_outside": "outside",
    "swipe_down": "handle",
    "open_dialog": "entry",
    "open_item_and_return": "detail",
    "check_visibility": "container",
}
SUPPORTED_ACTIONS = (
    READ_ACTIONS
    | GESTURE_COORDINATE_COUNTS.keys()
    | REQUIRED_TARGET_LINKS.keys()
    | {
        "tap_element",
        "press_back",
    }
)

# 保留测试方案、Skill 配置和既有驱动使用的导入名称。
READS = READ_ACTIONS
GESTURES = GESTURE_COORDINATE_COUNTS
LINKS = REQUIRED_TARGET_LINKS
ACTIONS = SUPPORTED_ACTIONS


class Target(TypedDict, total=False):
    """目标必须指定一种定位方式，关联字段按动作要求填写。"""

    id: str
    description: str
    text: str
    description_prefix: str
    compare_to: str
    has: str
    outside: str
    handle: str
    entry: str
    detail: str
    container: str


class DeviceBindings(TypedDict):
    """Skill 或仓库方案授予的目标和动作范围。"""

    package: str
    screen: str
    targets: dict[str, Target]
    actions: list[str]
    region: NotRequired[list[int]]
    spec: NotRequired[AcceptanceSpec]
    dynamic: NotRequired[bool]  # 仅在 SA 校验动态目标后添加，Skill 不可自行声明。


def _ensure_valid_target(name: str, spec: object, targets: dict[str, Target]) -> None:
    """确认控件使用唯一一种定位方式，且所需关联指向其他已登记目标。

    Args:
        name: 规则中使用的控件名。
        spec: 该控件的定位标识和关联配置。
        targets: 本次可引用的全部控件。

    Raises:
        ValueError: 控件名、定位标识或关联配置无效。
    """
    selector_keys = {"id", "description", "text", "description_prefix"}
    link_keys = {*REQUIRED_TARGET_LINKS.values(), "compare_to", "has"}
    if (
        not isinstance(name, str)
        or not re.fullmatch(r"[\w.-]{1,100}", name)
        or not isinstance(spec, dict)
        or spec.keys() - (selector_keys | link_keys)
        or len(selector_keys & spec.keys()) != 1
        or any(not isinstance(value, str) or not value.strip() for value in spec.values())
        or any(spec[link] not in targets or spec[link] == name for link in spec.keys() & link_keys)
    ):
        raise ValueError("VaC 目标需要唯一 resource-id、content-desc、文本或描述前缀，关联目标须已登记")


def check_bindings(config: DeviceBindings, tools: list[str]) -> None:
    """检查控件的标识绑定与底层权限，禁止从模型输入提升权限。

    Args:
        config: SA 绑定到本次规则的目标和授权。
        tools: 已登记的普通设备工具。

    Raises:
        ValueError: 目标、权限、行为或坐标范围无效。
    """
    required_fields = {"package", "screen", "targets", "actions"}
    if (
        not isinstance(config, dict)
        or not required_fields <= config.keys()
        or config.keys() - (required_fields | {"region"})
        or not isinstance(config["package"], str)
        or not config["package"].strip()
        or not isinstance(config["screen"], str)
        or not isinstance(config["targets"], dict)
        or config["screen"] not in config["targets"]
    ):
        raise ValueError("VaC 需要包名、页面标记、目标和行为授权")

    actions = config["actions"]
    if (
        not isinstance(actions, list)
        or not actions
        or not all(isinstance(action, str) and action in SUPPORTED_ACTIONS for action in actions)
        or "device_ui_tree" not in tools
        or (set(actions) - READ_ACTIONS and "device_action" not in tools)
    ):
        raise ValueError("VaC 行为无效或缺少底层设备权限")

    targets = config["targets"]
    for name, spec in targets.items():
        _ensure_valid_target(name, spec, targets)
    for spec in targets.values():
        if "has" in spec and {"container", "has"} & targets[spec["has"]].keys():
            raise ValueError("has 需要独立的子控件选择器，不能嵌套 has 或 container")

    if "region" in config or {"tap", "swipe"} & set(actions):
        region = config.get("region")
        if (
            not isinstance(region, list)
            or len(region) != 4
            or any(type(point) is not int or not 0 <= point <= 16384 for point in region)
            or region[0] >= region[2]
            or region[1] >= region[3]
        ):
            raise ValueError("VaC 原始坐标操作需要有效的授权区域 region")


def _action_schemas(config: DeviceBindings) -> list[dict[str, object]]:
    """按授权动作生成可执行的步骤，跳过缺少关联目标的动作。

    Args:
        config: 通过绑定校验的设备授权。

    Returns:
        逐个动作生成的 JSON Schema，保留声明顺序。

    Raises:
        ValueError: 没有可以执行的动作。
    """
    targets = config["targets"]
    step_schemas: list[dict[str, object]] = []
    for action in config["actions"]:
        fields: dict[str, object] = {"action": {"type": "string", "enum": [action]}}
        if action not in GESTURE_COORDINATE_COUNTS:
            required_link = REQUIRED_TARGET_LINKS.get(action)
            allowed_targets = [name for name, spec in targets.items() if required_link is None or required_link in spec]
            if not allowed_targets:
                continue
            fields["target"] = {"type": "string", "enum": allowed_targets}
        elif coordinate_count := GESTURE_COORDINATE_COUNTS[action]:
            fields["coordinates"] = {
                "type": "array",
                "items": {"type": "integer"},
                "minItems": coordinate_count,
                "maxItems": coordinate_count,
            }
        step_schemas.append(
            {
                "type": "object",
                "properties": fields,
                "required": list(fields),
                "additionalProperties": False,
            }
        )
    if not step_schemas:
        raise ValueError("VaC 没有绑定可执行的目标")
    return step_schemas


def device_schema(config: DeviceBindings) -> dict[str, object]:
    """根据授权生成动作和最终断言的 JSON Schema。

    Args:
        config: 已冻结的设备能力。

    Returns:
        核验请求的步骤与断言参数定义。

    Raises:
        ValueError: 没有符合授权和控件关联要求的动作。
    """
    targets = config["targets"]
    step_schemas = _action_schemas(config)

    allowed_properties = ["visible"]
    if "read_position" in config["actions"]:
        allowed_properties.append("position_unchanged")
    assertion_fields = {
        "target": {"type": "string", "enum": list(targets)},
        "property": {"type": "string", "enum": allowed_properties},
        "expected": {"type": "boolean"},
    }
    return {
        "type": "object",
        "required": ["steps", "expect"],
        "additionalProperties": False,
        "properties": {
            "steps": {
                "type": "array",
                "minItems": 1,
                "maxItems": STEP_LIMIT,
                "items": {"anyOf": step_schemas},
            },
            "expect": {
                "type": "array",
                "minItems": 1,
                "items": {
                    "type": "object",
                    "required": list(assertion_fields),
                    "properties": assertion_fields,
                    "additionalProperties": False,
                },
            },
        },
    }
