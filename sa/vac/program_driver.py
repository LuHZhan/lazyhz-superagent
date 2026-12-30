"""仅接受已编译基础动作，沿用 Android 的设备授权、只读等待与取证。"""

from collections.abc import Callable

from .program import READS, ensure_gesture
from .VaCAndroid import AndroidDriver, AndroidObservation, get_element_position
from .VaCBindings import DeviceBindings
from .VaCContext import DriverState
from .VaCDriver import PreconditionNotMet
from .VaCEvidenceManager import VaCEvidenceManager
from .VaCIR import ActionStep
from .VaCPage import Page, bounds, center, contains


class ProgramDriver(AndroidDriver):
    """基础工具采用控件相对坐标，拒绝 Tester 直接提交像素。"""

    def __init__(
        self,
        config: DeviceBindings,
        call: Callable[[str, dict[str, object]], str | bool],
        check_active: Callable[[], None],
        evidence: VaCEvidenceManager,
    ) -> None:
        """只注册已确认规格及项目授权允许的基础操作。

        Args:
            config: 经验证适配层核对的包名、映射和独立规格。
            call: 专用设备会话的操作入口。
            check_active: 实际调用前复核任务状态、权限和时限。
            evidence: 绑定本次验收项的证据记录器。
        """
        super().__init__(config, call, check_active, evidence)
        self.actions = {name: self._execute_primitive for name in config["actions"]}

    def require_step(self, step: ActionStep) -> None:
        """限制控件、区域表达式和手势参数，不沿用原始坐标协议。"""
        target = step.get("target")
        if not isinstance(target, str) or target not in self.config["targets"]:
            raise ValueError("程序目标未授权")
        if step["action"] in READS:
            if set(step) != {"action", "target"}:
                raise ValueError("读取动作不接受额外参数")
        else:
            ensure_gesture(step)
            if "exclude" in step and step["exclude"] not in self.config["targets"]:
                raise ValueError("排除区域未授权")

    def _execute_primitive(
        self,
        step: ActionStep,
        state: DriverState[AndroidObservation],
    ) -> dict[str, object]:
        """按最新界面树重验前提，手势至多发送一次，记录实际使用的位置。"""
        action, target = step["action"], step["target"]
        if action == "wait_until":
            self._wait_for_page(target)
            return {"visible": True}
        page = self._read_page()
        page.require_screen()
        if action == "visible":
            return {"visible": page.visible(target)}
        node = page.find(target)
        if action in ("find", "bounds"):
            return {"bounds": bounds(node)}
        if action == "require":
            if page.visible(target) is not True:
                raise PreconditionNotMet("无法确认目标可见")
            return {"visible": True}
        if action == "read_position":
            position = get_element_position(page, target)
            state[target] = position
            return {"position": position.top_left}
        spec = self.config["spec"]
        # 前置等待之后的界面仍可能改变。触发与目标必须在同一帧重新确认。
        if step == spec["trigger"] and page.visible(spec["target"]) is not True:
            raise PreconditionNotMet("触发时无法确认验收目标仍然可见")
        if page.visible(target) is not True:
            raise PreconditionNotMet("无法确认操作控件位于指定容器内")
        if action == "back":
            self._press_back()
            return {}
        if node.get("enabled") != "true":
            raise PreconditionNotMet(f"{target} 未启用或无法确认可用")
        if action == "tap":
            if node.get("clickable") != "true":
                raise PreconditionNotMet(f"{target} 无法确认可点击")
            point = page.safe_point(target, step["exclude"]) if "exclude" in step else center(bounds(node))
            if any(
                other is not node
                and other.get("clickable") == "true"
                and node not in other.iter()
                and contains(bounds(other), *point)
                for other in page.nodes
            ):
                raise PreconditionNotMet("点击位置可能命中其他控件")
            self._perform_gesture("tap", point)
            return {"target": target, "coordinates": point}
        if action == "swipe":
            points = _swipe_points(page, target, spec["target"], step["direction"])
            self._perform_gesture("swipe", points)
            return {"target": target, "coordinates": points}
        raise ValueError("未登记的程序动作")


def _swipe_points(page: Page, handle: str, target: str, direction: str) -> list[int]:
    """把滑动起点限制在核对对象内的手柄，终点限制在对象边界内。"""
    panel, node = page.find(target), page.find(handle)
    if node not in panel.iter() or (node is not panel and node.get("scrollable") == "true"):
        raise PreconditionNotMet("无法确认手势目标与拖动区域的关系")
    rect = bounds(panel)
    left, top, right, bottom = rect
    x, y = center(bounds(node))
    end = {"up": [x, top], "down": [x, bottom - 1], "left": [left, y], "right": [right - 1, y]}[direction]
    if not contains(rect, x, y) or end == [x, y]:
        raise PreconditionNotMet("滑动范围无效")
    return [x, y, *end]
