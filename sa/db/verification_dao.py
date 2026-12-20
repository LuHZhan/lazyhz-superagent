"""在调用方的短事务中保存执行状态、交接和可溯源的依据。"""

import hashlib
import json
from sqlite3 import Connection, Row

from ..vac.VaCEvidenceManager import review_reports
from ..verification.protocol import DEFAULT, check, encode, nonempty, validate
from .store import identifier, now
from .verification_schema import locked


def task_row(db, task_id):
    row = db.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
    check(row, "任务不存在")
    return row


def get_plan(db, task_id):
    row = db.execute("SELECT * FROM verification_plans WHERE task_id=?", (task_id,)).fetchone()
    return (json.loads(row["steps_json"]), row["revision"]) if row else ([step.copy() for step in DEFAULT], 0)


def criteria(db, task_id):
    rows = db.execute("SELECT * FROM task_acceptance_criteria WHERE task_id=? ORDER BY position", (task_id,)).fetchall()
    items = [{"id": r["id"], "description": r["description"]} for r in rows if r["status"] != "deleted"]
    confirmed = bool(items) and all(r["status"] != "draft" for r in rows)
    return items, max((r["revision"] for r in rows), default=0), confirmed


def editable(db, task_id):
    task_row(db, task_id)
    check(not locked(db, task_id), "验证计划和清单已锁定，请先中止验证")


def save_criteria(db, task_id, items, confirm=False, revision=None):
    editable(db, task_id)
    existing, current, _ = criteria(db, task_id)
    check(revision is None or current == revision, "清单已有更新，请刷新")
    check(isinstance(items, list) and len(items) <= 100 and (not confirm or items)
          and isinstance(confirm, bool), "请填写 1–100 条验收条件后再确认")
    previous = {row["id"] for row in existing}
    count = db.execute("SELECT count(*) FROM task_acceptance_criteria WHERE task_id=?", (task_id,)).fetchone()[0]
    db.execute("UPDATE task_acceptance_criteria SET status='deleted',revision=? WHERE task_id=?", (current+1, task_id))
    for position, item in enumerate(items):
        check(isinstance(item, dict) and nonempty(item.get("description")) and len(item["description"]) <= 2000,
              "验收条件需要 1–2000 字符的描述")
        key = item.get("id")
        if key is None:
            count += 1
            key = f"AC-{count}"
        else:
            check(nonempty(key) and key in previous, "验收项 ID 不存在或重复")
            previous.remove(key)
        db.execute("""INSERT INTO task_acceptance_criteria VALUES(?,?,?,?,?,?,?)
                      ON CONFLICT(task_id,id) DO UPDATE SET description=excluded.description,status=excluded.status,
                      revision=excluded.revision,confirmed_at=excluded.confirmed_at,position=excluded.position""",
                   (task_id, key, item["description"].strip(), "confirmed" if confirm else "draft",
                    current+1, now() if confirm else None, position))


def transfer_draft(db, draft, target):
    items, _, _ = criteria(db, draft)
    if items and not locked(db, target) and not criteria(db, target)[1]:
        save_criteria(db, target, [{"description": item["description"]} for item in items])


def requirement(db, task):
    messages = db.execute("SELECT id AS message_id,text FROM messages WHERE task_id=? AND role='user' ORDER BY rowid",
                          (task["id"],)).fetchall()
    return dict(requirement="\n".join(filter(None, (task["title"], task["description"], task["instruction"]))),
                supplements=[dict(row) for row in messages if row["text"] != task["instruction"]])


def latest(db, task_id):
    return db.execute("SELECT * FROM verification_runs WHERE task_id=? ORDER BY rowid DESC LIMIT 1",
                      (task_id,)).fetchone()


def current(db, run_id):
    return db.execute("SELECT * FROM verification_steps WHERE run_id=? ORDER BY rowid DESC LIMIT 1",
                      (run_id,)).fetchone()


def read_artifact(db, task_id, key):
    return db.execute("SELECT content,mime_type FROM verification_artifacts WHERE task_id=? AND id=?",
                      (task_id, key)).fetchone()


def artifact(db: Connection, run: Row, attempt: str | None, kind: str, content: str | bytes, *,
             tool: str | None = None, success: bool = True, mime: str = "text/plain; charset=utf-8",
             key: str | None = None) -> str:
    """保存原始依据并关联本次受测版本。

    Args:
        db: 当前短事务。
        run: 所属验证运行。
        attempt: 节点尝试，开发交接时为空。
        kind: 材料类型。
        content: 原始字节或文本。
        tool: 生成材料的工具。
        success: 工具调用是否成功，独立于业务判定。
        mime: 内容的媒体类型。
        key: SA 为关联原始依据预分配的报告编号，省略时自动生成。

    Returns:
        已保存的材料编号。
    """
    key = key or identifier()
    data = content if isinstance(content, bytes) else content.encode()
    db.execute("""INSERT INTO verification_artifacts
               (id,task_id,run_id,attempt_id,commit_id,kind,mime_type,content,digest,created_at,tool,success,exposed_to_downstream)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
               (key, run["task_id"], run["id"], attempt, run["repo_commits_json"], kind, mime, data,
                hashlib.sha256(data).hexdigest(), now(), tool, success, attempt is None))
    return key


def enqueue(db, run, index, number=1, clarification=None):
    """仅创建当前要执行的节点。下游仅获得已接受的摘要与产物白名单。"""
    steps = json.loads(run["plan_snapshot_json"])
    context = json.loads(run["context_json"])
    prior, covered = [], set()
    for previous in db.execute("SELECT * FROM verification_steps WHERE run_id=? AND result='pass' ORDER BY step_index",
                               (run["id"],)):
        output = json.loads(previous["output_json"])
        items = json.loads(previous["covered_ac_json"])
        covered.update(items)
        prior.append(dict(step_id=previous["step_id"], role=previous["role"], result="pass",
                          summary=output["summary"], covered_criteria=items, artifacts=output["artifacts"]))
    if index == len(steps):
        missing = [c["id"] for c in context["acceptance_criteria"] if c["id"] not in covered]
        db.execute("UPDATE verification_runs SET status=?,error=?,finished_at=? WHERE id=?",
                   ("blocked_uncovered" if missing else "verified", "未覆盖 " + "、".join(missing) if missing else None,
                    now(), run["id"]))
        return
    step = steps[index]
    commits = json.loads(run["repo_commits_json"])
    repositories = []
    context.pop("test_paths", None)  # 仅供工作台查看配置，Agent 只接收实际授权路径。
    for key, paths in context.pop("paths").items():
        permissions = dict(read=True, execute=step.get("execute", False),
                           write_paths=paths if step.get("write") else [])
        repositories.append(dict(id=key, commit_id=commits[key], workspace=f"/workspace/{key}", permissions=permissions))
    context.update(role=step["role"], prior_steps=prior, repositories=repositories)
    if number > 1:
        context["supplements"] = json.loads(current(db, run["id"])["input_json"])["supplements"]
        if clarification:
            context["supplements"].append(dict(message_id=identifier(), text=clarification))
    human = step["role"] == "human"
    db.execute("""INSERT INTO verification_steps(id,run_id,step_id,step_index,role,attempt_no,status,input_json,started_at)
                  VALUES(?,?,?,?,?,?,?,?,?)""",
               (identifier(), run["id"], step["id"], index, step["role"], number,
                "waiting_human" if human else "pending", encode(context), now() if human else None))


def accept(db: Connection, run: Row, step: Row, output: dict) -> None:
    """在推进节点的同一事务内复核协议、受测版本和全部真实核验。

    Args:
        db: 当前事务。
        run: 正在执行的验证运行。
        step: 本次节点尝试。
        output: 待接受的节点结果。

    Raises:
        ValueError: 依据不完整、结论冲突或尝试已失效。
    """
    records = {r["id"]: r for r in db.execute("""SELECT id,tool,success FROM verification_artifacts
               WHERE task_id=? AND run_id=? AND attempt_id=? AND commit_id=?""",
               (run["task_id"], run["id"], step["id"], run["repo_commits_json"]))}
    criteria_ids = {c["id"] for c in json.loads(step["input_json"])["acceptance_criteria"]}
    covered = validate(output, criteria_ids, records, step["role"])
    if step["role"] == "real_test":
        rows = db.execute("""SELECT id,kind,content,digest FROM verification_artifacts
                          WHERE task_id=? AND run_id=? AND attempt_id=? AND commit_id=?
                          AND kind GLOB 'vac_*' ORDER BY rowid""",
                          (run["task_id"], run["id"], step["id"], run["repo_commits_json"]))
        review_reports(rows, output, criteria_ids)
    for key in output["artifacts"]:
        db.execute("UPDATE verification_artifacts SET exposed_to_downstream=1,summary=COALESCE(summary,?) WHERE id=?",
                   (output["summary"], key))
    result = output["result"]
    updated = db.execute("""UPDATE verification_steps SET status='completed',result=?,output_json=?,covered_ac_json=?,
                         finished_at=? WHERE id=? AND status IN ('running','waiting_human')""",
                         (result, encode(output), encode(covered), now(), step["id"]))
    check(updated.rowcount, "该节点已结束")
    if result == "pass":
        enqueue(db, run, step["step_index"]+1)
    else:
        db.execute("UPDATE verification_runs SET status=?,finished_at=? WHERE id=?",
                   ("failed" if result == "fail" else "inconclusive", now() if result == "fail" else None, run["id"]))


def snapshot(db: Connection, task_id: str, run_id: str | None = None) -> dict:
    """返回工作台视图，不下发冻结的内部设备配置。

    Args:
        db: 当前数据库连接。
        task_id: 任务编号。
        run_id: 要查看的历史运行，省略时取最近一次。

    Returns:
        计划、状态、历史与材料索引。
    """
    task = task_row(db, task_id)
    items, revision, confirmed = criteria(db, task_id)
    steps, version = get_plan(db, task_id)
    history = [dict(r) for r in db.execute("""SELECT id,status,started_at,finished_at FROM verification_runs
                                          WHERE task_id=? ORDER BY rowid DESC""", (task_id,))]
    data = dict(taskId=task_id, criteria=items, revision=revision, confirmed=confirmed, steps=steps,
                planRevision=version, locked=locked(db, task_id), history=history, run=None)
    if not history:
        return data
    row = db.execute("SELECT * FROM verification_runs WHERE task_id=? AND id=?",
                     (task_id, run_id or history[0]["id"])).fetchone()
    check(row, "找不到验证运行")
    context = json.loads(row["context_json"])
    frozen = json.loads(row["plan_snapshot_json"])
    stale = (row["criteria_revision"] != revision or row["plan_revision"] != version
             or task["status"] != "completed" or requirement(db, task)["supplements"] != context["supplements"])
    run = dict(id=row["id"], status=row["status"], error=row["error"], stale=stale,
               commits=json.loads(row["repo_commits_json"]), attempts=[], criteria=context["acceptance_criteria"],
               prompts={s["id"]: s["instructions"] for s in frozen if s["role"] != "human"},
               testPaths=context.get("test_paths"),
               steps=[{k: v for k, v in s.items() if k not in ("instructions", "tools", "vac")} for s in frozen])
    for r in db.execute("SELECT * FROM verification_steps WHERE run_id=? ORDER BY rowid", (row["id"],)):
        item = dict(r)
        for key in ("input", "output", "covered_ac"):
            item[key] = json.loads(item.pop(key+"_json") or "null")
        run["attempts"].append(item)
    run["artifacts"] = [dict(r) for r in db.execute("""SELECT id,attempt_id,kind,mime_type,summary,summary_error,digest,commit_id,
                        tool,success,created_at,length(content) AS size FROM verification_artifacts
                        WHERE run_id=? ORDER BY rowid""", (row["id"],))]
    return data | {"run": run}


def save_plan(db, task_id, clean, revision):
    editable(db, task_id)
    _, version = get_plan(db, task_id)
    check(revision is None or revision == version, "测试计划已变化，请刷新")
    db.execute("INSERT OR REPLACE INTO verification_plans VALUES(?,?,?,?)",
               (task_id, encode(clean), version+1, now()))


def save_summary(db, attempt, ref, summary, error):
    db.execute("""UPDATE verification_artifacts SET summary=?,summary_error=?
                  WHERE id=? AND attempt_id=?""", (summary, error, ref, attempt))


def development_message(db, task_id):
    return db.execute("SELECT text FROM messages WHERE task_id=? AND role='assistant' ORDER BY rowid DESC LIMIT 1",
                         (task_id,)).fetchone()


def create_run(db, run_id, task_id, version, revision, frozen, commits):
    db.execute("""INSERT INTO verification_runs(id,task_id,plan_revision,criteria_revision,plan_snapshot_json,
                  repo_commits_json,context_json,status,started_at) VALUES(?,?,?,?,?,?,'{}','running',?)""",
               (run_id, task_id, version, revision, encode(frozen), encode(commits), now()))


def start_steps(db, task_id, run_id, context):
    db.execute("UPDATE verification_runs SET context_json=? WHERE id=?", (encode(context), run_id))
    enqueue(db, latest(db, task_id), 0)


def claim_step(db):
    row = db.execute("""SELECT s.*,v.task_id,v.plan_snapshot_json FROM verification_steps s
                      JOIN verification_runs v ON s.run_id=v.id WHERE s.status='pending'
                      AND v.status='running' ORDER BY s.rowid LIMIT 1""").fetchone()
    if row and db.execute("UPDATE verification_steps SET status='running',started_at=? WHERE id=? AND status='pending'",
                          (now(), row["id"])).rowcount:
        return dict(row)


def record_error(db, job, attempt, error):
    if db.execute("""UPDATE verification_steps SET status='failed_execution',error=?,finished_at=?
                     WHERE id=? AND status='running'""", (str(error), now(), attempt)).rowcount:
        db.execute("UPDATE verification_runs SET status='failed_execution',error=? WHERE id=?",
                   (str(error), job["run_id"]))


def record_session(db, attempt, session, turn):
    db.execute("UPDATE verification_steps SET native_session=?,native_turn=? WHERE id=?", (session, turn, attempt))


def cancel(db, run_id):
    db.execute("UPDATE verification_runs SET status='cancelled',finished_at=? WHERE id=?", (now(), run_id))
    db.execute("""UPDATE verification_steps SET status='cancelled',finished_at=? WHERE run_id=?
                  AND status IN ('pending','running','waiting_human')""", (now(), run_id))


def already_submitted(db, task_id, attempt, key):
    return db.execute("""SELECT 1 FROM verification_steps s
        JOIN verification_runs v ON s.run_id=v.id WHERE v.task_id=? AND s.id=? AND s.step_id=?
        AND s.role='human' AND s.status='completed'""", (task_id, attempt, key)).fetchone()


def retry(db, run, step, note):
    db.execute("UPDATE verification_runs SET status='running',error=NULL WHERE id=?", (run["id"],))
    enqueue(db, run, step["step_index"], step["attempt_no"]+1, note)


def read_handoff(db, task_id, run, key, attempt):
    return db.execute("""SELECT content,mime_type,summary,summary_error FROM verification_artifacts WHERE task_id=? AND run_id=?
                      AND id=? AND (attempt_id=? OR exposed_to_downstream=1)""",
                     (task_id, run["id"], key, attempt)).fetchone()


def advance_version(db, commits, run):
    db.execute("UPDATE verification_runs SET repo_commits_json=? WHERE id=?", (encode(commits), run["id"]))


def ready_repositories(db, task):
    return {r["repo_id"]: r for r in db.execute(
        "SELECT * FROM repository_requests WHERE task_id=? AND status='ready'", (task["id"],))}
