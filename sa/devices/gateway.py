"""宿主验证每条请求，容器无法指定设备、ADB 命令或证据路径。"""

import base64
import re
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Protocol

ACTIONS = {"tap": 2, "swipe": 4, "back": 0, "type_text": 1, "screenshot": 0, "ui_tree": 0}
OBSERVE = frozenset({"screenshot", "ui_tree"})
Save = Callable[[str, bytes, str], str]


def input_text(value: object) -> str:
    """仅支持公开的英文短语和数字。禁止控制字符、转义及命令分隔符。"""
    if not isinstance(value, str) or len(value) > 64 or not re.fullmatch(r"[a-zA-Z0-9]+(?: [a-zA-Z0-9]+)*", value):
        raise ValueError("文本只接受 1 至 64 个英文字母、数字和单词间空格")
    return value


def _check_field(xml: str, package: str) -> None:
    """输入前重新确认唯一焦点属于受测应用可用的非密码文本框。"""
    focus = ET.fromstring(xml).findall(".//node[@focused='true']")
    expected = {"package": package, "class": "android.widget.EditText", "enabled": "true", "password": "false"}
    if len(focus) != 1 or any(focus[0].get(key) != val for key, val in expected.items()):
        raise ValueError("需要受测应用内唯一聚焦的非密码输入框")


def _hierarchy(raw: str) -> str:
    """uiautomator 可能把导出状态写在 XML 之后。只交付完整且可解析的界面树。"""
    start = raw.find("<hierarchy")
    end = raw.rfind("</hierarchy>")
    if start < 0:
        raise ValueError("设备界面树缺少根节点")
    xml = raw[start : end + len("</hierarchy>")] if end >= start else raw[start:].strip()
    try:
        root = ET.fromstring(xml)
    except ET.ParseError as exc:
        raise ValueError("设备界面树不完整或格式错误") from exc
    if root.tag != "hierarchy":
        raise ValueError("设备界面树根节点无效")
    return xml


class DeviceClient(Protocol):
    """只接受已绑定的设备客户端。"""

    def call(self, name: str, args: dict[str, object], *, timeout: float = 20) -> str | bytes | bool: ...


@dataclass
class DeviceGateway:
    """将观察、手势及原始回执保存在宿主。每次调用均重新授权。"""

    device: DeviceClient
    package: str
    allowed: frozenset[str]
    authorize: Callable[[], None]
    save: Save
    events: list[dict[str, object]] = field(default_factory=list)
    size: int = 0

    def dispatch(self, method: str, args: list[object]) -> str | None:
        """按冻结的最小设备动作集合分派，不接收脚本传入的凭证。"""
        if method not in self.allowed or method not in ACTIONS or len(args) != ACTIONS[method]:
            raise ValueError("设备动作未授权或参数个数无效")
        if method == "type_text":
            text = input_text(args[0])
            tree = self.dispatch("ui_tree", [])
            _check_field(tree or "", self.package)
        elif any(type(n) is not int or n < 0 or n > 16384 for n in args):
            raise ValueError("设备坐标需要有效整数")
        if len(self.events) >= 80 or self.size >= 64 * 1024 * 1024:
            raise ValueError("设备操作或证据超过本次上限")
        self.authorize()
        if method == "back" and self.device.call("vac_back_ready", {"package": self.package}) is not True:
            raise ValueError("返回键需要确认前台应用且键盘已收起")
        stamp = time.time_ns()
        if method in OBSERVE:
            raw = self.device.call("device_" + method, {})
        elif method == "type_text":
            raw = self.device.call("device_type_text", {"text": text})
        else:
            raw = self.device.call("device_action", {"action": method, "coordinates": args})
        if method == "screenshot" and isinstance(raw, bytes):
            data, mime = raw, "image/png"
            value = base64.b64encode(raw).decode("ascii")
        elif isinstance(raw, str) and method != "screenshot":
            if method == "ui_tree":
                raw = _hierarchy(raw)
            data = raw.encode()
            mime = "application/xml" if method == "ui_tree" else "text/plain"
            value = raw if method == "ui_tree" else None
        else:
            raise ValueError("设备回执格式不正确")
        if len(data) > 8388608 or self.size + len(data) > 64 * 1024 * 1024 or (method in OBSERVE and not data):
            raise ValueError("设备观察结果为空或超限")
        self.size += len(data)
        key = self.save(method, data, mime)
        self.events.append({"action": method, "args": args, "ref": key, "time_ns": stamp})
        return value
