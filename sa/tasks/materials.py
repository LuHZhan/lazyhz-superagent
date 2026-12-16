"""任务材料的持久化与访问边界；远端读取由信源适配器提供。"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Callable
from typing import TYPE_CHECKING

from ..errors import BackendError

if TYPE_CHECKING:
    import sqlite3

    from ..db.store import Store


MAX_ATTACHMENTS = 8
MAX_ATTACHMENT_BYTES = 8 * 1024 * 1024
MAX_TASK_BYTES = 32 * 1024 * 1024
IMAGE_TYPES = frozenset({"image/png", "image/jpeg", "image/gif", "image/webp"})
SCHEMA = """
CREATE TABLE IF NOT EXISTS task_attachments (
    id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id),
    source_instance TEXT NOT NULL, reference_key TEXT NOT NULL, reference TEXT NOT NULL,
    name TEXT NOT NULL, kind TEXT NOT NULL, status TEXT NOT NULL,
    mime_type TEXT, content BLOB, error TEXT
);
CREATE INDEX IF NOT EXISTS attachments_by_task ON task_attachments(task_id);
"""


class TaskMaterials:
    """只暴露附件 ID 和本地 URL；签名 URL、凭据及字节不进入公开任务快照。"""

    def __init__(self, store: Store):
        self.store = store
        self.loaders: dict[str, Callable[[dict], tuple[str, bytes]]] = {}

    @staticmethod
    def add(db: sqlite3.Connection, task_id: str, instance: str, references: list[dict]) -> None:
        count = db.execute("SELECT count(*) FROM task_attachments WHERE task_id=?", (task_id,)).fetchone()[0]
        for reference in references:
            # 输入只来自已配置的信源，不接受浏览器指定下载地址。
            if not isinstance(reference, dict):
                raise TypeError("附件引用需要对象")
            serialized = json.dumps(reference, ensure_ascii=False, sort_keys=True)
            identity = [instance, reference.get("issueCode"), reference.get("origin"), reference.get("sourceUrl")]
            if reference.get("origin") == "comment":
                identity.append(reference.get("commentId"))
            key = hashlib.sha256(json.dumps(identity, ensure_ascii=False).encode()).hexdigest()
            if db.execute("SELECT 1 FROM task_attachments WHERE task_id=? AND reference_key=?", (task_id, key)).fetchone():
                # 新指令可重试之前未成功的读取；已保存内容保持原快照。
                db.execute("UPDATE task_attachments SET status='pending',error=NULL,reference=? WHERE task_id=? "
                           "AND reference_key=? AND status='failed'", (serialized, task_id, key))
                continue
            if count >= MAX_ATTACHMENTS:
                if not db.execute("SELECT 1 FROM task_attachments WHERE task_id=? AND reference_key='overflow'", (task_id,)).fetchone():
                    db.execute("INSERT INTO task_attachments(id,task_id,source_instance,reference_key,reference,name,kind,status,error) "
                               "VALUES (?,?,?,?,?,?,?,?,?)", (str(uuid.uuid4()), task_id, instance, "overflow", "{}",
                               "其余附件", "file", "unsupported", "单个任务最多自动读取 8 个附件，其余材料尚未读取"))
                break
            name = str(reference.get("name") or "附件")[:240]
            kind = "image" if reference.get("kind") == "image" else "file"
            db.execute("INSERT INTO task_attachments(id,task_id,source_instance,reference_key,reference,name,kind,status) "
                       "VALUES (?,?,?,?,?,?,?,?)", (str(uuid.uuid4()), task_id, instance, key, serialized, name, kind, "pending"))
            count += 1

    @staticmethod
    def merge(db: sqlite3.Connection, draft: str, target: str) -> None:
        db.execute("UPDATE task_attachments AS current SET status='pending',error=NULL,reference="
                   "(SELECT fresh.reference FROM task_attachments fresh WHERE fresh.task_id=? "
                   "AND fresh.reference_key=current.reference_key LIMIT 1) "
                   "WHERE task_id=? AND status='failed' AND reference_key IN "
                   "(SELECT reference_key FROM task_attachments WHERE task_id=?)", (draft, target, draft))
        db.execute("DELETE FROM task_attachments WHERE task_id=? AND reference_key IN "
                   "(SELECT reference_key FROM task_attachments WHERE task_id=?)", (draft, target))
        db.execute("UPDATE task_attachments SET task_id=? WHERE task_id=?", (target, draft))

    @staticmethod
    def view(db: sqlite3.Connection, task_id: str) -> list[dict]:
        rows = db.execute("SELECT id,name,kind,status,mime_type,length(content) AS size,error "
                          "FROM task_attachments WHERE task_id=? ORDER BY rowid", (task_id,))
        return [{"id": row["id"], "name": row["name"], "kind": row["kind"], "status": row["status"],
                 "mimeType": row["mime_type"], "size": row["size"], "error": row["error"],
                 "url": f"/api/tasks/{task_id}/attachments/{row['id']}" if row["status"] == "ready" else None}
                for row in rows]

    def prepare(self, task_id: str) -> None:
        """Worker 启动前读取有限材料；网络操作不持有业务事务。"""
        with self.store.transaction() as db:
            pending = [dict(row) for row in db.execute(
                "SELECT id,source_instance,reference,kind FROM task_attachments WHERE task_id=? AND status='pending'",
                (task_id,))]
            total = db.execute("SELECT COALESCE(sum(length(content)),0) FROM task_attachments WHERE task_id=?",
                               (task_id,)).fetchone()[0]
        for row in pending:
            content, mime, error, status = None, None, None, "failed"
            loader = self.loaders.get(row["source_instance"])
            try:
                if row["kind"] != "image":
                    status = "unsupported"
                    raise BackendError("当前仅将图片作为 Worker 材料；其他附件尚未读取")
                with self.store.transaction() as db:
                    earlier = db.execute("SELECT count(*) FROM task_attachments WHERE task_id=? AND rowid < "
                                         "(SELECT rowid FROM task_attachments WHERE id=?)", (task_id, row["id"])).fetchone()[0]
                if earlier >= MAX_ATTACHMENTS:
                    status = "unsupported"
                    raise BackendError("单个任务最多自动读取 8 个附件，此材料尚未读取")
                if loader is None:
                    raise BackendError("此附件的信源未配置，尚未读取")
                mime, content = loader(json.loads(row["reference"]))
                if mime not in IMAGE_TYPES or not isinstance(content, bytes) or not content:
                    raise BackendError("附件不是当前支持的 PNG、JPEG、GIF 或 WebP 图片")
                if len(content) > MAX_ATTACHMENT_BYTES or total + len(content) > MAX_TASK_BYTES:
                    raise BackendError("附件超过读取大小限制，尚未交给 Worker")
                total += len(content)
                status = "ready"
            except BackendError as exc:
                error, content, mime = str(exc), None, None
            except Exception:
                # 远端错误正文可能带签名地址或凭据，不直接入库/回传。
                error, content, mime = "附件读取失败，请检查信源权限或稍后发新指令重试", None, None
            with self.store.transaction() as db:
                db.execute("UPDATE task_attachments SET status=?,mime_type=?,content=?,error=? "
                           "WHERE task_id=? AND id=? AND status='pending'", (status, mime, content, error, task_id, row["id"]))

    def worker_input(self, task_id: str) -> tuple[list[dict], list[dict]]:
        with self.store.transaction() as db:
            manifest = [{key: value for key, value in item.items() if key != "url"}
                        for item in self.view(db, task_id)]
            images = [{"id": row["id"], "mimeType": row["mime_type"], "data": row["content"]}
                      for row in db.execute("SELECT id,mime_type,content FROM task_attachments "
                                            "WHERE task_id=? AND status='ready' AND kind='image' ORDER BY rowid", (task_id,))]
        return manifest, images

    def read(self, task_id: str, attachment_id: str) -> tuple[str, bytes] | None:
        with self.store.transaction() as db:
            row = db.execute("SELECT mime_type,content FROM task_attachments WHERE task_id=? AND id=? AND status='ready'",
                             (task_id, attachment_id)).fetchone()
            return (row["mime_type"], row["content"]) if row else None
