"""用已登记的 ADB 工具执行 Android 行为，所有等待只读，不重试手势。"""

import time
from collections.abc import Callable

from .VaCBindings import GESTURES, LINKS
from .VaCDriver import PreconditionNotMet
from .VaCEvidenceManager import VaCEvidenceManager
from .VaCPage import Page, bounds, center, contains

WAIT_SECONDS = 6
POLL_SECONDS = 0.2


def _position(page: Page, target: str) -> tuple:
    """读取同一布局内的控件位置，显式保存比较所需的参照信息。

    Args:
        page: 已确认的当前页面。
        target: 需要定位的目标。

    Returns:
        屏幕方向、页面边界和控件左上角。
    """
    screen = bounds(page.find(page.config["screen"]))
    return page.root.get("rotation"), screen, bounds(page.find(target))[:2]


def _unchanged(page: Page, target: str, state: dict) -> bool | None:
    """只比较本次显式采集且可比的坐标。

    Args:
        page: 稳定后的界面。
        target: 已授权的位置目标。
        state: 本次行为记录的位置。

    Returns:
        位置是否相同，目标丢失或布局变化时返回 None。
    """
    before = state[target]
    try:
        after = _position(page, target)
    except PreconditionNotMet:
        return None
    return after[2] == before[2] if after[:2] == before[:2] else None


class AndroidDriver:
    """按当前尝试的设备、Skill 授权和终止条件访问界面。"""

    def __init__(self, config: dict, call: Callable, check_active: Callable, evidence: VaCEvidenceManager):
        """构建单次调用的能力表。

        Args:
            config: 已冻结的 Android 目标与行为。
            call: 受控 ADB 调用。
            check_active: 核对当前任务、授权、设备和时限。
            evidence: 本次原始记录的持久化入口。
        """
        self.config, self.call = config, call
        self.check_active, self.evidence = check_active, evidence
        self.actions = {key: self._execute for key in config["actions"]}
        self.readers = {"visible": lambda page, target, state: page.visible(target)}
        if "read_position" in self.actions:
            self.readers["position_unchanged"] = _unchanged

    def require_step(self, step: dict) -> None:
        """检查参数和项目绑定，不执行任何设备命令。

        Args:
            step: 需要预检的行为。

        Raises:
            ValueError: 目标、参数、坐标或必要关联未获授权。
        """
        name = step["action"]
        if name == "back":
            if set(step) != {"action"}:
                raise ValueError("back 不接受其他参数")
        elif name in GESTURES:
            points = step.get("coordinates")
            if (set(step) != {"action", "coordinates"} or not isinstance(points, list)
                    or len(points) != GESTURES[name] or not all(type(p) is int for p in points)
                    or not all(contains(self.config["region"], x, y) for x, y in zip(points[::2], points[1::2]))):
                raise ValueError("手势坐标无效或超出授权区域")
        else:
            target = step.get("target")
            if (set(step) != {"action", "target"} or not isinstance(target, str)
                    or target not in self.config["targets"]
                    or (name in LINKS and LINKS[name] not in self.config["targets"][target])):
                raise ValueError("行为目标或关联控件未授权")

    def require_rule(self, rule: dict, steps: list[dict]) -> None:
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
        if rule["property"] == "position_unchanged" and {"action": "read_position", "target": target} not in steps:
            raise ValueError("位置比较需要先对同一目标执行 read_position")

    def _read_page(self) -> Page:
        """读取并立即保存原始界面树，包括无法解析的采集结果。

        Returns:
            可用于定位的界面。
        """
        self.check_active()
        xml = self.call("device_ui_tree", {})
        self.evidence.save("source", {"xml": xml})
        return Page(xml, self.config)

    def _wait(self, target: str | None = None, *, detail: bool = False) -> Page:
        """在局部等待窗口内验证可见前提或连续两次稳定的原页面。

        Args:
            target: 等待出现的目标，省略时等待最终界面稳定。
            detail: 进入详情后允许暂时离开原列表。

        Returns:
            符合条件的页面。

        Raises:
            PreconditionNotMet: 观察窗口内无法确认页面或目标。
        """
        end = time.monotonic() + WAIT_SECONDS
        previous = None
        while True:
            page = self._read_page()
            try:
                if not detail:
                    page.require_screen()
                if (target and page.visible(target) is True) or (not target and previous == page.xml):
                    return page
            except PreconditionNotMet:
                pass
            previous = page.xml
            if time.monotonic() >= end:
                raise PreconditionNotMet(f"未确认 {target} 可见" if target else "无法确认原页面已稳定")
            time.sleep(POLL_SECONDS)

    def capture(self) -> Page:
        """采集最终界面，整组断言共用同一份原始依据。

        Returns:
            已稳定的受测页面。
        """
        return self._wait()

    def _perform(self, action: str, points: list[int]) -> None:
        """执行一次受控手势或返回键，回执只证明命令执行。

        Args:
            action: 由已授权行为选择的底层操作。
            points: 点击点、滑动端点或空数组。
        """
        self.check_active()
        args = dict(action=action, coordinates=points)
        receipt = self.call("device_action", args)
        self.evidence.save("receipt", dict(arguments=args, receipt=receipt))

    def _tap_element(self, page: Page, target: str) -> None:
        """确认唯一且可操作的目标后点击一次。

        Args:
            page: 操作前的页面。
            target: 项目登记的控件。
        """
        node = page.find(target)
        if node.get("clickable") != "true" or node.get("enabled") != "true":
            raise PreconditionNotMet(f"{target} 不可点击")
        self._perform("tap", center(bounds(node)))

    def _back(self) -> None:
        """确认前台包与键盘状态后发送一次返回键。"""
        self.check_active()
        ready = self.call("vac_back_ready", {"package": self.config["package"]})
        self.evidence.save("focus", {"ready": ready})
        if not ready:
            raise PreconditionNotMet("前台窗口或软键盘状态不允许返回")
        self._perform("back", [])

    def _execute(self, step: dict, state: dict) -> dict:
        """组合基础读取与手势，所有分支共用相同驱动和原始证据通道。

        Args:
            step: 已通过权限与参数校验的步骤。
            state: 仅当前请求共享的中间结果。

        Returns:
            本步采集的事实，纯操作返回空对象。
        """
        name = step["action"]
        target = step.get("target")
        if name == "wait_until_visible":
            self._wait(target)
            return {"visible": True}
        page = self._read_page()
        page.require_screen()
        if name in GESTURES:
            if name == "back":
                self._back()
            else:
                self._perform(name, step["coordinates"])
            return {}
        spec = self.config["targets"][target]
        if name == "find_element":
            return {"bounds": bounds(page.find(target))}
        if name == "read_position":
            state[target] = _position(page, target)
            return {"position": state[target][2]}
        if name in ("read_visibility", "check_visibility"):
            if name == "check_visibility":
                page.find(spec["container"])
            return {"visible": page.visible(target)}
        if name == "tap_element":
            self._tap_element(page, target)
        elif name == "tap_outside":
            self._perform("tap", page.outside_point(target))
        elif name == "press_back":
            page.find(target)
            self._back()
        elif name == "swipe_down":
            panel, handle = page.find(target), page.find(spec["handle"])
            if handle not in panel.iter() or handle.get("scrollable") == "true":
                raise PreconditionNotMet("无法确认弹层的拖动区域")
            x, y = center(bounds(handle))
            end = bounds(panel)[3] - 1
            if end <= y:
                raise PreconditionNotMet("拖动距离不足")
            self._perform("swipe", [x, y, x, end])
        elif name == "open_dialog":
            if page.visible(target) is not False:
                raise PreconditionNotMet("无法确认弹层初始关闭")
            self._tap_element(page, spec["entry"])
            self._wait(target)
        elif name == "open_item_and_return":
            if page.visible(spec["detail"]) is not False:
                raise PreconditionNotMet("无法确认详情初始关闭")
            self._tap_element(page, target)
            self._wait(spec["detail"], detail=True)
            self._back()
            self._wait(target)
        else:
            raise ValueError("未登记的 Android 行为")
        return {}
