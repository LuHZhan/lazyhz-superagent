"""投递意图、结构化提议与协议终态的事务读写。"""

import sqlite3
from dataclasses import dataclass
from typing import Literal

from ..errors import BackendError


@dataclass(frozen=True)
class DeliveryKey:
    """同一 run 的权限解析和工作投递具有不同的会话与结果。"""

    task_id: str
    run_id: str
    phase: Literal["work", "permission"]
    session_id: str
    batch_id: str | None


class DeliveryDAO:
    @staticmethod
    def reserve_session(
        db: sqlite3.Connection, worker_type_id: str, session_id: str, task_id: str, worker_id: str, assignment_id: str
    ) -> None:
        """仅允许 session/new 占用全新的 ID，工作、权限和验证会话互不复用。"""
        created = db.execute(
            """INSERT INTO acp_sessions(worker_type_id, session_id, task_id, worker_id, assignment_id)
               VALUES(?,?,?,?,?) ON CONFLICT(worker_type_id,session_id) DO NOTHING""",
            (worker_type_id, session_id, task_id, worker_id, assignment_id),
        )
        if created.rowcount != 1:
            raise BackendError("ACP 新会话标识已被使用，本轮未投递")

    @staticmethod
    def begin(
        db: sqlite3.Connection,
        task_id: str,
        worker_id: str,
        assignment_id: str,
        session_id: str,
        run_id: str | None,
        *,
        worker_type_id: str,
        config_id: str | None,
        permission: bool,
    ) -> DeliveryKey:
        """在实际发送前固定委派和会话，拒绝已失效的投递。"""
        row = db.execute(
            """SELECT t.run_id,t.worker_type_id,t.worker_config_id,e.native_session,
                      b.id AS batch_id,b.native_session AS permission_session
               FROM tasks t JOIN events e ON e.task_id=t.id AND e.run_id=t.run_id
               LEFT JOIN permission_batches b ON b.task_id=t.id AND b.run_id=t.run_id AND b.state='running'
               WHERE t.id=? AND t.worker_id=? AND t.assignment_id=? AND t.status='running'
                 AND t.worker_type_id=? AND t.worker_config_id=?
                 AND t.hold_reason IS NULL AND e.state='running'""",
            (task_id, worker_id, assignment_id, worker_type_id, config_id),
        ).fetchone()
        if row is None or not row["worker_config_id"]:
            raise BackendError("ACP 投递缺少有效委派或配置绑定")
        if permission:
            if not row["batch_id"] or row["permission_session"] != session_id:
                raise BackendError("ACP 权限批次已失效")
        elif row["run_id"] != run_id or row["native_session"] != session_id or row["batch_id"]:
            raise BackendError("ACP 工作会话或执行批次不匹配")
        key = DeliveryKey(task_id, row["run_id"], "permission" if permission else "work", session_id, row["batch_id"])
        db.execute(
            """INSERT INTO worker_deliveries(task_id,run_id,phase,session_id,batch_id,
                      worker_id,assignment_id,worker_type_id,config_id) VALUES(?,?,?,?,?,?,?,?,?)""",
            (
                task_id,
                key.run_id,
                key.phase,
                session_id,
                key.batch_id,
                worker_id,
                assignment_id,
                row["worker_type_id"],
                row["worker_config_id"],
            ),
        )
        return key

    @staticmethod
    def record(db: sqlite3.Connection, key: DeliveryKey, proposal: str | None = None) -> bool:
        """先保存唯一提议，收到成功终态后再提交。两个步骤均复核原执行。"""
        row = db.execute(
            """SELECT e.native_turn AS work_turn,b.native_turn AS permission_turn,d.proposal
               FROM worker_deliveries d JOIN tasks t ON t.id=d.task_id
               JOIN events e ON e.task_id=t.id AND e.run_id=d.run_id
               LEFT JOIN permission_batches b ON b.id=d.batch_id AND b.task_id=t.id AND b.run_id=d.run_id
               WHERE d.task_id=? AND d.run_id=? AND d.phase=? AND d.session_id=? AND d.batch_id IS ?
                 AND t.run_id=d.run_id AND t.status='running' AND t.hold_reason IS NULL
                 AND t.worker_id=d.worker_id AND t.assignment_id=d.assignment_id
                 AND t.worker_type_id=d.worker_type_id AND t.worker_config_id=d.config_id
                 AND e.state='running' AND d.completed=0
                 AND ((d.phase='work' AND e.native_session=d.session_id AND t.session_id=d.session_id)
                   OR (d.phase='permission' AND b.state='running' AND b.native_session=d.session_id))""",
            (key.task_id, key.run_id, key.phase, key.session_id, key.batch_id),
        ).fetchone()
        if row is None:
            return False
        completing = proposal is None
        has_proposal = row["proposal"] is not None
        if completing != has_proposal:
            return False
        db.execute(
            """UPDATE worker_deliveries SET proposal=COALESCE(proposal,?),completed=?,native_turn=?
               WHERE task_id=? AND run_id=? AND phase=?""",
            (proposal, completing, row[key.phase + "_turn"], key.task_id, key.run_id, key.phase),
        )
        return True

    @staticmethod
    def get_completed(
        db: sqlite3.Connection,
        task_id: str,
        run_id: str,
        session_id: str,
        turn_id: str | None,
        batch_id: str | None = None,
    ) -> str | None:
        """只读核对原任务及委派的成功终态。提议本身不能用于恢复。"""
        row = db.execute(
            """SELECT d.proposal FROM worker_deliveries d JOIN tasks t ON t.id=d.task_id
               WHERE d.task_id=? AND d.run_id=? AND d.phase=? AND d.session_id=?
                 AND d.native_turn IS ? AND d.batch_id IS ? AND d.completed=1
                 AND t.worker_id=d.worker_id AND t.assignment_id=d.assignment_id
                 AND t.worker_type_id=d.worker_type_id AND t.worker_config_id=d.config_id""",
            (task_id, run_id, "permission" if batch_id else "work", session_id, turn_id, batch_id),
        ).fetchone()
        return row["proposal"] if row else None
