"""对本次分配的前台应用执行基本操作。"""

import base64

from ._rpc import request


def screenshot() -> bytes:
    """返回未缩放的 PNG。"""
    return base64.b64decode(str(request("screenshot")), validate=True)


def ui_tree() -> str:
    """获取当前界面 XML。"""
    return str(request("ui_tree"))


def tap(x: int, y: int) -> None:
    """按屏幕像素坐标点击。"""
    request("tap", x, y)


def swipe(x1: int, y1: int, x2: int, y2: int) -> None:
    """使用屏幕像素坐标滑动。"""
    request("swipe", x1, y1, x2, y2)


def type_text(text: str) -> None:
    """向已聚焦的非密码输入框键入公开短语，不发送回车。输入内容会留档。"""
    request("type_text", text)


def back() -> None:
    """在当前应用请求返回。"""
    request("back")
