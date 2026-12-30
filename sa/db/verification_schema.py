"""验证表与重启恢复。原文随主体数据库保存。"""

from sqlite3 import Connection

CRITERIA_SCHEMA = """
CREATE TABLE IF NOT EXISTS task_acceptance_criteria (
    task_id TEXT NOT NULL REFERENCES task_acceptance_sets(task_id) ON DELETE CASCADE,
    id TEXT NOT NULL, description TEXT NOT NULL, "index" INTEGER NOT NULL, guidance_json TEXT, vac_json TEXT,
    deleted INTEGER NOT NULL DEFAULT 0 CHECK(deleted IN (0, 1)),
    PRIMARY KEY(task_id,id)
);
"""

SCHEMA = (
    """
CREATE TABLE IF NOT EXISTS task_acceptance_sets (
    task_id TEXT NOT NULL PRIMARY KEY REFERENCES tasks(id) ON DELETE CASCADE,
    revision INTEGER NOT NULL DEFAULT 0 CHECK(revision >= 0), confirmed_at TEXT
);
"""
    + CRITERIA_SCHEMA
    + """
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
DROP INDEX IF EXISTS active_verification;
CREATE UNIQUE INDEX IF NOT EXISTS active_verification_run ON verification_runs(task_id)
    WHERE status IN ('running','inconclusive') AND finished_at IS NULL;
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
CREATE TABLE IF NOT EXISTS verification_ontology_versions (
    scope TEXT NOT NULL, screen TEXT NOT NULL, version INTEGER NOT NULL CHECK(version >= 0),
    commit_id TEXT NOT NULL, attempt_id TEXT NOT NULL REFERENCES verification_steps(id),
    definition_json TEXT NOT NULL, digest TEXT NOT NULL, created_at TEXT NOT NULL,
    PRIMARY KEY(scope, screen, version)
);
"""
)


def migrate_acceptance_sets(db: Connection) -> None:
    """在启动事务内拆分旧清单，保留软删除记录和历史测试引用。

    Args:
        db: 已创建新表并启用外键约束的数据库连接。

    Raises:
        ValueError: 旧记录的状态或确认时间无法可靠迁移，或迁移校验失败。
    """
    columns = {row["name"] for row in db.execute("PRAGMA table_info(task_acceptance_criteria)")}
    if "status" not in columns:
        return  # 新数据库或尚未引入验收功能的旧库已经创建了新结构。

    invalid = db.execute("""
        SELECT task_id, id FROM task_acceptance_criteria
        WHERE status NOT IN ('draft', 'confirmed', 'deleted')
           OR (status='confirmed' AND coalesce(trim(confirmed_at), '')='')
        LIMIT 1
    """).fetchone()
    if invalid:
        raise ValueError(f"任务 {invalid[0]} 的验收项 {invalid[1]} 状态或确认时间异常，无法迁移")

    db.execute("ALTER TABLE task_acceptance_criteria RENAME TO task_acceptance_criteria_v6")
    db.execute(CRITERIA_SCHEMA)
    # 旧版逐项生成确认时间，最后一项确认后整份清单才算确认。
    db.execute("""
        INSERT INTO task_acceptance_sets(task_id, revision, confirmed_at)
        SELECT task_id, max(revision),
               CASE WHEN sum(status='draft')=0 THEN max(CASE WHEN status='confirmed' THEN confirmed_at END) END
        FROM task_acceptance_criteria_v6 GROUP BY task_id
    """)
    copied = db.execute("""
        INSERT INTO task_acceptance_criteria(task_id, id, description, "index", deleted)
        SELECT task_id, id, description, position, status='deleted' FROM task_acceptance_criteria_v6
    """).rowcount
    original = db.execute("SELECT count(*) FROM task_acceptance_criteria_v6").fetchone()[0]
    if copied != original or db.execute("PRAGMA foreign_key_check(task_acceptance_criteria)").fetchone():
        raise ValueError("验收清单迁移后明细数量或外键校验失败")
    db.execute("DROP TABLE task_acceptance_criteria_v6")


def recover_steps(db: Connection, timestamp: str) -> None:
    """重启时只标记被打断的执行，保留等待人工操作和未领取的节点。

    Args:
        db: 启动恢复事务的连接。
        timestamp: 为中断记录补写的结束时间。
    """
    message = "后台在验证期间中断，请从编码测试重新验证"
    # 旧版执行异常曾锁住整轮并等待节点重试。保留当时的错误与节点证据。
    db.execute(
        """UPDATE verification_runs SET status='failed',
                  finished_at=coalesce(finished_at,(SELECT max(finished_at) FROM verification_steps
                     WHERE run_id=verification_runs.id AND status='failed_execution'),?)
                  WHERE status='failed_execution'""",
        (timestamp,),
    )
    db.execute(
        """UPDATE verification_runs SET status='failed',error=?,finished_at=? WHERE status='running'
                  AND id IN (SELECT run_id FROM verification_steps WHERE status='running')""",
        (message, timestamp),
    )
    db.execute(
        """UPDATE verification_steps SET status='failed_execution',error=?,finished_at=?
                  WHERE status='running'""",
        (message, timestamp),
    )


def is_verification_locked(db: Connection, task_id: str) -> bool:
    """判断验证是否仍占用任务，不改变状态。

    Args:
        db: 当前事务。
        task_id: 任务编号。

    Returns:
        存在尚未结束的运行中或待定验证时为 True。
    """
    return (
        db.execute(
            """SELECT 1 FROM verification_runs WHERE task_id=?
                         AND status IN ('running','inconclusive') AND finished_at IS NULL""",
            (task_id,),
        ).fetchone()
        is not None
    )
