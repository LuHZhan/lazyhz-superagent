"""外部工单状态的读写，事务由调用方管理。"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass


@dataclass(frozen=True)
class IssueStatus:
    """信源最近一次同步的处理范围和关闭状态。"""

    in_scope: bool
    closed: bool


class IssueDAO:
    @staticmethod
    def get_status(db: sqlite3.Connection, source_instance: str, issue: str) -> IssueStatus | None:
        """查询指定信源下的工单状态。

        Args:
            db: 当前事务的连接。
            source_instance: 工单所属信源实例。
            issue: 实例内的工单编号。

        Returns:
            最近同步的状态，尚未同步时为 None。
        """
        row = db.execute(
            "SELECT in_scope,closed FROM issues WHERE source_instance=? AND issue=?", (source_instance, issue)
        ).fetchone()
        if row is None:
            return None
        in_scope, closed = row
        return IssueStatus(in_scope=bool(in_scope), closed=bool(closed))

    @staticmethod
    def upsert_status(db: sqlite3.Connection, source_instance: str, issue: str, in_scope: bool, closed: bool) -> None:
        """首次同步时插入工单，后续同步只更新处理范围和关闭状态。

        Args:
            db: 当前事务的连接。
            source_instance: 工单所属信源实例。
            issue: 实例内的工单编号。
            in_scope: 处理人是否在受理范围内。
            closed: 工单是否已关闭。
        """
        db.execute(
            """INSERT INTO issues(source_instance,issue,in_scope,closed) VALUES (?,?,?,?)
                   ON CONFLICT(source_instance,issue) DO UPDATE SET
                   in_scope=excluded.in_scope,closed=excluded.closed""",
            (source_instance, issue, in_scope, closed),
        )

    @staticmethod
    def list_tracked_codes(db: sqlite3.Connection, source_instance: str) -> set[str]:
        """列出仍需回查的 CODING 工单，排除已转出范围的工单。

        Args:
            db: 当前事务的连接。
            source_instance: 本轮同步的信源实例。

        Returns:
            仍有关联任务未完成且未跳过的工单编号集合。
        """
        rows = db.execute(
            """SELECT DISTINCT t.issue FROM tasks t
                          WHERE t.source_instance=? AND t.source='coding' AND t.stage!='skipped'
                          AND t.status!='completed' AND NOT EXISTS (
                              SELECT 1 FROM issues i WHERE i.source_instance=t.source_instance
                              AND i.issue=t.issue AND i.in_scope=0)""",
            (source_instance,),
        )
        return {row["issue"] for row in rows}

    @staticmethod
    def is_visible_in_inbox(db: sqlite3.Connection, source_instance: str, issue: str) -> bool:
        """检查工单在指定信源的收件箱中是否可见。

        Args:
            db: 当前事务的连接。
            source_instance: 收件箱所属信源实例。
            issue: 实例内的工单编号。

        Returns:
            工单存在且标记为可见时为 True。
        """
        row = db.execute(
            "SELECT 1 FROM coding_inbox WHERE source_instance=? AND issue=? AND visible=1", (source_instance, issue)
        ).fetchone()
        return row is not None
