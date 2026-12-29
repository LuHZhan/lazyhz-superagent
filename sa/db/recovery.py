"""启动时恢复上次执行留下的任务、权限批次和事件状态。"""

import sqlite3
from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class _RecoveryDecision:
    """一次中断对应的事件去向和任务恢复状态。"""

    event_state: Literal["ready", "superseded", "uncertain"]
    task_status: Literal["queued", "paused", "uncertain"]
    error: str | None


def _decide_recovery(claim: sqlite3.Row, *, permission_sent: bool) -> _RecoveryDecision:
    """只在确认本次输入和权限请求都未发出时允许重新排队。

    Args:
        claim: 任务和当前运行对应的事件，事件可能缺失。
        permission_sent: 权限批次是否已记录后端会话，此时无法排除已投递。

    Returns:
        事件和任务必须在同一事务中应用的状态。
    """
    # Worker 在 turn/start 前记录本次会话。缺少运行中事件也无法证明可安全重发。
    safe_to_retry = claim["state"] == "running" and claim["native_session"] is None and not permission_sent
    if not safe_to_retry:
        return _RecoveryDecision("uncertain", "uncertain", "上次执行中断，请核对原 Worker 会话和输入投递记录")

    return _RecoveryDecision(
        event_state="superseded" if claim["status"] == "queued" else "ready",
        task_status="paused" if claim["hold_reason"] else "queued",
        error=claim["hold_reason"],
    )


def recover_claims(db: sqlite3.Connection) -> None:
    """标记结果未知的工作区操作，恢复权限批次与事件后释放任务运行标识。

    Args:
        db: 启动恢复事务的连接，由调用方统一提交。
    """
    db.execute("UPDATE workspace_operations SET state='uncertain' WHERE state='running'")
    claims = db.execute("""
        SELECT t.id, t.run_id, t.status, t.hold_reason, e.state, e.native_session
        FROM tasks t LEFT JOIN events e ON e.task_id=t.id AND e.run_id=t.run_id
        WHERE t.run_id IS NOT NULL
    """).fetchall()
    for claim in claims:
        run = (claim["id"], claim["run_id"])
        permission = db.execute(
            "SELECT id,native_session FROM permission_batches WHERE task_id=? AND run_id=? AND state='running'",
            run,
        ).fetchone()
        permission_sent = permission is not None and permission["native_session"] is not None
        if permission is not None:
            batch_state = "uncertain" if permission_sent else "failed"
            db.execute("UPDATE permission_batches SET state=? WHERE id=?", (batch_state, permission["id"]))

        decision = _decide_recovery(claim, permission_sent=permission_sent)
        db.execute(
            "UPDATE events SET state=? WHERE task_id=? AND run_id=? AND state='running'",
            (decision.event_state, *run),
        )
        db.execute(
            "UPDATE tasks SET status=?,error=?,run_id=NULL WHERE id=?",
            (decision.task_status, decision.error, claim["id"]),
        )
