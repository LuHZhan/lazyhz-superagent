"""将已读取的任务材料转换为 Codex App Server 的多模态输入。"""

import base64

from ..errors import BackendError
from .runtime import WorkerInput


def image_inputs(task: WorkerInput) -> list[dict[str, str]]:
    """为当前回合构造内嵌图片，避免向模型传递下载地址和凭据。

    Args:
        task: 已读取图片的任务输入。

    Returns:
        按输入顺序编码的图片列表。

    Raises:
        BackendError: 图片数量、格式或大小不符合限制。
    """
    images = task.get("inputImages", [])
    if not isinstance(images, list) or len(images) > 8:
        raise BackendError("图片输入数量无效")
    result, total = [], 0
    for image in images:
        if not isinstance(image, dict):
            raise BackendError("图片输入格式无效")
        mime, data = image.get("mimeType"), image.get("data")
        if (
            mime not in {"image/png", "image/jpeg", "image/gif", "image/webp"}
            or not isinstance(data, bytes)
            or not data
        ):
            raise BackendError("图片输入类型无效")
        total += len(data)
        if len(data) > 8 * 1024 * 1024 or total > 32 * 1024 * 1024:
            raise BackendError("图片输入超出大小限制")
        result.append({"type": "image", "url": f"data:{mime};base64," + base64.b64encode(data).decode("ascii")})
    return result
