"""在调用方的短事务中保存执行状态、交接和可溯源的依据。"""

import hashlib
import json
from sqlite3 import Connection, Row

from ..vac.program import compile_program, validate_spec
from ..vac.VaCEvidenceManager import review_reports
from ..verification.protocol import (
    check,
    check_failure,
    encode,
    nonempty,
    validate,
    validate_guidance,
)
from .conversation_dao import ConversationDAO
from .store import identifier, now
from .verification_schema import is_verification_locked


def get_task_row(db: Connection, task_id: str) -> Row:
    """读取验证所属的任务，任务不存在时中止当前操作。

    Args:
        db: 当前事务的数据库连接。
        task_id: 要查询的任务 ID。

    Returns:
        任务的完整记录。

    Raises:
        ValueError: 任务不存在。
    """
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


def get_criteria(db: Connection, task_id: str) -> tuple[list[dict], int, bool]:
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
        'SELECT id, description, guidance_json, vac_json FROM task_acceptance_criteria WHERE task_id=? AND deleted=0 ORDER BY "index"',
        (task_id,),
    )
    items = []
    for row in rows:
        item = {"id": row["id"], "description": row["description"]}
        if row["guidance_json"] is not None:
            item["guidance"] = json.loads(row["guidance_json"])
        if row["vac_json"] is not None:
            item["vac"] = validate_spec(json.loads(row["vac_json"]))
        items.append(item)
    return items, checklist["revision"], checklist["confirmed_at"] is not None


def ensure_editable(db: Connection, task_id: str) -> None:
    """检查任务是否存在且允许编辑验证计划和验收清单。

    Args:
        db: 当前事务的数据库连接。
        task_id: 要检查的任务 ID。

    Raises:
        ValueError: 任务不存在，或验证流程已锁定计划和清单。
    """
    get_task_row(db, task_id)
    check(not is_verification_locked(db, task_id), "验证计划和清单已锁定，请先中止验证")


def save_criteria_draft(
    db: Connection,
    task_id: str,
    items: list[dict],
    *,
    revision: int | None = None,
) -> None:
    """保存验收草稿，清除原有确认时间。

    Args:
        db: 调用方持有的事务连接。
        task_id: 所属任务 ID。
        items: 按展示顺序提交的验收项，空列表表示清空草稿。
        revision: 读取时的清单版本，省略时使用当前版本。

    Raises:
        ValueError: 清单不可编辑、版本过期或验收项无效。
    """
    _save_criteria(db, task_id, items, confirm=False, revision=revision)


def confirm_criteria(
    db: Connection,
    task_id: str,
    items: list[dict],
    *,
    revision: int | None = None,
) -> None:
    """保存并确认整份验收清单，记录确认时间。

    Args:
        db: 调用方持有的事务连接。
        task_id: 所属任务 ID。
        items: 按展示顺序提交的 1–100 条验收项。
        revision: 读取时的清单版本，省略时使用当前版本。

    Raises:
        ValueError: 清单不可编辑、版本过期、清单为空或验收项无效。
    """
    _save_criteria(db, task_id, items, confirm=True, revision=revision)


def _save_criteria(
    db: Connection,
    task_id: str,
    items: list[dict],
    *,
    confirm: bool,
    revision: int | None,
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
    existing_items, current_revision, _ = get_criteria(db, task_id)

    check(revision is None or current_revision == revision, "清单已有更新，请刷新")
    check(
        isinstance(items, list) and len(items) <= 100 and (not confirm or items),
        "请填写 1–100 条验收条件后再确认",
    )

    remaining = {item["id"]: item["description"] for item in existing_items}
    # 包含已删除的 AC-N，编号有空缺的旧库也不能复用历史编号。
    last_criterion_number = db.execute(
        "SELECT coalesce(max(CAST(substr(id, 4) AS INTEGER)), 0) FROM task_acceptance_criteria WHERE task_id=?",
        (task_id,),
    ).fetchone()[0]

    criteria_rows = []
    for index, item in enumerate(items):
        check(
            isinstance(item, dict)
            and nonempty(item.get("description"))
            and len(item["description"]) <= 2000,
            "验收条件需要 1–2000 字符的描述",
        )
        criterion_id = item.get("id")
        description = item["description"].strip()
        guidance = item.get("guidance")
        if criterion_id is None:
            last_criterion_number += 1
            criterion_id = f"AC-{last_criterion_number}"
        else:
            check(nonempty(criterion_id) and criterion_id in remaining, "验收项 ID 不存在或重复")
            if remaining.pop(criterion_id) != description:
                guidance = None
        annotation = encode(validate_guidance(guidance)) if guidance is not None else None
        spec = encode(validate_spec(item["vac"])) if "vac" in item else None
        criteria_rows.append((task_id, criterion_id, description, index, annotation, spec))

    saved = db.execute(
        """
        INSERT INTO task_acceptance_sets(task_id, revision, confirmed_at) VALUES(?,?,?)
        ON CONFLICT(task_id) DO UPDATE SET revision=excluded.revision, confirmed_at=excluded.confirmed_at
        WHERE task_acceptance_sets.revision=?
    """,
        (task_id, current_revision + 1, now() if confirm else None, current_revision),
    )
    check(saved.rowcount == 1, "清单已有更新，请刷新")
    # 提交列表中未出现的旧 ID 对应本次删除的验收项。
    db.executemany(
        "UPDATE task_acceptance_criteria SET deleted=1 WHERE task_id=? AND id=?",
        [(task_id, criterion_id) for criterion_id in remaining],
    )
    db.executemany(
        """
        INSERT INTO task_acceptance_criteria(task_id, id, description, "index", guidance_json, vac_json) VALUES(?,?,?,?,?,?)
        ON CONFLICT(task_id,id) DO UPDATE SET description=excluded.description, "index"=excluded."index",
            guidance_json=excluded.guidance_json, vac_json=excluded.vac_json
    """,
        criteria_rows,
    )


def transfer_draft(db: Connection, draft_task_id: str, target_task_id: str) -> None:
    """仅向未锁定且从未保存清单的任务复制草稿，已清空的清单保持为空。

    Args:
        db: 当前事务的数据库连接。
        draft_task_id: 提供验收条件的草稿任务 ID。
        target_task_id: 接收验收条件的目标任务 ID。
    """
    items, _, _ = get_criteria(db, draft_task_id)
    if not items or is_verification_locked(db, target_task_id):
        return

    _, target_revision, _ = get_criteria(db, target_task_id)
    if target_revision != 0:
        return

    draft_items = [{k: v for k, v in item.items() if k != "id"} for item in items]
    save_criteria_draft(db, target_task_id, draft_items)


def build_requirement(db: Connection, task: Row) -> dict:
    """组装验证所需的原始需求和用户补充说明。

    Args:
        db: 当前事务的数据库连接。
        task: 受测任务记录。

    Returns:
        由标题、描述和指令组成的需求正文，以及用户的补充消息。
    """
    return {
        "requirement": "\n".join(
            filter(None, (task["title"], task["description"], task["instruction"]))
        ),
        "supplements": ConversationDAO.list_supplements(
            db, task["id"], task["instruction"]
        ),
    }


def get_latest_run(db: Connection, task_id: str) -> Row | None:
    """按创建顺序读取任务最近一轮验证，包含已结束的运行。

    Args:
        db: 当前事务的数据库连接。
        task_id: 受测任务 ID。

    Returns:
        最近一轮的记录，尚未启动过验证时返回 None。
    """
    return db.execute(
        "SELECT * FROM verification_runs WHERE task_id=? ORDER BY rowid DESC LIMIT 1",
        (task_id,),
    ).fetchone()


def get_latest_attempt(db: Connection, run_id: str) -> Row | None:
    """读取本轮最后创建的节点尝试，不按执行状态筛选。

    Args:
        db: 当前事务的数据库连接。
        run_id: 验证运行 ID。

    Returns:
        最后一次尝试的记录，尚未创建节点时返回 None。
    """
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


def save_artifact(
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
        step = get_latest_attempt(db, run["id"])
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


def advance_run(db: Connection, run: Row, index: int) -> tuple[str, dict] | None:
    """创建指定节点的尝试，计划执行完毕时按验收覆盖情况结束本轮验证。

    Args:
        db: 当前事务。
        run: 当前验证运行。
        index: 目标节点序号，到达末尾时汇总覆盖情况。

    Returns:
        若等待人工验收，返回新尝试的 ID 和节点配置，否则返回 None。
    """
    steps = json.loads(run["plan_snapshot_json"])
    context = json.loads(run["context_json"])
    prior_steps, covered_ids = [], set()
    repository_id = steps[index].get("repository_id") if index < len(steps) else None
    # 覆盖范围按整轮汇总，传给下游的摘要与产物只来自同仓库的已通过节点。
    for previous in db.execute(
        "SELECT * FROM verification_steps WHERE run_id=? AND result='pass' ORDER BY step_index",
        (run["id"],),
    ):
        output = json.loads(previous["output_json"])
        step_criteria_ids = json.loads(previous["covered_ac_json"])
        covered_ids.update(step_criteria_ids)
        if steps[previous["step_index"]].get("repository_id") == repository_id:
            prior_steps.append(
                {
                    "step_id": previous["step_id"],
                    "role": previous["role"],
                    "result": "pass",
                    "summary": output["summary"],
                    "covered_criteria": step_criteria_ids,
                    "artifacts": output["artifacts"],
                }
            )
    if index == len(steps):
        missing_ids = [
            item["id"] for item in context["acceptance_criteria"] if item["id"] not in covered_ids
        ]
        db.execute(
            "UPDATE verification_runs SET status=?,error=?,finished_at=? WHERE id=?",
            (
                "blocked_uncovered" if missing_ids else "verified",
                "未覆盖 " + "、".join(missing_ids) if missing_ids else None,
                now(),
                run["id"],
            ),
        )
        return
    step = steps[index]
    commits = json.loads(run["repo_commits_json"])
    # 标注只供用户选方案，不能成为测试输入、执行依据或通过证据。
    for criterion in context["acceptance_criteria"]:
        criterion.pop("guidance", None)
        if criterion.get("vac", {}).get("step_id") != step["id"]:
            criterion.pop("vac", None)
    repositories = []
    context.pop("chat_handoff", None)  # 聊天跳转信息包含其他仓库的版本，不交给节点。
    context.pop("test_paths", None)  # 仅供工作台查看配置，Agent 只接收实际授权路径。
    context.pop("skipped", None)
    patches = context.pop("patches", {})
    if repository_id:
        context["repository_id"] = repository_id
        context["plan_id"] = step["plan_id"]
        context["coding_handoff"]["artifacts"] = (
            [patches[repository_id]] if repository_id in patches else []
        )
    for key, paths in context.pop("paths").items():
        if repository_id and key != repository_id:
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
    context.update(role=step["role"], prior_steps=prior_steps, repositories=repositories)
    if step["role"] == "real_test" and "package" in step:
        context["package"] = step["package"]
    if clarification := context.pop("clarification", None):
        context["supplements"].append(clarification)
    is_human = step["role"] == "human"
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
            "waiting_human" if is_human else "pending",
            encode(context),
            now() if is_human else None,
        ),
    )
    return (attempt_id, step) if is_human else None


def get_approved_vac(db: Connection, run: Row, step: Row) -> tuple[dict, str]:
    """只从当前节点的执行前审查记录恢复程序，不使用上次结果或事后诊断。

    Args:
        db: 当前事务。
        run: 原验证运行。
        step: 指定的 VaC 尝试。

    Returns:
        已核对的最终程序及其 SHA-256 摘要。

    Raises:
        ValueError: 编写者、审查者、审批顺序或程序摘要不匹配。
    """
    check(step["run_id"] == run["id"] and step["role"] == "real_test", "需指定本次 VaC 节点")
    events = {}
    for row in db.execute(
        """SELECT kind,tool,content,digest FROM verification_artifacts
           WHERE task_id=? AND run_id=? AND attempt_id=? AND commit_id=?
           AND kind IN ('review_criteria','review_draft','review_decision','review_preflight','vac_request')
           ORDER BY rowid""",
        (run["task_id"], run["id"], step["id"], _evidence_version(run, step)),
    ):
        if row["kind"] == "vac_request":
            break
        check(hashlib.sha256(row["content"]).hexdigest() == row["digest"], "VaC 审查记录摘要不匹配")
        kind = row["kind"]
        item = json.loads(row["content"])
        role = "writer" if kind in ("review_draft", "review_preflight") else "reviewer"
        check(row["tool"] == role and item.get("phase") == kind.removeprefix("review_"), "VaC 审查角色不匹配")
        if kind == "review_criteria":
            check(not events, "VaC 检查点必须先于程序")
        if kind == "review_preflight":
            events.pop("review_draft", None)
        if kind in ("review_draft", "review_preflight"):
            events.pop("review_decision", None)
        if kind == "review_decision":
            check("review_draft" in events and kind not in events, "VaC 审批顺序无效")
        events[kind] = item
    check(events.keys() >= {"review_criteria", "review_draft", "review_decision"},
          "VaC 执行需要独立检查点、编写和审查记录")
    draft, initial = events["review_draft"], events["review_criteria"]
    decision = events["review_decision"]
    digest = hashlib.sha256(encode(draft["program"]).encode()).hexdigest()
    check(all(nonempty(draft.get(k)) and nonempty(initial.get(k))
              and draft[k] != initial[k] == decision.get(k) for k in ("session", "worker")),
          "VaC 审查身份与编写者未隔离")
    check(decision.get("decision") == "execute" and draft.get("digest") == digest == decision.get("digest")
          and draft["program"].get("checks"), "VaC 程序版本或审查意见不一致")
    return draft["program"], digest


def _check_review(db: Connection, run: Row, step: Row, version: str, output: dict) -> None:
    """对比执行前批准的程序与本次所有实际请求、报告。"""
    program, digest = get_approved_vac(db, run, step)
    checks = program["checks"]
    requests, reports = [], []
    for row in db.execute(
        """SELECT id,kind,content FROM verification_artifacts
           WHERE task_id=? AND run_id=? AND attempt_id=? AND commit_id=?
           AND kind IN ('vac_request','vac_report') ORDER BY rowid""",
        (run["task_id"], run["id"], step["id"], version),
    ):
        if row["kind"] == "vac_request":
            requests.append(json.loads(row["content"]))
        else:
            reports.append(row["id"])
    check(len(requests) == len(checks) == len(reports) > 0
          and reports == output["artifacts"], "VaC 程序版本、审查意见或报告不一致")
    config = json.loads(run["plan_snapshot_json"])[step["step_index"]]
    for item, request, report in zip(checks, requests, reports, strict=True):
        actual = request["data"]
        expected = compile_program(item["request"]) if config.get("ontology") else item["request"]
        check(request["report_id"] == report and request["criterion_id"] == item["criterion_id"]
              and actual.get("review_digest") == digest
              and encode({k: actual.get(k) for k in ("steps", "expect")}) == encode(expected),
              "VaC 执行步骤、断言或验收项与已审程序不一致")
        if "targets" in item:
            bound = actual["bindings"]
            check(bound["package"] == config["package"] and bound["screen"] == item["screen"]
                  and bound["targets"] == item["targets"], "VaC 执行目标与已审程序不一致")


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
    # 普通节点可以提交辅助证据，但不能代替指定的设备检查。
    required = {c["id"]: c["vac"] for c in json.loads(run["context_json"])["acceptance_criteria"] if "vac" in c}
    covered = [key for key in covered if key not in required or required[key]["step_id"] == step["step_id"]]
    if step["role"] == "real_test":
        rows = db.execute(
            """SELECT id,kind,content,digest FROM verification_artifacts
                          WHERE task_id=? AND run_id=? AND attempt_id=? AND commit_id=?
                          AND kind GLOB 'vac_*' ORDER BY rowid""",
            (run["task_id"], run["id"], step["id"], version),
        )
        config = json.loads(run["plan_snapshot_json"])[step["step_index"]]
        specs = None
        if config.get("ontology_version"):
            specs = {key: spec for key, spec in required.items() if spec["step_id"] == step["step_id"]}
        review_reports(rows, output, criteria_ids, specs=specs, knowledge_version=config.get("ontology_version"))
        # 通过必须能追溯到执行前审批。失败与待定沿用机器证据，不能因诊断缺失而丢失。
        if output["result"] == "pass" and config.get("review_instructions"):
            _check_review(db, run, step, version, output)
        if output["result"] == "fail":
            reports = (json.loads(r["report"]) for r in records.values() if r["report"])
            failures = {
                r["report_id"]: r["criterion_id"]
                for r in reports
                if r["result"] == "fail"
            }
            check_failure(output, records, failures)
    return covered


def accept_step_result(
    db: Connection, run: Row, step: Row, output: dict
) -> tuple[str, tuple[str, dict] | None]:
    """复核输出和证据，完成本次尝试并推进节点或更新整轮状态。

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
        waiting = advance_run(db, run, step["step_index"] + 1)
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


def build_verification_snapshot(db: Connection, task_id: str, run_id: str | None = None) -> dict:
    """返回工作台视图，不下发冻结的内部设备配置。

    Args:
        db: 当前数据库连接。
        task_id: 任务编号。
        run_id: 要查看的历史运行，省略时取最近一次。

    Returns:
        计划、状态、历史与材料索引。
    """
    task = get_task_row(db, task_id)
    items, criteria_revision, confirmed = get_criteria(db, task_id)
    steps, plan_revision = get_plan(db, task_id)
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
        "revision": criteria_revision,
        "confirmed": confirmed,
        "steps": steps,
        "planRevision": plan_revision,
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
    plan_snapshot = json.loads(row["plan_snapshot_json"])
    stale = (
        row["criteria_revision"] != criteria_revision
        or row["plan_revision"] != plan_revision
        or task["status"] != "completed"
        or build_requirement(db, task)["supplements"] != context["supplements"]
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
        "prompts": {s["id"]: s["instructions"] for s in plan_snapshot if s["role"] != "human"},
        "reviewPrompts": {s["id"]: s["review_instructions"] for s in plan_snapshot if "review_instructions" in s},
        "builderPrompts": {s["id"]: s["builder_instructions"] for s in plan_snapshot if "builder_instructions" in s},
        "testPaths": context.get("test_paths"),
        "steps": [
            {
                k: v
                for k, v in s.items()
                if k not in ("instructions", "tools", "vac", "runtime", "builder_instructions", "ontology_scope",
                             "review_instructions")
            }
            for s in plan_snapshot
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
            CASE WHEN kind IN ('vac_request','vac_step','vac_report','vac_error','device_session',
                               'review_criteria','review_draft','review_decision','review_preflight','review_evidence',
                               'review_proposal','review_diagnosis')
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


def create_run(
    db: Connection,
    run_id: str,
    task_id: str,
    *,
    plan_revision: int,
    criteria_revision: int,
    plan_snapshot: list[dict],
    repo_commits: dict[str, str],
) -> None:
    """创建验证运行，记录启动时的计划、验收清单版本和受测提交。

    Args:
        db: 当前事务的数据库连接。
        run_id: 新一轮验证的 ID。
        task_id: 受测任务 ID。
        plan_revision: 测试计划版本。
        criteria_revision: 已确认的验收清单版本。
        plan_snapshot: 启动时冻结的测试节点配置。
        repo_commits: 各仓库 ID 对应的受测提交。
    """
    db.execute(
        """INSERT INTO verification_runs(id,task_id,plan_revision,criteria_revision,plan_snapshot_json,
                  repo_commits_json,context_json,status,started_at) VALUES(?,?,?,?,?,?,'{}','running',?)""",
        (run_id, task_id, plan_revision, criteria_revision, encode(plan_snapshot), encode(repo_commits), now()),
    )


def start_steps(db, task_id, run_id, context):
    db.execute(
        "UPDATE verification_runs SET context_json=? WHERE id=?",
        (encode(context), run_id),
    )
    advance_run(db, get_latest_run(db, task_id), 0)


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


def cancel_run(db: Connection, run_id: str) -> None:
    """取消本轮验证和未完成的节点，保留已结束的尝试。

    Args:
        db: 当前事务的数据库连接。
        run_id: 要取消的验证运行 ID。
    """
    db.execute(
        "UPDATE verification_runs SET status='cancelled',finished_at=? WHERE id=?",
        (now(), run_id),
    )
    db.execute(
        """UPDATE verification_steps SET status='cancelled',finished_at=? WHERE run_id=?
                  AND status IN ('pending','running','waiting_human')""",
        (now(), run_id),
    )


def is_human_step_submitted(
    db: Connection, task_id: str, attempt_id: str, step_id: str
) -> bool:
    """检查指定的人工验收尝试是否已提交，供调用方忽略重复提交。

    Args:
        db: 当前事务的数据库连接。
        task_id: 受测任务 ID。
        attempt_id: 本次尝试的记录 ID。
        step_id: 计划中的节点 ID。

    Returns:
        该任务下的指定人工节点尝试已完成时返回 True。
    """
    return db.execute(
        """SELECT 1 FROM verification_steps s
        JOIN verification_runs v ON s.run_id=v.id WHERE v.task_id=? AND s.id=? AND s.step_id=?
        AND s.role='human' AND s.status='completed'""",
        (task_id, attempt_id, step_id),
    ).fetchone() is not None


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
    step = get_latest_attempt(db, run["id"])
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
