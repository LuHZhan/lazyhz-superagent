"""从 Android UI 树解析当前应用的唯一目标，区分缺失与不可判读。"""

import re
from collections.abc import Sequence
from typing import TypedDict
from xml.etree import ElementTree as ET

from .VaCBindings import DeviceBindings, Target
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


def contains(rect: Sequence[int], x: int, y: int) -> bool:
    """判断坐标是否在半开矩形内。

    Args:
        rect: 授权区域或控件边界。
        x: 横坐标。
        y: 纵坐标。

    Returns:
        点是否落在区域内。
    """
    left, top, right, bottom = rect
    return left <= x < right and top <= y < bottom


class NodePage(TypedDict):
    """设备观察返回的一页节点，节点属性仅包含允许展示的 Android 字段。"""

    total: int
    nodes: list[dict[str, str | int | None]]


class Page:
    """单次 UI 树采集，只在已绑定的包和页面内判定目标状态。"""

    def __init__(self, xml: str, config: DeviceBindings) -> None:
        """解析 ADB 输出，忽略结束标签后的工具提示。

        Args:
            xml: UIAutomator 原始输出。
            config: 本次核验的包名和选择器。

        Raises:
            ValueError: 采集内容损坏。
        """
        self.config = config
        start, end = xml.find("<hierarchy"), xml.rfind("</hierarchy>")
        if start < 0 or end < start:
            raise ValueError("设备界面树不完整")
        self.xml = xml[start : end + len("</hierarchy>")]
        try:
            self.root = ET.fromstring(self.xml)
        except ET.ParseError as error:
            raise ValueError("无法解析设备界面树") from error
        self.nodes = [n for n in self.root.iter("node") if n.get("visible-to-user") != "false"]

    def _candidates(self, spec: Target) -> list[ET.Element]:
        """只按当前应用和一个基础标识匹配，由调用方进一步筛选结构关系。"""
        key = next(k for k in ("id", "description", "text", "description_prefix") if k in spec)
        attribute = {"id": "resource-id", "text": "text"}.get(key, "content-desc")
        identifier = spec[key]
        return [
            node
            for node in self.nodes
            if node.get("package") == self.config["package"]
            and (
                node.get(attribute, "").startswith(identifier)
                if key == "description_prefix"
                else node.get(attribute) == identifier
            )
        ]

    def describe_nodes(self, offset: int) -> NodePage:
        """分页展示受测包内的标识和结构，序号只在这次快照内有效。

        Args:
            offset: 跳过的可展示节点数量。

        Returns:
            节点总数和本页控件，省略密码字段与无标识的中间层。
        """
        fields = ("resource-id", "content-desc", "text", "bounds", "selected", "clickable", "class")
        parents = {child: parent for parent in self.root.iter("node") for child in parent.iterfind("node")}
        indices = {}
        page = []
        for node in self.nodes:
            if node.get("package") != self.config["package"] or node.get("password") == "true":
                continue
            if not any(node.get(k) for k in fields[:3]) and node.get("clickable") != "true":
                continue
            index = len(indices)
            indices[node] = index
            if offset <= index < offset + 80:
                parent = parents.get(node)
                while parent is not None and parent not in indices:
                    parent = parents.get(parent)
                page.append(
                    {
                        "index": index,
                        "parent_index": indices.get(parent),
                        **{key: node.get(key)[:200] for key in fields if node.get(key)},
                    }
                )
        return {"total": len(indices), "nodes": page}

    def find(self, target: str, *, required: bool = True) -> ET.Element | None:
        """严格按绑定的标识定位，不按相似文本猜测。

        Args:
            target: 规则中的逻辑目标。
            required: 目标缺失时是否中止依赖它的操作。

        Returns:
            唯一控件，允许缺失且不存在时返回 None。

        Raises:
            PreconditionNotMet: 目标有歧义、缺失或边界不明。
        """
        spec = self.config["targets"][target]
        matches = self._candidates(spec)
        if "has" in spec:
            children = set(self._candidates(self.config["targets"][spec["has"]]))
            matches = [n for n in matches if any(c is not n and c in children for c in n.iter("node"))]
        if spec.get("container") and self.config.get("dynamic"):
            parent = self.find(spec["container"])
            matches = [node for node in matches if node is not parent and node in parent.iter()]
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
        """在绑定的空白区域内选取弹层外、不覆盖其他交互控件的点。

        Args:
            target: 弹层目标。

        Returns:
            空白处的点击坐标。

        Raises:
            PreconditionNotMet: 无法证明候选点安全。
        """
        return self.safe_point(self.config["targets"][target]["outside"], target)

    def safe_point(self, area: str, exclude: str) -> list[int]:
        """在同一帧的两个矩形差集内取安全点，阻止命中其他交互控件。

        Args:
            area: 可操作的区域。
            exclude: 必须排除的控件。

        Returns:
            经现场核对的点击坐标。
        """
        dialog_left, dialog_top, dialog_right, dialog_bottom = bounds(self.find(exclude))
        blank = self.find(area)
        left, top, right, bottom = bounds(blank)
        # 保持候选位置的顺序，依次尝试弹层上方、下方、左侧和右侧。
        regions = [
            (left, top, right, min(bottom, dialog_top)),
            (left, max(top, dialog_bottom), right, bottom),
            (left, top, min(right, dialog_left), bottom),
            (max(left, dialog_right), top, right, bottom),
        ]
        for region in regions:
            x1, y1, x2, y2 = region
            if x2 - x1 < 4 or y2 - y1 < 4:
                continue
            point = center(region)
            overlaps_control = any(
                node is not blank
                and node.get("clickable") == "true"
                and contains(bounds(node), *point)
                and blank not in node.iter()
                for node in self.nodes
            )
            if not overlaps_control:
                return point
        raise PreconditionNotMet("未找到已授权的弹层外安全空白区域")
