"""任务的仓库权限查询与权限解析批次读写。"""

import json
import sqlite3
from collections.abc import Mapping
from typing import NotRequired, TypedDict

from ..workers.runtime import WorkerPermission
from .delivery_dao import DeliveryDAO


class PermissionView(WorkerPermission):
    """数据库保存的权限附带修订号，按当前配置重算的视图不含修订号。"""

    revision: NotRequired[int]


class PermissionBatch(TypedDict):
    """已保存的权限解析批次。上下文与配置保持数据库中的 JSON 文本格式。"""

    id: str
    task_id: str
    run_id: str
    cursor: int
    context: str
    configs: str
    state: str
    native_session: str | None
    native_turn: str | None
    result: str | None
    question_id: str | None
    error: str | None


class PermissionDAO:
    @staticmethod
    def get_by_repository(db: sqlite3.Connection, task_id: str, repo_id: str) -> sqlite3.Row | None:
        return db.execute(
            "SELECT * FROM repository_permissions WHERE task_id=? AND repo_id=?", (task_id, repo_id)
        ).fetchone()

    @staticmethod
    def list_by_task(db: sqlite3.Connection, task_id: str) -> list[PermissionView]:
        """读取持久化权限，保留版本用于历史核对。

        Args:
            db: 当前事务。
            task_id: 任务编号。

        Returns:
            按仓库编号排序的权限记录，尚未按当前配置复核。
        """
        rows = db.execute(
            """SELECT repo_id AS repositoryId,read_effect AS read,write_effect AS write,revision
                           FROM repository_permissions WHERE task_id=? ORDER BY repo_id""",
            (task_id,),
        )
        return [PermissionView(**dict(row)) for row in rows]

    @staticmethod
    def has_recoverable_batch(db: sqlite3.Connection, task_id: str) -> bool:
        """检查未知权限批次能否发起只读核对。

        Args:
            db: 当前事务。
            task_id: 任务编号。

        Returns:
            保存了对应会话的原生回合或本地完成回执时为 True。
        """
        batch = PermissionDAO.get_uncertain_batch(db, task_id)
        if not batch or not batch["native_session"]:
            return False
        if batch["native_turn"]:
            return True
        return (
            DeliveryDAO.get_completed(db, task_id, batch["run_id"], batch["native_session"], None, batch["id"])
            is not None
        )

    @staticmethod
    def get_applied_question(db: sqlite3.Connection, task_id: str, question_id: str | None) -> sqlite3.Row | None:
        """查找已应用权限批次产生的澄清问题。

        Args:
            db: 当前事务。
            task_id: 任务编号。
            question_id: 答复关联的问题编号，没有原问题时为空。

        Returns:
            原始运行标识与问题正文，未关联到已应用批次时为 None。
        """
        return db.execute(
            """SELECT b.run_id,m.text FROM permission_batches b JOIN messages m
                           ON b.question_id=m.id WHERE b.task_id=? AND b.question_id=? AND b.state='applied'""",
            (task_id, question_id),
        ).fetchone()

    @staticmethod
    def has_unresolved_batches(db: sqlite3.Connection, task_id: str) -> bool:
        """检查当前任务是否仍有未决权限解析。

        Args:
            db: 当前事务。
            task_id: 任务编号。

        Returns:
            有运行中或结果未知的批次时为 True。
        """
        row = db.execute(
            """SELECT 1 FROM permission_batches WHERE task_id=?
                          AND state IN ('running','uncertain') LIMIT 1""",
            (task_id,),
        ).fetchone()
        return row is not None

    @staticmethod
    def get_retry_snapshot(db: sqlite3.Connection, task_id: str) -> dict[str, list[dict[str, object]]]:
        """按稳定顺序保存完整权限记录，用于前后比较重试依据。

        Args:
            db: 当前事务。
            task_id: 任务编号。

        Returns:
            解析进度、逐仓库权限和全部解析批次，保留数据库原始字段。
        """
        return {
            "permission_progress": [
                dict(row)
                for row in db.execute("SELECT * FROM permission_progress WHERE task_id=? ORDER BY rowid", (task_id,))
            ],
            "repository_permissions": [
                dict(row)
                for row in db.execute("SELECT * FROM repository_permissions WHERE task_id=? ORDER BY rowid", (task_id,))
            ],
            "permission_batches": [
                dict(row)
                for row in db.execute("SELECT * FROM permission_batches WHERE task_id=? ORDER BY rowid", (task_id,))
            ],
        }

    @staticmethod
    def get_uncertain_batch(db: sqlite3.Connection, task_id: str) -> sqlite3.Row | None:
        return db.execute(
            "SELECT * FROM permission_batches WHERE task_id=? AND state='uncertain'", (task_id,)
        ).fetchone()

    @staticmethod
    def get_batch(db: sqlite3.Connection, batch_id: str) -> sqlite3.Row | None:
        return db.execute("SELECT * FROM permission_batches WHERE id=?", (batch_id,)).fetchone()

    @staticmethod
    def save_batch_session(db: sqlite3.Connection, batch_id: str, session_id: str, turn_id: str | None) -> None:
        db.execute(
            "UPDATE permission_batches SET native_session=?,native_turn=COALESCE(?,native_turn) WHERE id=?",
            (session_id, turn_id, batch_id),
        )

    @staticmethod
    def record_batch_error(db: sqlite3.Connection, batch_id: str, state: str, error: str) -> None:
        db.execute("UPDATE permission_batches SET state=?,error=? WHERE id=?", (state, error, batch_id))

    @staticmethod
    def get_progress(db: sqlite3.Connection, task_id: str) -> int:
        """读取已处理的权限指令位置。

        Args:
            db: 当前事务的连接。
            task_id: 任务 ID。

        Returns:
            权限游标，尚未处理时为 0。
        """
        row = db.execute("SELECT cursor FROM permission_progress WHERE task_id=?", (task_id,)).fetchone()
        return row["cursor"] if row else 0

    @staticmethod
    def get_question(db: sqlite3.Connection, task_id: str, question_id: str) -> sqlite3.Row | None:
        """按任务和问题查找权限批次关联的消息。

        Args:
            db: 当前事务的连接。
            task_id: 任务 ID。
            question_id: 问题消息 ID。

        Returns:
            问题原文记录，没有关联消息时为 None。
        """
        return db.execute(
            """SELECT m.text FROM permission_batches b JOIN messages m
                          ON b.question_id=m.id WHERE b.task_id=? AND b.question_id=?""",
            (task_id, question_id),
        ).fetchone()

    @staticmethod
    def create_batch(
        db: sqlite3.Connection,
        batch_id: str,
        task_id: str,
        run_id: str,
        cursor: int,
        context: Mapping[str, object],
        configs: dict[str, str],
    ) -> PermissionBatch:
        """保存待解析的指令及对应的仓库配置。

        Args:
            db: 当前事务的连接。
            batch_id: 权限解析批次 ID。
            task_id: 任务 ID。
            run_id: 本次运行 ID。
            cursor: 本批次最后一条指令的游标。
            context: 本批次的完整指令上下文。
            configs: 按仓库 ID 索引的配置标识。

        Returns:
            新建的权限解析批次。
        """
        db.execute(
            """INSERT INTO permission_batches(id,task_id,run_id,cursor,context,configs,state)
                   VALUES (?,?,?,?,?,?,'running')""",
            (batch_id, task_id, run_id, cursor, json.dumps(context, ensure_ascii=False), json.dumps(configs)),
        )
        return PermissionBatch(**dict(PermissionDAO.get_batch(db, batch_id)))

    @staticmethod
    def apply_batch(db: sqlite3.Connection, batch: sqlite3.Row, result: Mapping[str, object]) -> None:
        """保存解析结果并推进权限游标，旧批次不能使游标回退。

        Args:
            db: 当前事务的连接。
            batch: 已核对任务归属的权限批次。
            result: 通过校验的解析结果。
        """
        db.execute(
            """INSERT INTO permission_progress(task_id,cursor) VALUES (?,?) ON CONFLICT(task_id)
                   DO UPDATE SET cursor=MAX(cursor,excluded.cursor)""",
            (batch["task_id"], batch["cursor"]),
        )
        db.execute(
            "UPDATE permission_batches SET state='applied',result=?,error=NULL WHERE id=?",
            (json.dumps(result, ensure_ascii=False), batch["id"]),
        )

    @staticmethod
    def link_question(db: sqlite3.Connection, batch_id: str, question_id: str) -> None:
        """关联权限批次与澄清问题。

        Args:
            db: 当前事务的连接。
            batch_id: 权限解析批次 ID。
            question_id: 问题消息 ID。
        """
        db.execute("UPDATE permission_batches SET question_id=? WHERE id=?", (question_id, batch_id))

    @staticmethod
    def save_effects(
        db: sqlite3.Connection,
        task_id: str,
        repo_id: str,
        config: str,
        effects: Mapping[str, str],
        revisions: dict[str, int],
    ) -> None:
        """保存仓库权限及读写各自的版本。

        Args:
            db: 当前事务的连接。
            task_id: 任务 ID。
            repo_id: 仓库 ID。
            config: 仓库配置标识。
            effects: 读写权限的生效值。
            revisions: 读写权限对应的指令游标。
        """
        db.execute(
            """INSERT INTO repository_permissions
            (task_id,repo_id,config,read_effect,write_effect,revision,read_revision,write_revision)
            VALUES (?,?,?,?,?,?,?,?)
            ON CONFLICT(task_id,repo_id) DO UPDATE SET config=excluded.config,
            read_effect=excluded.read_effect,write_effect=excluded.write_effect,revision=excluded.revision,
            read_revision=excluded.read_revision,write_revision=excluded.write_revision""",
            (
                task_id,
                repo_id,
                config,
                effects["read"],
                effects["write"],
                max(revisions.values()),
                revisions["read"],
                revisions["write"],
            ),
        )

    @staticmethod
    def has_question(db: sqlite3.Connection, task_id: str, question_id: str) -> bool:
        """检查问题是否来自该任务的权限解析批次。

        Args:
            db: 当前事务的连接。
            task_id: 任务 ID。
            question_id: 问题消息 ID。

        Returns:
            存在关联批次时为 True。
        """
        row = db.execute(
            "SELECT 1 FROM permission_batches WHERE task_id=? AND question_id=?", (task_id, question_id)
        ).fetchone()
        return row is not None
