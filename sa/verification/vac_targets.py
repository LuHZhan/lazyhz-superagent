"""验证流程为普通规则和本体规则共用的动态控件授权范围。"""

from ..vac.VaCBindings import (
    READ_ACTIONS,
    REQUIRED_TARGET_LINKS,
    DeviceBindings,
    Target,
    check_bindings,
)

# 动态目标只允许按控件操作。原始坐标和无目标返回键另需显式授权。
BUILTIN_ACTIONS = sorted(READ_ACTIONS | REQUIRED_TARGET_LINKS.keys() | {"tap_element", "press_back"})


def bind_targets(
    package: str,
    screen: str,
    targets: dict[str, Target],
    *,
    actions: set[str] | None = None,
) -> DeviceBindings:
    """将应用与动态控件绑定，限制可用行为和资源标识的范围。

    Args:
        package: 受测应用包名。
        screen: 必须能在当前页面定位的标记控件名。
        targets: 各目标的定位方式与关联控件。
        actions: 进一步收窄的动作集合，省略时使用全部内置控件动作。

    Returns:
        可交给驱动的绑定配置。

    Raises:
        ValueError: 动作越权、定位不明或控件超出应用范围。
    """
    if not isinstance(targets, dict) or not 1 <= len(targets) <= 64:
        raise ValueError("VaC 需要 1–64 个控件")
    if actions is not None and not actions.issubset(BUILTIN_ACTIONS):
        raise ValueError("动作超出平台内置能力")
    allowed = list(BUILTIN_ACTIONS) if actions is None else sorted(actions)
    config: DeviceBindings = {"package": package, "actions": allowed, "screen": screen, "targets": targets}
    check_bindings(config, ["device_ui_tree", "device_action"])
    for spec in targets.values():
        seen = set()
        parent = spec.get("container")
        while parent:
            if parent in seen:
                raise ValueError("定位容器不能循环引用")
            seen.add(parent)
            parent = targets[parent].get("container")
        selector = next(spec[k] for k in ("id", "description", "text", "description_prefix") if k in spec)
        if len(selector) > 512 or selector != selector.strip():
            raise ValueError("控件标识过长或有首尾空白")
        if ":" in spec.get("id", "") and selector != "android:id/content" and not selector.startswith(package + ":id/"):
            raise ValueError("控件 ID 超出受测应用")
    return {**config, "dynamic": True}
