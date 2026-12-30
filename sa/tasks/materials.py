"""任务材料的持久化与访问边界；远端读取由信源适配器提供。"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
from collections.abc import Callable
from typing import TYPE_CHECKING

from ..db.attachment_dao import AttachmentDAO, AttachmentKind, AttachmentResult
from ..errors import BackendError
from ..workers.runtime import AttachmentMetadata, InputImage

if TYPE_CHECKING:
    import sqlite3

    from ..db.store import Store


MAX_ATTACHMENTS = 8
MAX_ATTACHMENT_BYTES = 8 * 1024 * 1024
MAX_TASK_BYTES = 32 * 1024 * 1024
IMAGE_TYPES = frozenset({"image/png", "image/jpeg", "image/gif", "image/webp"})
# 每个文件独立进行 Base64 编码，填充字符需要额外的请求空间。
MAX_UPLOAD_BODY = 4 * ((MAX_TASK_BYTES + 2) // 3) + 100_000
LocalImage = tuple[str, str, bytes]


def raster_mime(data: bytes) -> str | None:
    """从内容识别允许上传的图片格式。

    Args:
        data: 解码后的文件内容。

    Returns:
        受支持的 MIME 类型，无法识别时为 None。
    """
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def decode_local_images(value: object) -> list[LocalImage]:
    """校验工作台上传的图片，限制数量、单张大小和总字节数。

    Args:
        value: 浏览器提交的图片列表，每项包含文件名和 Base64 内容。

    Returns:
        按提交顺序排列的文件名、MIME 类型和原始字节。

    Raises:
        ValueError: 格式无效、内容不支持或超过配额。
    """
    if not isinstance(value, list) or len(value) > MAX_ATTACHMENTS:
        raise ValueError("每次最多上传 8 张图片")
    uploads = []
    total = 0
    for image in value:
        if not isinstance(image, dict):
            raise ValueError("图片格式无效")  # noqa: TRY004 - sa/web.py 捕获 ValueError 返回 HTTP 400
        name, encoded = image.get("name"), image.get("data")
        if not isinstance(name, str) or not isinstance(encoded, str) or not encoded:
            raise ValueError("图片需要文件名和 Base64 内容")
        if len(encoded) > 4 * ((MAX_ATTACHMENT_BYTES + 2) // 3):
            raise ValueError("每张图片最大 8 MB")
        try:
            data = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError) as error:
            raise ValueError("图片内容无法解码") from error
        mime = raster_mime(data)
        if mime is None:
            raise ValueError("只支持 PNG、JPEG、GIF 或 WebP 图片")
        total += len(data)
        if len(data) > MAX_ATTACHMENT_BYTES or total > MAX_TASK_BYTES:
            raise ValueError("每张图片最大 8 MB，图片合计最大 32 MB")
        name = "".join(char for char in name[:240] if char.isprintable()).strip() or "上传图片"
        uploads.append((name, mime, data))
    return uploads


class AttachmentView(AttachmentMetadata):
    """工作台额外提供本机访问地址，仅就绪材料可用。"""

    url: str | None


class TaskMaterials:
    """只暴露附件 ID 和本地 URL；签名 URL、凭据及字节不进入公开任务快照。"""

    def __init__(self, store: Store) -> None:
        self.store = store
        self.loaders: dict[str, Callable[[dict[str, object]], tuple[str, bytes]]] = {}

    @staticmethod
    def upload_refs(uploads: list[LocalImage]) -> list[dict[str, object]]:
        """为本地图片生成可持久化的引用，避免将文件内容写入指令。

        Args:
            uploads: 已校验的本地图片。

        Returns:
            与上传顺序一致的引用，包含用于去重的内容摘要。
        """
        return [
            {"name": name, "origin": "localhost", "kind": "image", "sha256": hashlib.sha256(content).hexdigest()}
            for name, _, content in uploads
        ]

    @staticmethod
    def add_uploads(
        db: sqlite3.Connection, task_id: str, refs: list[dict[str, object]], uploads: list[LocalImage]
    ) -> list[str]:
        """去重并保存本地图片，已存在的图片不重复占用配额。

        Args:
            db: 当前事务的连接。
            task_id: 任务 ID。
            refs: 与上传图片逐一对应的引用。
            uploads: 已校验的文件名、类型和图片内容。

        Returns:
            本条消息实际引用的附件键，包含已经在任务中保存的图片。

        Raises:
            ValueError: 引用数量不匹配或新增图片会超出任务配额。
        """
        rows = AttachmentDAO.list_sizes(db, task_id)
        keys = {row["reference_key"] for row in rows}
        total = sum(row["size"] or 0 for row in rows)
        linked = []
        for reference, (name, mime, content) in zip(refs, uploads, strict=True):
            ref = json.dumps(reference, ensure_ascii=False, sort_keys=True)
            key = "upload:" + hashlib.sha256(ref.encode()).hexdigest()
            linked.append(key)
            if key in keys:
                continue
            if len(keys) >= MAX_ATTACHMENTS or total + len(content) > MAX_TASK_BYTES:
                raise ValueError("任务材料已达 8 个附件或 32 MB 上限")
            AttachmentDAO.insert_upload(db, task_id, key=key, reference=ref, name=name, mime=mime, content=content)
            keys.add(key)
            total += len(content)
        return linked

    @staticmethod
    def add(db: sqlite3.Connection, task_id: str, instance: str, references: list[dict[str, object]]) -> list[str]:
        """登记信源附件，对重复引用仅重试之前失败的读取。

        Args:
            db: 当前事务的连接。
            task_id: 任务 ID。
            instance: 信源实例标识。
            references: 由已配置信源提供的附件引用。

        Returns:
            这条消息引用的附件键，保留信源顺序。

        Raises:
            TypeError: 附件引用不是对象。
        """
        existing = AttachmentDAO.list_keys(db, task_id)
        count = len(existing)
        keys = set(existing)
        linked = []
        for reference in references:
            # 输入只来自已配置的信源，不接受浏览器指定下载地址。
            if not isinstance(reference, dict):
                raise TypeError("附件引用需要对象")
            serialized = json.dumps(reference, ensure_ascii=False, sort_keys=True)
            identity = [instance, reference.get("issueCode"), reference.get("origin"), reference.get("sourceUrl")]
            if reference.get("origin") == "comment":
                identity.append(reference.get("commentId"))
            key = hashlib.sha256(json.dumps(identity, ensure_ascii=False).encode()).hexdigest()
            if key in keys:
                linked.append(key)
                # 新指令可重试之前未成功的读取；已保存内容保持原快照。
                AttachmentDAO.retry_failed(db, task_id, key, serialized)
                continue
            if count >= MAX_ATTACHMENTS:
                if "overflow" not in keys:
                    AttachmentDAO.insert_reference(
                        db,
                        task_id,
                        instance,
                        key="overflow",
                        reference="{}",
                        name="其余附件",
                        kind="file",
                        status="unsupported",
                        error="单个任务最多自动读取 8 个附件，其余材料尚未读取",
                    )
                linked.append("overflow")
                break
            name = str(reference.get("name") or "附件")[:240]
            kind: AttachmentKind = "image" if reference.get("kind") == "image" else "file"
            AttachmentDAO.insert_reference(
                db,
                task_id,
                instance,
                key=key,
                reference=serialized,
                name=name,
                kind=kind,
                status="pending",
            )
            keys.add(key)
            linked.append(key)
            count += 1
        return linked

    @staticmethod
    def _list_metadata(db: sqlite3.Connection, task_id: str) -> list[AttachmentMetadata]:
        """只选取工作台与 Worker 均可查看的字段，不包含下载地址或二进制内容。

        Args:
            db: 当前事务的连接。
            task_id: 材料所属任务。

        Returns:
            按入库顺序排列的附件摘要。
        """
        return [
            {
                "id": row["id"],
                "name": row["name"],
                "kind": row["kind"],
                "status": row["status"],
                "mimeType": row["mime_type"],
                "size": row["size"],
                "error": row["error"],
            }
            for row in AttachmentDAO.list_metadata(db, task_id)
        ]

    @staticmethod
    def view(db: sqlite3.Connection, task_id: str) -> list[AttachmentView]:
        """组装不含原始地址和文件内容的公开附件列表。

        Args:
            db: 当前事务的连接。
            task_id: 任务 ID。

        Returns:
            附件元数据，就绪的附件带本地访问地址。
        """
        result: list[AttachmentView] = []
        for item in TaskMaterials._list_metadata(db, task_id):
            url = f"/api/tasks/{task_id}/attachments/{item['id']}" if item["status"] == "ready" else None
            result.append({**item, "url": url})
        return result

    def _unsupported_reason(self, task_id: str, row: sqlite3.Row) -> str | None:
        """按入库先后核对自动读取范围，跳过的附件不发起下载。

        Args:
            task_id: 待读取的任务。
            row: 需要判定的附件记录。

        Returns:
            不读取的原因，支持自动读取时为 None。
        """
        if row["kind"] != "image":
            return "当前仅将图片作为 Worker 材料；其他附件尚未读取"
        with self.store.transaction() as db:
            earlier = AttachmentDAO.count_earlier(db, task_id, row["id"])
        if earlier >= MAX_ATTACHMENTS:
            return "单个任务最多自动读取 8 个附件，此材料尚未读取"
        return None

    def _load_image(self, row: sqlite3.Row, total: int) -> tuple[str, bytes]:
        """在事务外调用信源，校验结果后才交给持久化流程。

        Args:
            row: 待处理图片的信源实例与序列化引用。
            total: 任务已保存图片的总字节数。

        Returns:
            已通过格式和配额检查的 MIME 类型及图片内容。

        Raises:
            BackendError: 信源不可用、读取失败或图片不满足限制。
        """
        loader = self.loaders.get(row["source_instance"])
        if loader is None:
            raise BackendError("此附件的信源未配置，尚未读取")
        try:
            mime, content = loader(json.loads(row["reference"]))
        except BackendError:
            raise
        except Exception:
            # 适配器可能抛出带签名地址或凭据的异常。只允许公开的错误进入任务记录。
            raise BackendError("附件读取失败，请检查信源权限或稍后发新指令重试") from None
        if not isinstance(mime, str) or mime not in IMAGE_TYPES or not isinstance(content, bytes) or not content:
            raise BackendError("附件不是当前支持的 PNG、JPEG、GIF 或 WebP 图片")
        if len(content) > MAX_ATTACHMENT_BYTES or total + len(content) > MAX_TASK_BYTES:
            raise BackendError("附件超过读取大小限制，尚未交给 Worker")
        return mime, content

    def prepare(self, task_id: str) -> None:
        """在事务外读取信源图片，按附件分别保存结果和错误。

        Args:
            task_id: 任务 ID。
        """
        with self.store.transaction() as db:
            pending = AttachmentDAO.list_pending(db, task_id)
            total = AttachmentDAO.get_total_size(db, task_id)
        for row in pending:
            mime = content = None
            error = self._unsupported_reason(task_id, row)
            status: AttachmentResult
            if error is not None:
                status = "unsupported"
            else:
                try:
                    mime, content = self._load_image(row, total)
                except BackendError as exc:
                    status, error = "failed", str(exc)
                else:
                    total += len(content)
                    status = "ready"
            with self.store.transaction() as db:
                AttachmentDAO.finish_pending(
                    db,
                    task_id,
                    row["id"],
                    status=status,
                    mime=mime,
                    content=content,
                    error=error,
                )

    def worker_input(self, task_id: str) -> tuple[list[AttachmentMetadata], list[InputImage]]:
        """为 Worker 组装材料清单与已就绪图片。

        Args:
            task_id: 任务 ID。

        Returns:
            不含本地 URL 的清单和图片数据列表。
        """
        with self.store.transaction() as db:
            manifest = self._list_metadata(db, task_id)
            images: list[InputImage] = [
                {"id": row["id"], "mimeType": row["mime_type"], "data": row["content"]}
                for row in AttachmentDAO.list_images(db, task_id)
            ]
        return manifest, images

    def read(self, task_id: str, attachment_id: str) -> tuple[str, bytes] | None:
        """仅返回该任务已就绪的附件。

        Args:
            task_id: 任务 ID。
            attachment_id: 附件 ID。

        Returns:
            MIME 类型和字节内容，附件不可用时为 None。
        """
        with self.store.transaction() as db:
            return AttachmentDAO.get_content(db, task_id, attachment_id)
