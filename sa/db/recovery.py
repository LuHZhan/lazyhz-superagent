"""启动时恢复上次执行留下的任务、权限批次和事件状态。"""

import sqlite3


def recover_claims(db: sqlite3.Connection) -> None:
    db.execute("UPDATE workspace_operations SET state='uncertain' WHERE state='running'")
    # WorkerRuntime must record this attempt's session before sending turn/start.
    claims = db.execute("""SELECT t.id,t.run_id,t.status,t.hold_reason,e.state,e.native_session
                        FROM tasks t LEFT JOIN events e ON e.task_id=t.id AND e.run_id=t.run_id
                        WHERE t.run_id IS NOT NULL""").fetchall()
    for claim in claims:
        permission = db.execute("SELECT * FROM permission_batches WHERE task_id=? AND run_id=? AND state='running'",
                                (claim["id"], claim["run_id"])).fetchone()
        permission_sent = permission is not None and permission["native_session"] is not None
        if permission:
            db.execute("UPDATE permission_batches SET state=? WHERE id=?",
                       ("uncertain" if permission_sent else "failed", permission["id"]))
        if claim["state"] == "running" and claim["native_session"] is None and not permission_sent:
            state = "superseded" if claim["status"] == "queued" else "ready"
            status = "paused" if claim["hold_reason"] else "queued"
            error = claim["hold_reason"]
        else:
            state, status = "uncertain", "uncertain"
            error = "上次执行中断，请核对原 Worker 会话和输入投递记录"
        db.execute("UPDATE events SET state=? WHERE task_id=? AND run_id=? AND state='running'",
                   (state, claim["id"], claim["run_id"]))
        db.execute("UPDATE tasks SET status=?,error=?,run_id=NULL WHERE id=?",
                   (status, error, claim["id"]))
