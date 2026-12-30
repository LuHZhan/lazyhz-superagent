"""任务附件的存储、合并和按任务范围读取。"""

import sqlite3
import uuid
from typing import Literal

AttachmentKind = Literal["image", "file"]
AttachmentResult = Literal["ready", "unsupported", "failed"]


class AttachmentDAO:
    @staticmethod
    def list_sizes(db: sqlite3.Connection, task_id: str) -> list[sqlite3.Row]:
        """读取附件去重键和大小，排除超限提示。

        Args:
            db: 当前事务的连接。
            task_id: 任务 ID。

        Returns:
            用于计算本地上传配额的记录。
        """
        return db.execute(
            "SELECT reference_key,length(content) AS size FROM task_attachments WHERE task_id=? "
            "AND reference_key!='overflow'",
            (task_id,),
        ).fetchall()

    @staticmethod
    def insert_upload(
        db: sqlite3.Connection, task_id: str, *, key: str, reference: str, name: str, mime: str, content: bytes
    ) -> None:
        """保存已经校验的本地图片。

        Args:
            db: 当前事务的连接。
            task_id: 任务 ID。
            key: 附件去重键。
            reference: 序列化的附件引用。
            name: 图片文件名。
            mime: 附件 MIME 类型。
            content: 附件内容。
        """
        db.execute(
            """INSERT INTO task_attachments(id,task_id,source_instance,reference_key,reference,name,kind,
                   status,mime_type,content) VALUES (?,?,'localhost',?,?,?,'image','ready',?,?)""",
            (str(uuid.uuid4()), task_id, key, reference, name, mime, content),
        )

    @staticmethod
    def list_keys(db: sqlite3.Connection, task_id: str) -> list[str]:
        """读取任务的全部附件去重键，包含超限提示。

        Args:
            db: 当前事务的连接。
            task_id: 任务 ID。

        Returns:
            按附件逐条返回的去重键。
        """
        rows = db.execute("SELECT reference_key FROM task_attachments WHERE task_id=?", (task_id,))
        return [row["reference_key"] for row in rows]

    @staticmethod
    def retry_failed(db: sqlite3.Connection, task_id: str, key: str, reference: str) -> None:
        """仅刷新读取失败的附件引用并重新排队。

        Args:
            db: 当前事务的连接。
            task_id: 任务 ID。
            key: 附件去重键。
            reference: 序列化的附件引用。
        """
        db.execute(
            "UPDATE task_attachments SET status='pending',error=NULL,reference=? WHERE task_id=? "
            "AND reference_key=? AND status='failed'",
            (reference, task_id, key),
        )

    @staticmethod
    def insert_reference(
        db: sqlite3.Connection,
        task_id: str,
        instance: str,
        *,
        key: str,
        reference: str,
        name: str,
        kind: AttachmentKind,
        status: Literal["pending", "unsupported"],
        error: str | None = None,
    ) -> None:
        """保存信源附件引用或超限提示。

        Args:
            db: 当前事务的连接。
            task_id: 任务 ID。
            instance: 信源实例标识。
            key: 附件去重键。
            reference: 序列化的附件引用。
            name: 显示名称。
            kind: 附件类型。
            status: 目标状态。
            error: 失败原因。
        """
        db.execute(
            """INSERT INTO task_attachments
                   (id,task_id,source_instance,reference_key,reference,name,kind,status,error)
                   VALUES (?,?,?,?,?,?,?,?,?)""",
            (str(uuid.uuid4()), task_id, instance, key, reference, name, kind, status, error),
        )

    @staticmethod
    def merge(db: sqlite3.Connection, draft: str, target: str) -> None:
        """合并草稿附件，保留已有快照并用新引用重试读取失败的附件。

        Args:
            db: 当前事务的连接。
            draft: 待合并的草稿任务 ID。
            target: 目标任务 ID。
        """
        db.execute(
            "UPDATE task_attachments AS current SET status='pending',error=NULL,reference="
            "(SELECT fresh.reference FROM task_attachments fresh WHERE fresh.task_id=? "
            "AND fresh.reference_key=current.reference_key LIMIT 1) "
            "WHERE task_id=? AND status='failed' AND reference_key IN "
            "(SELECT reference_key FROM task_attachments WHERE task_id=?)",
            (draft, target, draft),
        )
        db.execute(
            "DELETE FROM task_attachments WHERE task_id=? AND reference_key IN "
            "(SELECT reference_key FROM task_attachments WHERE task_id=?)",
            (draft, target),
        )
        db.execute("UPDATE task_attachments SET task_id=? WHERE task_id=?", (target, draft))

    @staticmethod
    def list_metadata(db: sqlite3.Connection, task_id: str) -> list[sqlite3.Row]:
        """按入库顺序读取可公开的附件元数据。

        Args:
            db: 当前事务的连接。
            task_id: 任务 ID。

        Returns:
            不含来源地址和附件内容的记录。
        """
        return db.execute(
            "SELECT id,name,kind,status,mime_type,length(content) AS size,error "
            "FROM task_attachments WHERE task_id=? ORDER BY rowid",
            (task_id,),
        ).fetchall()

    @staticmethod
    def list_pending(db: sqlite3.Connection, task_id: str) -> list[sqlite3.Row]:
        """查询等待读取的信源附件。

        Args:
            db: 当前事务的连接。
            task_id: 任务 ID。

        Returns:
            待处理的附件及信源引用。
        """
        return db.execute(
            """SELECT id,source_instance,reference,kind FROM task_attachments
                          WHERE task_id=? AND status='pending'""",
            (task_id,),
        ).fetchall()

    @staticmethod
    def get_total_size(db: sqlite3.Connection, task_id: str) -> int:
        """统计任务已保存的附件内容大小。

        Args:
            db: 当前事务的连接。
            task_id: 任务 ID。

        Returns:
            已保存的总字节数。
        """
        return db.execute(
            "SELECT COALESCE(sum(length(content)),0) FROM task_attachments WHERE task_id=?", (task_id,)
        ).fetchone()[0]

    @staticmethod
    def count_earlier(db: sqlite3.Connection, task_id: str, attachment_id: str) -> int:
        """统计同任务中排在指定附件之前的记录数。

        Args:
            db: 当前事务的连接。
            task_id: 任务 ID。
            attachment_id: 附件 ID。

        Returns:
            更早入库的附件数量。
        """
        return db.execute(
            "SELECT count(*) FROM task_attachments WHERE task_id=? AND rowid < "
            "(SELECT rowid FROM task_attachments WHERE id=?)",
            (task_id, attachment_id),
        ).fetchone()[0]

    @staticmethod
    def finish_pending(
        db: sqlite3.Connection,
        task_id: str,
        attachment_id: str,
        *,
        status: AttachmentResult,
        mime: str | None,
        content: bytes | None,
        error: str | None,
    ) -> None:
        """仅在附件仍待处理时写入远端读取结果。

        Args:
            db: 当前事务的连接。
            task_id: 任务 ID。
            attachment_id: 附件 ID。
            status: 目标状态。
            mime: 附件 MIME 类型。
            content: 附件内容。
            error: 失败原因。
        """
        db.execute(
            "UPDATE task_attachments SET status=?,mime_type=?,content=?,error=? "
            "WHERE task_id=? AND id=? AND status='pending'",
            (status, mime, content, error, task_id, attachment_id),
        )

    @staticmethod
    def list_images(db: sqlite3.Connection, task_id: str) -> list[sqlite3.Row]:
        """按入库顺序读取已就绪的图片。

        Args:
            db: 当前事务的连接。
            task_id: 任务 ID。

        Returns:
            交给 Worker 的图片记录。
        """
        return db.execute(
            """SELECT id,mime_type,content FROM task_attachments
                          WHERE task_id=? AND status='ready' AND kind='image' ORDER BY rowid""",
            (task_id,),
        ).fetchall()

    @staticmethod
    def get_content(db: sqlite3.Connection, task_id: str, attachment_id: str) -> tuple[str, bytes] | None:
        """按任务范围读取已就绪的附件。

        Args:
            db: 当前事务的连接。
            task_id: 任务 ID。
            attachment_id: 附件 ID。

        Returns:
            附件类型和字节内容，未就绪或不属于该任务时为 None。
        """
        row = db.execute(
            "SELECT mime_type,content FROM task_attachments WHERE task_id=? AND id=? AND status='ready'",
            (task_id, attachment_id),
        ).fetchone()
        return (row["mime_type"], row["content"]) if row else None
