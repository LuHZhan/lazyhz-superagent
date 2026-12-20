"""从 Android UI 树解析当前应用的唯一目标，区分缺失与不可判读。"""

import re
from xml.etree import ElementTree as ET

from .VaCDriver import PreconditionNotMet

Bounds = tuple[int, int, int, int]


def bounds(node: ET.Element) -> Bounds:
    """读取控件占用的半开矩形，边界不可用时不得猜测点击点。

    Args:
        node: 当前界面树上的控件。

    Returns:
        左、上、右、下四个像素坐标。

    Raises:
        PreconditionNotMet: 控件没有有效边界。
    """
    match = re.fullmatch(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", node.get("bounds", ""))
    if match:
        x, y, right, bottom = map(int, match.groups())
        if x < right <= 16384 and y < bottom <= 16384:
            return x, y, right, bottom
    raise PreconditionNotMet("无法确认目标边界")


def center(rect: Bounds) -> list[int]:
    """计算安全矩形内的中心点。

    Args:
        rect: 已确认的目标边界。

    Returns:
        中心点横纵坐标。
    """
    left, top, right, bottom = rect
    return [(left + right) // 2, (top + bottom) // 2]


def contains(rect: Bounds, x: int, y: int) -> bool:
    """判断坐标是否在半开矩形内。

    Args:
        rect: 授权区域或控件边界。
        x: 横坐标。
        y: 纵坐标。

    Returns:
        点是否落在区域内。
    """
    return rect[0] <= x < rect[2] and rect[1] <= y < rect[3]


class Page:
    """单次 UI 树采集，只在已绑定的包和页面内判定目标状态。"""

    def __init__(self, xml: str, config: dict):
        """解析 ADB 输出，忽略结束标签后的工具提示。

        Args:
            xml: UIAutomator 原始输出。
            config: 本次 Skill 的包名和选择器。

        Raises:
            ValueError: 采集内容损坏。
        """
        self.config = config
        start, end = xml.find("<hierarchy"), xml.rfind("</hierarchy>")
        if start < 0 or end < start:
            raise ValueError("设备界面树不完整")
        self.xml = xml[start:end + len("</hierarchy>")]
        try:
            self.root = ET.fromstring(self.xml)
        except ET.ParseError as error:
            raise ValueError("无法解析设备界面树") from error
        self.nodes = [n for n in self.root.iter("node") if n.get("visible-to-user") != "false"]

    def find(self, target: str, *, required: bool = True) -> ET.Element | None:
        """严格按项目登记的标识定位，不按相似文本猜测。

        Args:
            target: Skill 中的逻辑目标。
            required: 目标缺失时是否中止依赖它的操作。

        Returns:
            唯一控件，允许缺失且不存在时返回 None。

        Raises:
            PreconditionNotMet: 目标有歧义、缺失或边界不明。
        """
        spec = self.config["targets"][target]
        key, value = ("resource-id", spec["id"]) if "id" in spec else ("content-desc", spec["description"])
        matches = [n for n in self.nodes if n.get("package") == self.config["package"] and n.get(key) == value]
        if len(matches) > 1:
            raise PreconditionNotMet(f"{target} 匹配多个控件")
        if not matches:
            if required:
                raise PreconditionNotMet(f"未找到 {target}")
            return None
        bounds(matches[0])
        return matches[0]

    def require_screen(self) -> None:
        """确认本次绑定页面仍在前台，拒绝把跳转或空树视为目标消失。"""
        if not self.nodes or self.nodes[0].get("package") != self.config["package"]:
            raise PreconditionNotMet("无法确认仍在受测应用")
        self.find(self.config["screen"])

    def visible(self, target: str) -> bool | None:
        """读取目标可见性，需要容器时额外确认父子关系。

        Args:
            target: 要读取的逻辑目标。

        Returns:
            目标可见性，定位有歧义或容器缺失时返回 None。
        """
        try:
            node = self.find(target, required=False)
            container = self.config["targets"][target].get("container")
            if container:
                parent = self.find(container)
                if node is not None and node not in parent.iter():
                    return None
            return node is not None
        except PreconditionNotMet:
            return None

    def outside_point(self, target: str) -> list[int]:
        """在管理员绑定的空白区域内选取弹层外、不覆盖其他交互控件的点。

        Args:
            target: 弹层目标。

        Returns:
            空白处的点击坐标。

        Raises:
            PreconditionNotMet: 无法证明候选点安全。
        """
        dialog = bounds(self.find(target))
        blank = self.find(self.config["targets"][target]["outside"])
        area = bounds(blank)
        left, top, right, bottom = area
        regions = [(left, top, right, min(bottom, dialog[1])), (left, max(top, dialog[3]), right, bottom),
                   (left, top, min(right, dialog[0]), bottom), (max(left, dialog[2]), top, right, bottom)]
        for rect in regions:
            if rect[2] - rect[0] < 4 or rect[3] - rect[1] < 4:
                continue
            point = center(rect)
            if not any(n is not blank and n.get("clickable") == "true" and contains(bounds(n), *point)
                       and blank not in n.iter() for n in self.nodes):
                return point
        raise PreconditionNotMet("未找到已授权的弹层外安全空白区域")
