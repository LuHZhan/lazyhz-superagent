"""将已读取的任务材料转换为 Codex App Server 的多模态输入。"""

import base64

from ..errors import BackendError


def image_inputs(task: dict) -> list[dict]:
    """字节仅存在于当前请求内；不传递远端地址或要求模型自行携带凭据下载。"""
    images = task.get("inputImages", [])
    if not isinstance(images, list) or len(images) > 8:
        raise BackendError("图片输入数量无效")
    result, total = [], 0
    for image in images:
        if not isinstance(image, dict):
            raise BackendError("图片输入格式无效")
        mime, data = image.get("mimeType"), image.get("data")
        if mime not in {"image/png", "image/jpeg", "image/gif", "image/webp"} or not isinstance(data, bytes) or not data:
            raise BackendError("图片输入类型无效")
        total += len(data)
        if len(data) > 8 * 1024 * 1024 or total > 32 * 1024 * 1024:
            raise BackendError("图片输入超出大小限制")
        result.append({"type": "image", "url": f"data:{mime};base64," + base64.b64encode(data).decode("ascii")})
    return result
