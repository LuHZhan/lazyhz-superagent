"""验证表与重启恢复。原文随主体数据库保存。"""

SCHEMA = """
CREATE TABLE IF NOT EXISTS task_acceptance_criteria (
    task_id TEXT REFERENCES tasks(id) ON DELETE CASCADE, id TEXT, description TEXT NOT NULL,
    status TEXT NOT NULL, revision INTEGER NOT NULL, confirmed_at TEXT, position INTEGER NOT NULL,
    PRIMARY KEY(task_id,id)
);
CREATE TABLE IF NOT EXISTS verification_plans (
    task_id TEXT PRIMARY KEY REFERENCES tasks(id) ON DELETE CASCADE, steps_json TEXT NOT NULL,
    revision INTEGER NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS verification_runs (
    id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id), plan_revision INTEGER NOT NULL,
    criteria_revision INTEGER NOT NULL, plan_snapshot_json TEXT NOT NULL, repo_commits_json TEXT NOT NULL,
    context_json TEXT NOT NULL, status TEXT NOT NULL, error TEXT, started_at TEXT NOT NULL, finished_at TEXT
);
CREATE INDEX IF NOT EXISTS verification_history ON verification_runs(task_id);
CREATE UNIQUE INDEX IF NOT EXISTS active_verification ON verification_runs(task_id)
    WHERE status IN ('running','failed_execution','inconclusive');
CREATE TABLE IF NOT EXISTS verification_steps (
    id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES verification_runs(id), step_id TEXT NOT NULL,
    step_index INTEGER NOT NULL, role TEXT NOT NULL, attempt_no INTEGER NOT NULL, status TEXT NOT NULL,
    result TEXT, input_json TEXT NOT NULL, output_json TEXT, covered_ac_json TEXT NOT NULL DEFAULT '[]',
    native_session TEXT, native_turn TEXT, started_at TEXT, finished_at TEXT, error TEXT,
    UNIQUE(run_id,step_index,attempt_no)
);
CREATE INDEX IF NOT EXISTS verification_ready ON verification_steps(status,run_id);
CREATE TABLE IF NOT EXISTS verification_artifacts (
    id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id), run_id TEXT NOT NULL REFERENCES verification_runs(id),
    attempt_id TEXT REFERENCES verification_steps(id), commit_id TEXT NOT NULL, kind TEXT NOT NULL,
    mime_type TEXT NOT NULL, content BLOB NOT NULL, summary TEXT, summary_error TEXT, digest TEXT NOT NULL,
    exposed_to_downstream INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL,
    tool TEXT, success INTEGER
);
CREATE INDEX IF NOT EXISTS verification_materials ON verification_artifacts(run_id,attempt_id);
"""


def recover_steps(db, timestamp):
    """重启只标记被打断的执行，等待人工和未领取节点保持原状。"""
    message = "后台在验证期间中断，请从本节点重试"
    db.execute("""UPDATE verification_runs SET status='failed_execution',error=? WHERE status='running'
                  AND id IN (SELECT run_id FROM verification_steps WHERE status='running')""", (message,))
    db.execute("""UPDATE verification_steps SET status='failed_execution',error=?,finished_at=?
                  WHERE status='running'""", (message, timestamp))


def locked(db, task_id):
    return db.execute("""SELECT 1 FROM verification_runs WHERE task_id=?
                         AND status IN ('running','failed_execution','inconclusive')""", (task_id,)).fetchone() is not None
