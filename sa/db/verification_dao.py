"""在调用方的短事务中保存执行状态、交接和可溯源的依据。"""

import hashlib
import json
from sqlite3 import Connection, Row

from ..vac.VaCEvidenceManager import review_reports
from ..verification.protocol import (
    check,
    check_failure,
    encode,
    nonempty,
    validate,
)
from .conversation_dao import ConversationDAO
from .store import identifier, now
from .verification_schema import is_verification_locked


def task_row(db, task_id):
    row = db.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
    check(row, "任务不存在")
    return row


def list_running_plans(db: Connection) -> list[Row]:
    """读取运行中的方案快照，供工作台核对测试资源占用。

    Args:
        db: 当前事务的数据库连接。

    Returns:
        每轮验证的任务 ID 和启动时保存的方案 JSON。
    """
    return db.execute(
        "SELECT task_id, plan_snapshot_json FROM verification_runs WHERE status='running'"
    ).fetchall()


def get_plan(db: Connection, task_id: str) -> tuple[list[dict], int]:
    """读取任务保存的测试计划，未选择时不生成节点。

    Args:
        db: 当前事务的数据库连接。
        task_id: 要查询的任务 ID。

    Returns:
        节点列表和版本号。版本 0 表示未保存，已保存的空列表表示本次不测试。
    """
    row = db.execute(
        "SELECT * FROM verification_plans WHERE task_id=?", (task_id,)
    ).fetchone()
    if row is None:
        return [], 0

    return json.loads(row["steps_json"]), row["revision"]


def criteria(db: Connection, task_id: str) -> tuple[list[dict[str, str]], int, bool]:
    """按清单顺序读取任务的验收条件。

    Args:
        db: 当前事务的数据库连接。
        task_id: 要查询的任务 ID。

    Returns:
        未删除的验收项、清单版本号和确认状态。未保存过的清单版本为 0。
    """
    checklist = db.execute(
        "SELECT revision, confirmed_at FROM task_acceptance_sets WHERE task_id=?",
        (task_id,),
    ).fetchone()
    if checklist is None:
        return [], 0, False

    rows = db.execute(
        'SELECT id, description FROM task_acceptance_criteria WHERE task_id=? AND deleted=0 ORDER BY "index"',
        (task_id,),
    )
    items = [dict(row) for row in rows]
    return items, checklist["revision"], checklist["confirmed_at"] is not None


def ensure_editable(db: Connection, task_id: str) -> None:
    """检查任务是否存在且允许编辑验证计划和验收清单。

    Args:
        db: 当前事务的数据库连接。
        task_id: 要检查的任务 ID。

    Raises:
        ValueError: 任务不存在，或验证流程已锁定计划和清单。
    """
    task_row(db, task_id)
    check(not is_verification_locked(db, task_id), "验证计划和清单已锁定，请先中止验证")


def save_criteria(
    db: Connection,
    task_id: str,
    items: list[dict],
    confirm: bool = False,
    revision: int | None = None,
) -> None:
    """在同一事务内保存清单和明细，清空清单仍保留版本及已用编号。

    Args:
        db: 调用方持有的事务连接。
        task_id: 所属任务 ID。
        items: 按展示顺序提交的全部有效项，新增项不带 ID。
        confirm: 为真时确认本次清单，否则保存为草稿。
        revision: 调用方读取的清单版本，未提供时按当前版本保存。

    Raises:
        ValueError: 清单不可编辑、版本已过期或验收项无效。
    """
    ensure_editable(db, task_id)
    existing, current, _ = criteria(db, task_id)

    check(revision is None or current == revision, "清单已有更新，请刷新")
    check(
        isinstance(items, list)
        and len(items) <= 100
        and (not confirm or items)
        and isinstance(confirm, bool),
        "请填写 1–100 条验收条件后再确认",
    )

    previous = {row["id"] for row in existing}
    # 包含已删除的 AC-N，编号有空缺的旧库也不能复用历史编号。
    last_number = db.execute(
        "SELECT coalesce(max(CAST(substr(id, 4) AS INTEGER)), 0) FROM task_acceptance_criteria WHERE task_id=?",
        (task_id,),
    ).fetchone()[0]
    details = []
    for index, item in enumerate(items):
        check(
            isinstance(item, dict)
            and nonempty(item.get("description"))
            and len(item["description"]) <= 2000,
            "验收条件需要 1–2000 字符的描述",
        )
        key = item.get("id")
        if key is None:
            last_number += 1
            key = f"AC-{last_number}"
        else:
            check(nonempty(key) and key in previous, "验收项 ID 不存在或重复")
            previous.remove(key)
        details.append((task_id, key, item["description"].strip(), index))

    saved = db.execute(
        """
        INSERT INTO task_acceptance_sets(task_id, revision, confirmed_at) VALUES(?,?,?)
        ON CONFLICT(task_id) DO UPDATE SET revision=excluded.revision, confirmed_at=excluded.confirmed_at
        WHERE task_acceptance_sets.revision=?
    """,
        (task_id, current + 1, now() if confirm else None, current),
    )
    check(saved.rowcount == 1, "清单已有更新，请刷新")
    db.executemany(
        "UPDATE task_acceptance_criteria SET deleted=1 WHERE task_id=? AND id=?",
        [(task_id, key) for key in previous],
    )
    db.executemany(
        """
        INSERT INTO task_acceptance_criteria(task_id, id, description, "index") VALUES(?,?,?,?)
        ON CONFLICT(task_id,id) DO UPDATE SET description=excluded.description, "index"=excluded."index"
    """,
        details,
    )


def transfer_draft(db, draft, target):
    items, _, _ = criteria(db, draft)
    if items and not is_verification_locked(db, target) and not criteria(db, target)[1]:
        save_criteria(
            db, target, [{"description": item["description"]} for item in items]
        )


def requirement(db, task):
    return {
        "requirement": "\n".join(
            filter(None, (task["title"], task["description"], task["instruction"]))
        ),
        "supplements": ConversationDAO.list_supplements(
            db, task["id"], task["instruction"]
        ),
    }


def latest(db, task_id):
    return db.execute(
        "SELECT * FROM verification_runs WHERE task_id=? ORDER BY rowid DESC LIMIT 1",
        (task_id,),
    ).fetchone()


def current(db, run_id):
    return db.execute(
        "SELECT * FROM verification_steps WHERE run_id=? ORDER BY rowid DESC LIMIT 1",
        (run_id,),
    ).fetchone()


def read_artifact(db, task_id, key):
    return db.execute(
        "SELECT content,mime_type FROM verification_artifacts WHERE task_id=? AND id=?",
        (task_id, key),
    ).fetchone()


def _evidence_version(run, step):
    """仓库计划只绑定当前仓库的受测版本，旧任务沿用整轮版本。

    Args:
        run: 当前验证运行。
        step: 正在执行的阶段。

    Returns:
        用于存储和复核证据的版本 JSON。
    """
    key = json.loads(run["plan_snapshot_json"])[step["step_index"]].get("repository_id")
    versions = run["repo_commits_json"]
    return encode({key: json.loads(versions)[key]}) if key else versions


def artifact(
    db: Connection,
    run: Row,
    attempt: str | None,
    kind: str,
    content: str | bytes,
    *,
    tool: str | None = None,
    success: bool = True,
    mime: str = "text/plain; charset=utf-8",
    key: str | None = None,
    repository: str | None = None,
) -> str:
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
        repository: 分仓库交接的开发改动所属仓库。

    Returns:
        已保存的材料编号。
    """
    key = key or identifier()
    data = content if isinstance(content, bytes) else content.encode()
    version = run["repo_commits_json"]
    if attempt:
        step = current(db, run["id"])
        check(step and step["id"] == attempt, "该节点尝试已结束")
        version = _evidence_version(run, step)
    elif repository:
        version = encode({repository: json.loads(version)[repository]})
    db.execute(
        """INSERT INTO verification_artifacts
               (id,task_id,run_id,attempt_id,commit_id,kind,mime_type,content,digest,created_at,tool,success,exposed_to_downstream)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            key,
            run["task_id"],
            run["id"],
            attempt,
            version,
            kind,
            mime,
            data,
            hashlib.sha256(data).hexdigest(),
            now(),
            tool,
            success,
            attempt is None,
        ),
    )
    return key


def enqueue(db, run, index):
    """仅创建当前要执行的节点。下游仅获得已接受的摘要与产物白名单。

    Args:
        db: 当前事务。
        run: 当前验证运行。
        index: 目标节点序号，到达末尾时汇总覆盖情况。

    Returns:
        如果下一步等待人工验收，返回新尝试的 ID 和节点配置。
    """
    steps = json.loads(run["plan_snapshot_json"])
    context = json.loads(run["context_json"])
    prior, covered = [], set()
    group = steps[index].get("repository_id") if index < len(steps) else None
    for previous in db.execute(
        "SELECT * FROM verification_steps WHERE run_id=? AND result='pass' ORDER BY step_index",
        (run["id"],),
    ):
        output = json.loads(previous["output_json"])
        items = json.loads(previous["covered_ac_json"])
        covered.update(items)
        if steps[previous["step_index"]].get("repository_id") == group:
            prior.append(
                {
                    "step_id": previous["step_id"],
                    "role": previous["role"],
                    "result": "pass",
                    "summary": output["summary"],
                    "covered_criteria": items,
                    "artifacts": output["artifacts"],
                }
            )
    if index == len(steps):
        missing = [
            c["id"] for c in context["acceptance_criteria"] if c["id"] not in covered
        ]
        db.execute(
            "UPDATE verification_runs SET status=?,error=?,finished_at=? WHERE id=?",
            (
                "blocked_uncovered" if missing else "verified",
                "未覆盖 " + "、".join(missing) if missing else None,
                now(),
                run["id"],
            ),
        )
        return
    step = steps[index]
    commits = json.loads(run["repo_commits_json"])
    repositories = []
    context.pop("chat_handoff", None)  # 聊天跳转信息包含其他仓库的版本，不交给节点。
    context.pop("test_paths", None)  # 仅供工作台查看配置，Agent 只接收实际授权路径。
    context.pop("skipped", None)
    patches = context.pop("patches", {})
    if group:
        context["repository_id"] = group
        context["plan_id"] = step["plan_id"]
        context["coding_handoff"]["artifacts"] = (
            [patches[group]] if group in patches else []
        )
    for key, paths in context.pop("paths").items():
        if group and key != group:
            continue
        permissions = {
            "read": True,
            "execute": step.get("execute", False),
            "write_paths": paths if step.get("write") else [],
        }
        repositories.append(
            {
                "id": key,
                "commit_id": commits[key],
                "workspace": f"/workspace/{key}",
                "permissions": permissions,
            }
        )
    context.update(role=step["role"], prior_steps=prior, repositories=repositories)
    if step["role"] == "real_test" and "package" in step:
        context["package"] = step["package"]
    if clarification := context.pop("clarification", None):
        context["supplements"].append(clarification)
    human = step["role"] == "human"
    attempt_id = identifier()
    db.execute(
        """INSERT INTO verification_steps(id,run_id,step_id,step_index,role,attempt_no,status,input_json,started_at)
                  VALUES(?,?,?,?,?,?,?,?,?)""",
        (
            attempt_id,
            run["id"],
            step["id"],
            index,
            step["role"],
            1,
            "waiting_human" if human else "pending",
            encode(context),
            now() if human else None,
        ),
    )
    return (attempt_id, step) if human else None


def check_output(db: Connection, run: Row, step: Row, output: dict) -> list:
    """复核输出和证据，不修改执行进度。

    Args:
        db: 当前事务。
        run: 正在执行的验证运行。
        step: 本次节点尝试。
        output: 待接受的节点结果。

    Returns:
        已覆盖的固定验收项 ID。

    Raises:
        ValueError: 依据不完整、结论冲突或尝试已失效。
    """
    version = _evidence_version(run, step)
    records = {
        r["id"]: r
        for r in db.execute(
            """SELECT id,tool,success,
               CASE WHEN kind='vac_report' THEN content END AS report FROM verification_artifacts
               WHERE task_id=? AND run_id=? AND attempt_id=? AND commit_id=?""",
            (run["task_id"], run["id"], step["id"], version),
        )
    }
    criteria_ids = {
        c["id"] for c in json.loads(step["input_json"])["acceptance_criteria"]
    }
    covered = validate(output, criteria_ids, records, step["role"])
    if step["role"] == "real_test":
        rows = db.execute(
            """SELECT id,kind,content,digest FROM verification_artifacts
                          WHERE task_id=? AND run_id=? AND attempt_id=? AND commit_id=?
                          AND kind GLOB 'vac_*' ORDER BY rowid""",
            (run["task_id"], run["id"], step["id"], version),
        )
        review_reports(rows, output, criteria_ids)
        if output["result"] == "fail":
            reports = (json.loads(r["report"]) for r in records.values() if r["report"])
            failures = {
                r["report_id"]: r["criterion_id"]
                for r in reports
                if r["result"] == "fail"
            }
            check_failure(output, records, failures)
    return covered


def accept(
    db: Connection, run: Row, step: Row, output: dict
) -> tuple[str, tuple[str, dict] | None]:
    """在推进节点的同一事务内复核输出和证据。

    Args:
        db: 当前事务。
        run: 正在执行的验证运行。
        step: 待完成的尝试。
        output: 待接受的节点结果。

    Returns:
        节点推进后的整轮状态，以及新进入等待的人工节点（如有）。

    Raises:
        ValueError: 依据不完整或尝试已结束。
    """
    covered = check_output(db, run, step, output)
    for key in output["artifacts"]:
        db.execute(
            "UPDATE verification_artifacts SET exposed_to_downstream=1,summary=COALESCE(summary,?) WHERE id=?",
            (output["summary"], key),
        )
    result = output["result"]
    updated = db.execute(
        """UPDATE verification_steps SET status='completed',result=?,output_json=?,covered_ac_json=?,
                         finished_at=? WHERE id=? AND status IN ('running','waiting_human')""",
        (result, encode(output), encode(covered), now(), step["id"]),
    )
    check(updated.rowcount, "该节点已结束")
    waiting = None
    if result == "pass":
        waiting = enqueue(db, run, step["step_index"] + 1)
    else:
        db.execute(
            "UPDATE verification_runs SET status=?,finished_at=? WHERE id=?",
            (
                "failed" if result == "fail" else "inconclusive",
                now() if result == "fail" else None,
                run["id"],
            ),
        )
    return db.execute(
        "SELECT status FROM verification_runs WHERE id=?", (run["id"],)
    ).fetchone()[0], waiting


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
    history = [
        dict(r)
        for r in db.execute(
            """SELECT id,status,started_at,finished_at FROM verification_runs
                                          WHERE task_id=? ORDER BY rowid DESC""",
            (task_id,),
        )
    ]
    data = {
        "taskId": task_id,
        "criteria": items,
        "revision": revision,
        "confirmed": confirmed,
        "steps": steps,
        "planRevision": version,
        "locked": is_verification_locked(db, task_id),
        "history": history,
        "run": None,
    }
    if not history:
        return data
    row = db.execute(
        "SELECT * FROM verification_runs WHERE task_id=? AND id=?",
        (task_id, run_id or history[0]["id"]),
    ).fetchone()
    check(row, "找不到验证运行")
    context = json.loads(row["context_json"])
    frozen = json.loads(row["plan_snapshot_json"])
    stale = (
        row["criteria_revision"] != revision
        or row["plan_revision"] != version
        or task["status"] != "completed"
        or requirement(db, task)["supplements"] != context["supplements"]
    )
    run = {
        "id": row["id"],
        "status": row["status"],
        "error": row["error"],
        "stale": stale,
        "commits": json.loads(row["repo_commits_json"]),
        "skipped": context.get("skipped", []),
        "attempts": [],
        "criteria": context["acceptance_criteria"],
        "prompts": {s["id"]: s["instructions"] for s in frozen if s["role"] != "human"},
        "testPaths": context.get("test_paths"),
        "steps": [
            {
                k: v
                for k, v in s.items()
                if k not in ("instructions", "tools", "vac", "runtime")
            }
            for s in frozen
        ],
    }
    for r in db.execute(
        "SELECT * FROM verification_steps WHERE run_id=? ORDER BY rowid", (row["id"],)
    ):
        item = dict(r)
        for key in ("input", "output", "covered_ac"):
            item[key] = json.loads(item.pop(key + "_json") or "null")
        run["attempts"].append(item)
    # 只内联展示步骤和判定所需的小记录。截图、原始界面树和日志按任务授权单独读取。
    run["artifacts"] = []
    for artifact_row in db.execute(
        """SELECT id,attempt_id,kind,mime_type,summary,summary_error,digest,commit_id,
            tool,success,created_at,length(content) AS size,
            CASE WHEN kind IN ('vac_request','vac_step','vac_report','vac_error','device_session')
                 THEN content END AS detail FROM verification_artifacts
            WHERE run_id=? ORDER BY rowid""",
        (row["id"],),
    ):
        item = dict(artifact_row)
        content = item.pop("detail")
        if content is not None:
            if hashlib.sha256(content).hexdigest() == item["digest"]:
                item["detail"] = json.loads(content)
            else:
                item["damaged"] = True
        run["artifacts"].append(item)
    return data | {"run": run}


def save_plan(db, task_id, clean, revision):
    ensure_editable(db, task_id)
    _, version = get_plan(db, task_id)
    check(revision is None or revision == version, "测试计划已变化，请刷新")
    db.execute(
        "INSERT OR REPLACE INTO verification_plans VALUES(?,?,?,?)",
        (task_id, encode(clean), version + 1, now()),
    )


def save_summary(db, attempt, ref, summary, error):
    db.execute(
        """UPDATE verification_artifacts SET summary=?,summary_error=?
                  WHERE id=? AND attempt_id=?""",
        (summary, error, ref, attempt),
    )


def development_message(db, task_id):
    """读取用作本轮开发交接的回复。

    Args:
        db: 当前事务。
        task_id: 受测任务 ID。

    Returns:
        最新回复的 ID 和正文。没有回复时返回 None。
    """
    return db.execute(
        "SELECT id,text FROM messages WHERE task_id=? AND role='assistant' ORDER BY rowid DESC LIMIT 1",
        (task_id,),
    ).fetchone()


def create_run(db, run_id, task_id, version, revision, frozen, commits):
    db.execute(
        """INSERT INTO verification_runs(id,task_id,plan_revision,criteria_revision,plan_snapshot_json,
                  repo_commits_json,context_json,status,started_at) VALUES(?,?,?,?,?,?,'{}','running',?)""",
        (run_id, task_id, version, revision, encode(frozen), encode(commits), now()),
    )


def start_steps(db, task_id, run_id, context):
    db.execute(
        "UPDATE verification_runs SET context_json=? WHERE id=?",
        (encode(context), run_id),
    )
    enqueue(db, latest(db, task_id), 0)


def claim_step(db, run_id=None):
    """共享设备会话时，仅领取当前运行中刚入队的下一步。"""
    row = db.execute(
        """SELECT s.*,v.task_id,v.plan_snapshot_json FROM verification_steps s
                      JOIN verification_runs v ON s.run_id=v.id WHERE s.status='pending'
                      AND v.status='running' AND (? IS NULL OR v.id=?) ORDER BY s.rowid LIMIT 1""",
        (run_id, run_id),
    ).fetchone()
    if (
        row
        and db.execute(
            "UPDATE verification_steps SET status='running',started_at=? WHERE id=? AND status='pending'",
            (now(), row["id"]),
        ).rowcount
    ):
        return dict(row)


def record_error(db, job, attempt, error):
    """仅对仍在执行的节点记录故障，已取消或已结束的尝试保持原状。

    Args:
        db: 当前事务。
        job: 已领取的节点。
        attempt: 当前尝试 ID。
        error: 执行故障。

    Returns:
        本次是否将运行改为失败。
    """
    finished = now()
    if db.execute(
        """UPDATE verification_steps SET status='failed_execution',error=?,finished_at=?
                     WHERE id=? AND status IN ('running','waiting_human')""",
        (str(error), finished, attempt),
    ).rowcount:
        db.execute(
            """UPDATE verification_runs SET status='failed',error=?,finished_at=?
                      WHERE id=? AND status='running'""",
            (str(error), finished, job["run_id"]),
        )
        return True
    return False


def record_session(db, attempt, session, turn):
    db.execute(
        "UPDATE verification_steps SET native_session=?,native_turn=? WHERE id=?",
        (session, turn, attempt),
    )


def cancel(db, run_id):
    db.execute(
        "UPDATE verification_runs SET status='cancelled',finished_at=? WHERE id=?",
        (now(), run_id),
    )
    db.execute(
        """UPDATE verification_steps SET status='cancelled',finished_at=? WHERE run_id=?
                  AND status IN ('pending','running','waiting_human')""",
        (now(), run_id),
    )


def already_submitted(db, task_id, attempt, key):
    return db.execute(
        """SELECT 1 FROM verification_steps s
        JOIN verification_runs v ON s.run_id=v.id WHERE v.task_id=? AND s.id=? AND s.step_id=?
        AND s.role='human' AND s.status='completed'""",
        (task_id, attempt, key),
    ).fetchone()


def finish_inconclusive(db, run_id):
    """保留待定结论，在新一轮创建的同一事务中解除原运行的锁。"""
    check(
        db.execute(
            """UPDATE verification_runs SET finished_at=? WHERE id=? AND status='inconclusive'
                     AND finished_at IS NULL""",
            (now(), run_id),
        ).rowcount,
        "待定验证已变化，请刷新",
    )


def read_handoff(db, task_id, run, key, attempt):
    """仅向当前节点提供自身记录和本仓库已交接的材料。

    Args:
        db: 当前事务。
        task_id: 任务编号。
        run: 当前验证运行。
        key: 材料 ID。
        attempt: 当前尝试 ID。

    Returns:
        允许读取的材料，未授权或不存在时返回 None。
    """
    step = current(db, run["id"])
    inputs = json.loads(step["input_json"])
    if inputs.get("repository_id"):
        allowed = set(inputs["coding_handoff"]["artifacts"])
        for prior in inputs["prior_steps"]:
            allowed.update(prior["artifacts"])
        if key not in allowed:
            return db.execute(
                """SELECT content,mime_type,summary,summary_error FROM verification_artifacts
                              WHERE task_id=? AND run_id=? AND id=? AND attempt_id=?""",
                (task_id, run["id"], key, attempt),
            ).fetchone()
    return db.execute(
        """SELECT content,mime_type,summary,summary_error FROM verification_artifacts WHERE task_id=? AND run_id=?
                      AND id=? AND (attempt_id=? OR exposed_to_downstream=1)""",
        (task_id, run["id"], key, attempt),
    ).fetchone()


def advance_version(db, commits, run):
    db.execute(
        "UPDATE verification_runs SET repo_commits_json=? WHERE id=?",
        (encode(commits), run["id"]),
    )


def ready_repositories(db, task):
    return {
        r["repo_id"]: r
        for r in db.execute(
            "SELECT * FROM repository_requests WHERE task_id=? AND status='ready'",
            (task["id"],),
        )
    }
