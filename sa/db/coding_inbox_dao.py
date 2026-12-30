"""CODING 缺陷收件箱、指令草稿和受理关联的读写。"""

import json
import sqlite3
from dataclasses import asdict
from typing import TYPE_CHECKING

from ..sources.trigger import Trigger

if TYPE_CHECKING:
    from ..sources.coding.inbox import Defect


class CodingInboxDAO:
    @staticmethod
    def sync_defects(db: sqlite3.Connection, instance: str, defects: list["Defect"]) -> None:
        """刷新信源的可见缺陷，保留历史草稿。

        Args:
            db: 当前事务的连接。
            instance: 信源实例标识。
            defects: 本次同步的完整缺陷列表。
        """
        db.execute("UPDATE coding_inbox SET visible=0 WHERE source_instance=?", (instance,))
        db.executemany(
            """INSERT INTO coding_inbox(source_instance,issue,data,visible)
                          VALUES (?,?,?,1) ON CONFLICT(source_instance,issue)
                          DO UPDATE SET data=excluded.data,visible=1""",
            [(instance, row["issue"], json.dumps(row, ensure_ascii=False)) for row in defects],
        )

    @staticmethod
    def save_suggestion(db: sqlite3.Connection, trigger: Trigger, created: float) -> None:
        """仅用较新的不同评论更新可见缺陷的指令草稿。

        Args:
            db: 当前事务的连接。
            trigger: 本人评论生成的指令事件。
            created: 评论创建时间戳。
        """
        db.execute(
            """UPDATE coding_inbox SET draft=?,draft_at=?,draft_id=?
                      WHERE source_instance=? AND issue=? AND visible=1
                      AND (draft_at IS NULL OR draft_at < ?)
                      AND (draft_id IS NULL OR draft_id != ?)""",
            (
                json.dumps(asdict(trigger), ensure_ascii=False),
                created,
                trigger.event_id,
                trigger.source_instance,
                trigger.issue,
                created,
                trigger.event_id,
            ),
        )

    @staticmethod
    def list_visible(
        db: sqlite3.Connection, instance: str, issue: str | None, approval_prefix: str
    ) -> list[sqlite3.Row]:
        """读取范围内可见的缺陷，优先匹配工作台批准事件。

        Args:
            db: 当前事务的连接。
            instance: 信源实例标识。
            issue: 指定工单编号，传入 None 时读取全部。
            approval_prefix: 工作台批准事件 ID 的前缀。

        Returns:
            缺陷、草稿及关联任务记录。
        """
        return db.execute(
            """SELECT c.data,c.draft,c.draft_id,i.closed,
                       COALESCE(e.task_id, (
                           SELECT t.id FROM tasks t WHERE t.source='coding'
                           AND t.source_instance=c.source_instance AND t.issue=c.issue
                           AND t.stage!='skipped' ORDER BY t.rowid DESC LIMIT 1
                       )) AS task_id
                       FROM coding_inbox c JOIN issues i USING(source_instance,issue)
                       LEFT JOIN events e ON e.source_instance=c.source_instance
                       AND e.event_id=? || c.issue
                       WHERE c.source_instance=? AND c.visible=1 AND i.in_scope=1
                       AND (? IS NULL OR c.issue=?)
                       ORDER BY length(c.issue) DESC,c.issue DESC""",
            (approval_prefix, instance, issue, issue),
        ).fetchall()

    @staticmethod
    def get_draft(db: sqlite3.Connection, instance: str, issue: str) -> sqlite3.Row | None:
        """读取可见缺陷的当前草稿。

        Args:
            db: 当前事务的连接。
            instance: 信源实例标识。
            issue: 工单编号。

        Returns:
            草稿及其版本标识，缺陷不可见时为 None。
        """
        return db.execute(
            """SELECT draft,draft_id FROM coding_inbox
                            WHERE source_instance=? AND issue=? AND visible=1""",
            (instance, issue),
        ).fetchone()
