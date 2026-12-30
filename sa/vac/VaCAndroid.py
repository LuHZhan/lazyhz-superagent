"""用已登记的 ADB 工具执行 Android 行为，所有等待只读，不重试手势。"""

import time
from collections.abc import Callable
from typing import NamedTuple, cast

from .VaCBindings import (
    GESTURE_COORDINATE_COUNTS,
    READ_ACTIONS,
    REQUIRED_TARGET_LINKS,
    DeviceBindings,
)
from .VaCContext import DriverState
from .VaCDriver import ActionHandler, PreconditionNotMet, PropertyReader
from .VaCEvidenceManager import VaCEvidenceManager
from .VaCIR import ActionStep, ExpectedAssertion
from .VaCPage import Bounds, Page, bounds, center, contains

WAIT_SECONDS = 6
VISIBLE_WAIT_SECONDS = 30
POLL_SECONDS = 0.2


class ElementPosition(NamedTuple):
    """记录控件的左上角坐标，以及判断两次采集能否比较所需的页面信息。"""

    rotation: str | None
    screen_bounds: Bounds
    top_left: tuple[int, int]


# 位置基准按目标名保存，可见性以 visible: 为前缀，无法判断时保留 None。
AndroidObservation = ElementPosition | bool | None


def get_element_position(page: Page, target: str) -> ElementPosition:
    """读取同一布局内的控件位置，显式保存比较所需的参照信息。

    Args:
        page: 已确认的当前页面。
        target: 需要定位的目标。

    Returns:
        屏幕方向、页面边界和控件左上角。
    """
    screen_bounds = bounds(page.find(page.config["screen"]))
    left, top, _, _ = bounds(page.find(target))
    return ElementPosition(page.root.get("rotation"), screen_bounds, (left, top))


def _is_position_unchanged(page: Page, target: str, state: DriverState[AndroidObservation]) -> bool | None:
    """只比较本次显式采集且可比的坐标。

    Args:
        page: 稳定后的界面。
        target: 已授权的位置目标。
        state: 本次行为记录的位置。

    Returns:
        位置是否相同，目标丢失或布局变化时返回 None。
    """
    before = state.get(target)
    if not isinstance(before, ElementPosition):
        return None
    try:
        after = get_element_position(page, target)
    except PreconditionNotMet:
        return None
    if after.rotation != before.rotation or after.screen_bounds != before.screen_bounds:
        return None
    return after.top_left == before.top_left


def _selected(page: Page, target: str, state: DriverState[AndroidObservation]) -> bool | None:
    """只读取 Android 的显式选中属性。"""
    return {"true": True, "false": False}.get(page.find(target).get("selected"))


def _lower_half(page: Page, target: str, state: DriverState[AndroidObservation]) -> bool:
    """以受测窗口的纵向中线为基准，验证目标中心在下半区。"""
    _, top, _, bottom = bounds(page.nodes[0])
    _, y, _, end = bounds(page.find(target))
    return y + end > top + bottom


def _appeared(page: Page, target: str, state: DriverState[AndroidObservation]) -> bool | None:
    """同一请求中对比初始观察和最终稳定快照。"""
    before, after = state.get("visible:" + target), page.visible(target)
    if not isinstance(before, bool) or after is None:
        return None
    return not before and after


def _same_label(page: Page, target: str, state: DriverState[AndroidObservation]) -> bool | None:
    """比较独立目标的完整非空标签。排除自身、嵌套回指、无文本和省略标题。"""
    spec = page.config["targets"][target]
    node, other = page.find(target), page.find(spec["compare_to"])
    if node in other.iter() or other in node.iter():
        return None
    title = (
        (node.get("text") or node.get("content-desc") or "").removeprefix(spec.get("description_prefix", "")).strip()
    )
    if not title or title.endswith(("...", "…")) or node.get("password") == "true":
        return None
    matches = [
        child
        for child in other.iter("node")
        if child in page.nodes
        and child.get("package") == page.config["package"]
        and child.get("password") != "true"
        and title in (child.get("text", "").strip(), child.get("content-desc", "").strip())
    ]
    if len(matches) != 1:
        return None
    bounds(matches[0])
    return True


class AndroidDriver:
    """按当前尝试的设备、动作授权和终止条件访问界面。"""

    def __init__(
        self,
        config: DeviceBindings,
        call: Callable[[str, dict[str, object]], str | bool],
        check_active: Callable[[], None],
        evidence: VaCEvidenceManager,
    ) -> None:
        """构建单次调用的能力表。

        Args:
            config: 已冻结的 Android 目标与行为。
            call: 受控 ADB 调用。
            check_active: 核对当前任务、授权、设备和时限。
            evidence: 本次原始记录的持久化入口。
        """
        self.config, self.call = config, call
        self.check_active, self.evidence = check_active, evidence
        self.actions: dict[str, ActionHandler[AndroidObservation]] = {
            name: self._execute_step for name in config["actions"]
        }
        self.seen_targets: set[str] = set()
        self._first_step = True
        self.readers: dict[str, PropertyReader[Page, AndroidObservation]] = {"visible": self._get_final_visibility}
        if config.get("dynamic") and not config.get("spec"):
            self.readers.update(selected=_selected, lower_half=_lower_half, same_label=_same_label, appeared=_appeared)
        if "read_position" in self.actions:
            self.readers["position_unchanged"] = _is_position_unchanged

    def _get_final_visibility(self, page: Page, target: str, state: DriverState[AndroidObservation]) -> bool | None:
        """区分目标确实不可见和动态标识从未得到确认两种情况。

        Args:
            page: 用于最终断言的稳定界面。
            target: 待核验的控件名。
            state: 驱动共享状态，可见性判断无需位置基准。

        Returns:
            控件是否可见，无法可靠判断时为 None。
        """
        visible = page.visible(target)
        if (
            visible is False
            and self.config.get("dynamic")
            and target not in self.seen_targets
            and not self.config["targets"][target].get("container")
        ):
            return None
        return visible

    def require_step(self, step: ActionStep) -> None:
        """检查参数和项目绑定，不执行任何设备命令。

        Args:
            step: 需要预检的行为。

        Raises:
            ValueError: 目标、参数、坐标或必要关联未获授权。
        """
        action = step["action"]
        if action == "back":
            if set(step) != {"action"}:
                raise ValueError("back 不接受其他参数")
            return

        if action in GESTURE_COORDINATE_COUNTS:
            coordinates = step.get("coordinates")
            if (
                set(step) != {"action", "coordinates"}
                or not isinstance(coordinates, list)
                or len(coordinates) != GESTURE_COORDINATE_COUNTS[action]
                or not all(type(value) is int for value in coordinates)
                or not all(contains(self.config["region"], x, y) for x, y in zip(coordinates[::2], coordinates[1::2]))
            ):
                raise ValueError("手势坐标无效或超出授权区域")
            return

        target = step.get("target")
        required_link = REQUIRED_TARGET_LINKS.get(action)
        if (
            set(step) != {"action", "target"}
            or not isinstance(target, str)
            or target not in self.config["targets"]
            or (required_link is not None and required_link not in self.config["targets"][target])
        ):
            raise ValueError("行为目标或关联控件未授权")

    def require_rule(self, rule: ExpectedAssertion, steps: list[ActionStep]) -> None:
        """仅为请求中的属性校验类型与必要前序行为。

        Args:
            rule: 本次需要核验的断言。
            steps: 已授权的行为列表。

        Raises:
            ValueError: 目标、预期类型或采集依赖无效。
        """
        target = rule["target"]
        if target not in self.config["targets"] or type(rule["expected"]) is not bool:
            raise ValueError("断言需要已授权的目标和布尔预期")
        if rule["property"] == "same_label" and not self.config["targets"][target].get("compare_to"):
            raise ValueError("核对标签需在目标上设置 compare_to")
        if rule["property"] == "appeared":
            baseline = max(
                (i for i, step in enumerate(steps) if step == {"action": "read_visibility", "target": target}),
                default=-1,
            )
            if baseline < 0 or sum(s["action"] not in READ_ACTIONS for s in steps[baseline + 1 :]) != 1:
                raise ValueError("出现断言要求在准备完成后读取目标可见性，随后只能有一次触发动作")
        if rule["property"] == "position_unchanged" and {"action": "read_position", "target": target} not in steps:
            raise ValueError("位置比较需要先对同一目标执行 read_position")

    def _read_page(self) -> Page:
        """读取并立即保存原始界面树，包括无法解析的采集结果。

        Returns:
            可用于定位的界面。
        """
        self.check_active()
        xml = cast(str, self.call("device_ui_tree", {}))
        self.evidence.save("source", {"xml": xml})
        page = Page(xml, self.config)
        if self.config.get("dynamic"):
            for name in self.config["targets"]:
                if name not in self.seen_targets and page.visible(name) is True:
                    self.seen_targets.add(name)
        return page

    def _wait_for_page(self, target: str | None = None, *, allow_detail: bool = False) -> Page:
        """在局部等待窗口内验证可见前提或连续两次稳定的原页面。

        Args:
            target: 等待出现的目标，省略时等待最终界面稳定。
            allow_detail: 进入详情后允许暂时离开原列表。

        Returns:
            符合条件的页面。

        Raises:
            PreconditionNotMet: 观察窗口内无法确认页面或目标。
        """
        # 冷启动后的资源加载可能超过普通页面稳定时间。仅延长主动等待，仍受请求总时限约束。
        wait = (
            VISIBLE_WAIT_SECONDS
            if target and self.config.get("dynamic") and not self.config.get("spec")
            else WAIT_SECONDS
        )
        deadline = time.monotonic() + wait
        previous_xml = None
        while True:
            page = self._read_page()
            try:
                if not allow_detail:
                    page.require_screen()
                if target:
                    if page.visible(target) is True:
                        return page
                elif previous_xml == page.xml:
                    return page
            except PreconditionNotMet:
                pass
            previous_xml = page.xml
            if time.monotonic() >= deadline:
                raise PreconditionNotMet(f"未确认 {target} 可见" if target else "无法确认原页面已稳定")
            time.sleep(POLL_SECONDS)

    def capture(self) -> Page:
        """采集最终界面，整组断言共用同一份原始依据。

        Returns:
            已稳定的受测页面。
        """
        return self._wait_for_page()

    def _perform_gesture(self, action: str, points: list[int]) -> None:
        """执行一次受控手势或返回键，回执只证明命令执行。

        Args:
            action: 由已授权行为选择的底层操作。
            points: 点击点、滑动端点或空数组。
        """
        self.check_active()
        args = {"action": action, "coordinates": points}
        receipt = self.call("device_action", args)
        self.evidence.save("receipt", {"arguments": args, "receipt": receipt})

    def _tap_element(self, page: Page, target: str) -> None:
        """确认唯一且可操作的目标后点击一次。

        Args:
            page: 操作前的页面。
            target: 本次绑定的控件。
        """
        node = page.find(target)
        if node.get("clickable") != "true" or node.get("enabled") != "true":
            raise PreconditionNotMet(f"{target} 不可点击")
        self._perform_gesture("tap", center(bounds(node)))

    def _press_back(self) -> None:
        """确认前台包与键盘状态后发送一次返回键。"""
        self.check_active()
        ready = self.call("vac_back_ready", {"package": self.config["package"]})
        self.evidence.save("focus", {"ready": ready})
        if not ready:
            raise PreconditionNotMet("前台窗口或软键盘状态不允许返回")
        self._perform_gesture("back", [])

    def _swipe_down(self, page: Page, target: str, handle_name: str) -> None:
        """确认拖动手柄属于弹层且不可滚动后，向弹层底部滑动一次。

        Args:
            page: 已校验当前屏幕的页面。
            target: 目标弹层。
            handle_name: 登记的拖动手柄。

        Raises:
            PreconditionNotMet: 无法确认手柄归属或缺少向下拖动的空间。
        """
        panel = page.find(target)
        handle = page.find(handle_name)
        if handle not in panel.iter() or handle.get("scrollable") == "true":
            raise PreconditionNotMet("无法确认弹层的拖动区域")
        x, y = center(bounds(handle))
        _, _, _, panel_bottom = bounds(panel)
        end_y = panel_bottom - 1
        if end_y <= y:
            raise PreconditionNotMet("拖动距离不足")
        self._perform_gesture("swipe", [x, y, x, end_y])

    def _execute_step(self, step: ActionStep, state: DriverState[AndroidObservation]) -> dict[str, object]:
        """组合基础读取与手势，所有分支共用相同驱动和原始证据通道。

        Args:
            step: 已通过权限与参数校验的步骤。
            state: 本次核验共享的中间结果，读取位置时原地登记目标基线。

        Returns:
            本步采集的事实，纯操作返回空对象。
        """
        action = step["action"]
        first = self._first_step
        self._first_step = False
        if action == "wait_until_visible":
            self._wait_for_page(step["target"])
            return {"visible": True}
        # 应用进程启动早于首屏就绪。只为首步动态点击等待，不能重放手势或延后已记录的基准。
        if first and action == "tap_element" and self.config.get("dynamic") and not self.config.get("spec"):
            page = self._wait_for_page(step["target"])
        else:
            page = self._read_page()
        page.require_screen()
        if action in GESTURE_COORDINATE_COUNTS:
            if action == "back":
                self._press_back()
            else:
                self._perform_gesture(action, step["coordinates"])
            return {}
        target = step["target"]
        if action in READ_ACTIONS:
            return self._observe_target(page, action, target, state)
        self._act_on_target(page, action, target)
        return {}

    def _observe_target(
        self,
        page: Page,
        action: str,
        target: str,
        state: DriverState[AndroidObservation],
    ) -> dict[str, object]:
        """只读取当前界面。显式要求读取基准时才修改本次检查的状态。

        Args:
            page: 已核对前台窗口的界面树。
            action: 无手势的观察操作，等待已由入口处理。
            target: 已授权的逻辑目标。
            state: 本次运行共享的位置和可见性基准。

        Returns:
            该目标的边界、坐标或可见性证据。
        """
        if action == "find_element":
            return {"bounds": bounds(page.find(target))}
        if action == "read_position":
            baseline = get_element_position(page, target)
            state[target] = baseline
            return {"position": baseline.top_left}
        if action in ("read_visibility", "check_visibility"):
            if action == "check_visibility":
                page.find(self.config["targets"][target]["container"])
            visible = page.visible(target)
            if action == "read_visibility":
                state["visible:" + target] = visible
            return {"visible": visible}
        raise ValueError("未登记的 Android 读取操作")

    def _act_on_target(self, page: Page, action: str, target: str) -> None:
        """在已确认的界面执行目标操作。命令发送后只允许观察，不重试手势。"""
        spec = self.config["targets"][target]
        if action == "tap_element":
            self._tap_element(page, target)
        elif action == "tap_outside":
            self._perform_gesture("tap", page.outside_point(target))
        elif action == "press_back":
            page.find(target)
            self._press_back()
        elif action == "swipe_down":
            self._swipe_down(page, target, spec["handle"])
        elif action == "open_dialog":
            if page.visible(target) is not False:
                raise PreconditionNotMet("无法确认弹层初始关闭")
            self._tap_element(page, spec["entry"])
            self._wait_for_page(target)
        elif action == "open_item_and_return":
            if page.visible(spec["detail"]) is not False:
                raise PreconditionNotMet("无法确认详情初始关闭")
            self._tap_element(page, target)
            self._wait_for_page(spec["detail"], allow_detail=True)
            self._press_back()
            self._wait_for_page(target)
        else:
            raise ValueError("未登记的 Android 行为")
