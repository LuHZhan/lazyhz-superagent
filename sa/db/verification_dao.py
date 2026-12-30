"""在调用方的短事务中保存执行状态、交接和可溯源的依据。"""

import hashlib
import json
from sqlite3 import Connection, Row
from typing import NotRequired, TypedDict

from ..vac.program import compile_program, validate_spec
from ..vac.VaCEvidenceManager import review_reports
from ..verification.protocol import (
    Criterion,
    CriterionDraft,
    PlanStep,
    StepOutput,
    check,
    check_failure,
    encode,
    nonempty,
    program_digest,
    validate,
    validate_guidance,
)
from .conversation_dao import ConversationDAO
from .store import identifier, now
from .verification_schema import is_verification_locked


class Requirement(TypedDict):
    requirement: str
    supplements: list[dict[str, str]]


class VerificationJob(TypedDict):
    """已领取的节点，带本轮冻结的计划和节点输入。"""

    id: str
    task_id: str
    run_id: str
    step_id: str
    step_index: int
    role: str
    input_json: str
    plan_snapshot_json: str


class _HistoryEntry(TypedDict):
    id: str
    status: str
    started_at: str
    finished_at: str | None


class RunView(TypedDict):
    """工作台可见的运行详情，不含内部设备配置。"""

    id: str
    status: str
    error: str | None
    stale: bool
    commits: dict[str, str]
    skipped: list[str]
    attempts: list[dict[str, object]]
    criteria: list[Criterion]
    prompts: dict[str, str]
    builderPrompts: dict[str, str]
    reviewPrompts: dict[str, str]
    testPaths: list[dict[str, object]] | None
    steps: list[PlanStep]
    artifacts: list[dict[str, object]]
    waitingDevice: NotRequired[bool]


class VerificationSnapshot(TypedDict):
    """持久化视图，验证服务按当前权限补充预览和可选方案。"""

    taskId: str
    criteria: list[Criterion]
    revision: int
    confirmed: bool
    steps: list[PlanStep]
    planRevision: int
    locked: bool
    history: list[_HistoryEntry]
    run: RunView | None
    project: NotRequired[str | None]
    choices: NotRequired[list[dict[str, object]]]
    selections: NotRequired[list[dict[str, str]]]
    prompts: NotRequired[dict[str, str]]
    builderPrompts: NotRequired[dict[str, str]]
    reviewPrompts: NotRequired[dict[str, str]]
    knowledge: NotRequired[dict[str, object]]
    pathNotice: NotRequired[str]
    testPaths: NotRequired[list[dict[str, object]]]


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
    return db.execute("SELECT task_id, plan_snapshot_json FROM verification_runs WHERE status='running'").fetchall()


def get_plan(db: Connection, task_id: str) -> tuple[list[PlanStep], int]:
    """读取任务保存的测试计划，未选择时不生成节点。

    Args:
        db: 当前事务的数据库连接。
        task_id: 要查询的任务 ID。

    Returns:
        节点列表和版本号。版本 0 表示未保存，已保存的空列表表示本次不测试。
    """
    row = db.execute("SELECT * FROM verification_plans WHERE task_id=?", (task_id,)).fetchone()
    if row is None:
        return [], 0

    return json.loads(row["steps_json"]), row["revision"]


def get_criteria(db: Connection, task_id: str) -> tuple[list[Criterion], int, bool]:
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
    items: list[CriterionDraft],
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
    items: list[CriterionDraft],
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
    items: list[CriterionDraft],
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

    criteria_rows, remaining = _prepare_criteria(db, task_id, items, existing_items)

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


def _prepare_criteria(
    db: Connection,
    task_id: str,
    items: list[CriterionDraft],
    existing_items: list[Criterion],
) -> tuple[list[tuple[str, str, str, int, str | None, str | None]], list[str]]:
    """分配不重复的验收项编号，原文修改后丢弃不再适用的标注。

    Args:
        db: 当前保存事务。
        task_id: 清单所属任务。
        items: 用户提交的有序清单。
        existing_items: 已核对版本的旧清单。

    Returns:
        待写入的行和本次删除的编号，保留原顺序。

    Raises:
        ValueError: 提交的编号、正文或标注无效。
    """
    remaining = {item["id"]: item["description"] for item in existing_items}
    # 包含已删除的 AC-N，编号有空缺的旧库也不能复用历史编号。
    last_criterion_number = db.execute(
        "SELECT coalesce(max(CAST(substr(id, 4) AS INTEGER)), 0) FROM task_acceptance_criteria WHERE task_id=?",
        (task_id,),
    ).fetchone()[0]

    criteria_rows = []
    for index, item in enumerate(items):
        check(
            isinstance(item, dict) and nonempty(item.get("description")) and len(item["description"]) <= 2000,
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
    return criteria_rows, list(remaining)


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


def build_requirement(db: Connection, task: Row) -> Requirement:
    """组装验证所需的原始需求和用户补充说明。

    Args:
        db: 当前事务的数据库连接。
        task: 受测任务记录。

    Returns:
        由标题、描述和指令组成的需求正文，以及用户的补充消息。
    """
    return {
        "requirement": "\n".join(filter(None, (task["title"], task["description"], task["instruction"]))),
        "supplements": ConversationDAO.list_supplements(db, task["id"], task["instruction"]),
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


def read_artifact(db: Connection, task_id: str, key: str) -> Row | None:
    """按任务查询材料，其他任务的材料不可见。

    Args:
        db: 当前事务。
        task_id: 授权范围内的任务。
        key: 材料 ID。

    Returns:
        内容和媒体类型，未匹配时返回 None。
    """
    return db.execute(
        "SELECT content,mime_type FROM verification_artifacts WHERE task_id=? AND id=?",
        (task_id, key),
    ).fetchone()


def _evidence_version(run: Row, step: Row) -> str:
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


class _PriorStep(TypedDict):
    """下游节点可见的同仓库验证摘要。"""

    step_id: str
    role: str
    result: str
    summary: str
    covered_criteria: list[str]
    artifacts: list[str]


def _collect_progress(
    db: Connection,
    run_id: str,
    steps: list[PlanStep],
    repository_id: str | None,
) -> tuple[list[_PriorStep], set[str]]:
    """整轮汇总验收覆盖情况，只交接相同仓库的已通过节点。

    Args:
        db: 推进验证节点的事务。
        run_id: 当前运行 ID。
        steps: 冻结的节点配置，按节点序号索引。
        repository_id: 目标节点所属仓库，未分仓库时为空。

    Returns:
        下游可见的有序摘要和本轮已覆盖的所有验收项 ID。
    """
    prior_steps: list[_PriorStep] = []
    covered_ids: set[str] = set()
    for previous in db.execute(
        "SELECT * FROM verification_steps WHERE run_id=? AND result='pass' ORDER BY step_index",
        (run_id,),
    ):
        output = json.loads(previous["output_json"])
        step_criteria_ids = json.loads(previous["covered_ac_json"])
        covered_ids.update(step_criteria_ids)
        if steps[previous["step_index"]].get("repository_id") != repository_id:
            continue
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
    return prior_steps, covered_ids


def _finish_coverage(db: Connection, run_id: str, missing_ids: list[str]) -> None:
    """写入整轮验证结论，有未覆盖项时保留阻塞原因。

    Args:
        db: 推进最后一个节点的事务。
        run_id: 已走完所有节点的运行 ID。
        missing_ids: 按清单顺序排列的未覆盖验收项。
    """
    db.execute(
        "UPDATE verification_runs SET status=?,error=?,finished_at=? WHERE id=?",
        (
            "blocked_uncovered" if missing_ids else "verified",
            "未覆盖 " + "、".join(missing_ids) if missing_ids else None,
            now(),
            run_id,
        ),
    )


def _build_step_input(run: Row, step: PlanStep, prior_steps: list[_PriorStep]) -> str:
    """从冻结的上下文组装节点输入，过滤工作台信息和其他仓库的交接材料。

    Args:
        run: 当前运行记录。
        step: 目标节点的计划配置。
        prior_steps: 已按仓库筛选的上游结果。

    Returns:
        本次尝试的输入 JSON，原运行快照保持不变。
    """
    context = json.loads(run["context_json"])
    repository_id = step.get("repository_id")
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
        context["coding_handoff"]["artifacts"] = [patches[repository_id]] if repository_id in patches else []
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
    return encode(context)


def advance_run(db: Connection, run: Row, index: int) -> tuple[str, PlanStep] | None:
    """创建指定节点的尝试，计划执行完毕时按验收覆盖情况结束本轮验证。

    Args:
        db: 当前事务。
        run: 当前验证运行。
        index: 目标节点序号，到达末尾时汇总覆盖情况。

    Returns:
        若等待人工验收，返回新尝试的 ID 和节点配置，否则返回 None。
    """
    steps = json.loads(run["plan_snapshot_json"])
    repository_id = steps[index].get("repository_id") if index < len(steps) else None
    prior_steps, covered_ids = _collect_progress(db, run["id"], steps, repository_id)
    if index == len(steps):
        context = json.loads(run["context_json"])
        missing_ids = [item["id"] for item in context["acceptance_criteria"] if item["id"] not in covered_ids]
        _finish_coverage(db, run["id"], missing_ids)
        return None

    step = steps[index]
    input_json = _build_step_input(run, step, prior_steps)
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
            input_json,
            now() if is_human else None,
        ),
    )
    return (attempt_id, step) if is_human else None


def get_completed_attempt(db: Connection, run_id: str, attempt: str) -> Row:
    """只允许复跑指定运行中已经完成的尝试。

    Args:
        db: 原任务库的只读事务。
        run_id: 该任务最近一次验证运行。
        attempt: 用户指定的节点尝试。

    Returns:
        原始步骤，不取代为相邻节点或其他运行的同名步骤。

    Raises:
        ValueError: 尝试不存在或尚未完成。
    """
    step = db.execute("SELECT * FROM verification_steps WHERE id=? AND run_id=?", (attempt, run_id)).fetchone()
    check(step and step["status"] == "completed", "只能独立复跑最近一轮中已完成的 VaC 尝试")
    return step


def get_approved_vac(db: Connection, run: Row, step: Row) -> tuple[dict[str, object], str]:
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
    check(
        events.keys() >= {"review_criteria", "review_draft", "review_decision"},
        "VaC 执行需要独立检查点、编写和审查记录",
    )
    draft, initial = events["review_draft"], events["review_criteria"]
    decision = events["review_decision"]
    digest = program_digest(draft["program"])
    check(
        all(
            nonempty(draft.get(k)) and nonempty(initial.get(k)) and draft[k] != initial[k] == decision.get(k)
            for k in ("session", "worker")
        ),
        "VaC 审查身份与编写者未隔离",
    )
    check(
        decision.get("decision") == "execute"
        and draft.get("digest") == digest == decision.get("digest")
        and draft["program"].get("checks"),
        "VaC 程序版本或审查意见不一致",
    )
    return draft["program"], digest


def _check_review(db: Connection, run: Row, step: Row, version: str, output: StepOutput) -> None:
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
    check(
        len(requests) == len(checks) == len(reports) > 0 and reports == output["artifacts"],
        "VaC 程序版本、审查意见或报告不一致",
    )
    config = json.loads(run["plan_snapshot_json"])[step["step_index"]]
    for item, request, report in zip(checks, requests, reports, strict=True):
        actual = request["data"]
        expected = compile_program(item["request"]) if config.get("ontology") else item["request"]
        check(
            request["report_id"] == report
            and request["criterion_id"] == item["criterion_id"]
            and actual.get("review_digest") == digest
            and encode({k: actual.get(k) for k in ("steps", "expect")}) == encode(expected),
            "VaC 执行步骤、断言或验收项与已审程序不一致",
        )
        if "targets" in item:
            bound = actual["bindings"]
            check(
                bound["package"] == config["package"]
                and bound["screen"] == item["screen"]
                and bound["targets"] == item["targets"],
                "VaC 执行目标与已审程序不一致",
            )


def check_output(db: Connection, run: Row, step: Row, output: StepOutput) -> list[str]:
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
    criteria_ids = {c["id"] for c in json.loads(step["input_json"])["acceptance_criteria"]}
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
            failures = {r["report_id"]: r["criterion_id"] for r in reports if r["result"] == "fail"}
            check_failure(output, records, failures)
    return covered


def accept_step_result(
    db: Connection,
    run: Row,
    step: Row,
    output: StepOutput,
) -> tuple[str, tuple[str, PlanStep] | None]:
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
    return db.execute("SELECT status FROM verification_runs WHERE id=?", (run["id"],)).fetchone()[0], waiting


def _list_attempts(db: Connection, run_id: str) -> list[dict[str, object]]:
    """按创建顺序还原每次尝试的输入、结果和覆盖项。

    Args:
        db: 工作台读取事务。
        run_id: 已按任务核对的运行 ID。

    Returns:
        还原 JSON 字段后的尝试记录。
    """
    rows = db.execute("SELECT * FROM verification_steps WHERE run_id=? ORDER BY rowid", (run_id,))
    attempts = []
    for row in rows:
        item = dict(row)
        for key in ("input", "output", "covered_ac"):
            item[key] = json.loads(item.pop(key + "_json") or "null")
        attempts.append(item)
    return attempts


def _list_artifacts(db: Connection, run_id: str) -> list[dict[str, object]]:
    """核对摘要后只内联小型记录，截图和原始日志另行按任务读取。

    Args:
        db: 工作台读取事务。
        run_id: 已按任务核对的运行 ID。

    Returns:
        证据元数据、允许内联的内容或损坏标记。
    """
    artifacts = []
    for artifact_row in db.execute(
        """SELECT id,attempt_id,kind,mime_type,summary,summary_error,digest,commit_id,
            tool,success,created_at,length(content) AS size,
            CASE WHEN kind IN ('vac_request','vac_step','vac_report','vac_error','device_session',
                               'review_criteria','review_draft','review_decision','review_preflight','review_evidence',
                               'review_proposal','review_diagnosis')
                 THEN content END AS detail FROM verification_artifacts
            WHERE run_id=? ORDER BY rowid""",
        (run_id,),
    ):
        item = dict(artifact_row)
        content = item.pop("detail")
        if content is not None:
            if hashlib.sha256(content).hexdigest() == item["digest"]:
                item["detail"] = json.loads(content)
            else:
                item["damaged"] = True
        artifacts.append(item)
    return artifacts


def build_verification_snapshot(
    db: Connection,
    task_id: str,
    run_id: str | None = None,
) -> VerificationSnapshot:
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
    data: VerificationSnapshot = {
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
    data["run"] = _build_run_view(db, task, run_id or history[0]["id"], criteria_revision, plan_revision)
    return data


def _build_run_view(
    db: Connection,
    task: Row,
    run_id: str,
    criteria_revision: int,
    plan_revision: int,
) -> RunView:
    """组装选中运行的历史快照，标记过期状态并去掉内部设备和授权配置。

    Args:
        db: 与工作台清单共用的读事务。
        task: 当前任务。
        run_id: 要查看的验证运行。
        criteria_revision: 当前验收清单版本。
        plan_revision: 当前验证方案版本。

    Returns:
        带尝试记录和材料列表的运行详情。

    Raises:
        ValueError: 指定运行不属于当前任务。
    """
    row = db.execute(
        "SELECT * FROM verification_runs WHERE task_id=? AND id=?",
        (task["id"], run_id),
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
    return {
        "id": row["id"],
        "status": row["status"],
        "error": row["error"],
        "stale": stale,
        "commits": json.loads(row["repo_commits_json"]),
        "skipped": context.get("skipped", []),
        "attempts": _list_attempts(db, row["id"]),
        "criteria": context["acceptance_criteria"],
        "prompts": {s["id"]: s["instructions"] for s in plan_snapshot if s["role"] != "human"},
        "reviewPrompts": {s["id"]: s["review_instructions"] for s in plan_snapshot if "review_instructions" in s},
        "builderPrompts": {s["id"]: s["builder_instructions"] for s in plan_snapshot if "builder_instructions" in s},
        "testPaths": context.get("test_paths"),
        "steps": [
            {
                k: v
                for k, v in s.items()
                if k
                not in (
                    "instructions",
                    "tools",
                    "vac",
                    "runtime",
                    "builder_instructions",
                    "ontology_scope",
                    "review_instructions",
                )
            }
            for s in plan_snapshot
        ],
        "artifacts": _list_artifacts(db, row["id"]),
    }


def save_plan(db: Connection, task_id: str, clean: list[PlanStep], revision: int | None) -> None:
    """核对任务和计划版本后替换计划。

    Args:
        db: 当前事务。
        task_id: 所属任务。
        clean: 已校验的节点。
        revision: 用户编辑时的版本，省略时沿用当前版本。

    Raises:
        ValueError: 任务已锁定或版本过期。
    """
    ensure_editable(db, task_id)
    _, version = get_plan(db, task_id)
    check(revision is None or revision == version, "测试计划已变化，请刷新")
    db.execute(
        "INSERT OR REPLACE INTO verification_plans VALUES(?,?,?,?)",
        (task_id, encode(clean), version + 1, now()),
    )


def save_summary(
    db: Connection,
    attempt: str,
    ref: str,
    summary: str | None,
    error: str | None,
) -> None:
    """更新指定尝试的材料摘要。

    Args:
        db: 当前事务。
        attempt: 节点尝试 ID。
        ref: 材料 ID。
        summary: 成功生成的摘要。
        error: 生成失败时的说明。
    """
    db.execute(
        """UPDATE verification_artifacts SET summary=?,summary_error=?
                  WHERE id=? AND attempt_id=?""",
        (summary, error, ref, attempt),
    )


def development_message(db: Connection, task_id: str) -> Row | None:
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
    plan_snapshot: list[PlanStep],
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


def start_steps(db: Connection, task_id: str, run_id: str, context: dict[str, object]) -> None:
    """保存本轮上下文并推进到首个节点。

    Args:
        db: 创建运行的事务。
        task_id: 受测任务。
        run_id: 刚创建的运行。
        context: 验收与交接快照。
    """
    db.execute(
        "UPDATE verification_runs SET context_json=? WHERE id=?",
        (encode(context), run_id),
    )
    advance_run(db, get_latest_run(db, task_id), 0)


def claim_step(db: Connection, run_id: str | None = None) -> VerificationJob | None:
    """原子领取一个待执行节点，共享设备时限制在指定运行内。

    Args:
        db: 调度事务。
        run_id: 设备交接的运行 ID，普通调度时不限制。

    Returns:
        领取的节点，没有候选或已被领取时返回 None。
    """
    row = db.execute(
        """SELECT s.*,v.task_id,v.plan_snapshot_json FROM verification_steps s
                      JOIN verification_runs v ON s.run_id=v.id WHERE s.status='pending'
                      AND v.status='running' AND (? IS NULL OR v.id=?) ORDER BY s.rowid LIMIT 1""",
        (run_id, run_id),
    ).fetchone()
    if not row:
        return None
    claimed = db.execute(
        "UPDATE verification_steps SET status='running',started_at=? WHERE id=? AND status='pending'",
        (now(), row["id"]),
    ).rowcount
    if not claimed:
        return None
    return VerificationJob(**dict(row))


def record_error(db: Connection, job: VerificationJob | Row, attempt: str, error: Exception) -> bool:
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


def record_session(db: Connection, attempt: str, session: str, turn: str | None) -> None:
    """保存验证节点的原生会话回执。

    Args:
        db: 当前事务。
        attempt: 节点尝试 ID。
        session: 后端会话。
        turn: 原生回合，发送前为空。
    """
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


def is_human_step_submitted(db: Connection, task_id: str, attempt_id: str, step_id: str) -> bool:
    """检查指定的人工验收尝试是否已提交，供调用方忽略重复提交。

    Args:
        db: 当前事务的数据库连接。
        task_id: 受测任务 ID。
        attempt_id: 本次尝试的记录 ID。
        step_id: 计划中的节点 ID。

    Returns:
        该任务下的指定人工节点尝试已完成时返回 True。
    """
    return (
        db.execute(
            """SELECT 1 FROM verification_steps s
        JOIN verification_runs v ON s.run_id=v.id WHERE v.task_id=? AND s.id=? AND s.step_id=?
        AND s.role='human' AND s.status='completed'""",
            (task_id, attempt_id, step_id),
        ).fetchone()
        is not None
    )


def finish_inconclusive(db: Connection, run_id: str) -> None:
    """在创建新运行的同一事务中结束待定运行，保留原结论。

    Args:
        db: 新一轮验证的启动事务。
        run_id: 待解除占用的旧运行标识。

    Raises:
        ValueError: 原运行已经结束或不再是待定状态。
    """
    check(
        db.execute(
            """UPDATE verification_runs SET finished_at=? WHERE id=? AND status='inconclusive'
                     AND finished_at IS NULL""",
            (now(), run_id),
        ).rowcount,
        "待定验证已变化，请刷新",
    )


def read_handoff(
    db: Connection,
    task_id: str,
    run: Row,
    key: str,
    attempt: str,
    *,
    own_evidence_only: bool = False,
) -> Row | None:
    """仅向当前节点提供自身记录和本仓库已交接的材料。

    Args:
        db: 当前事务。
        task_id: 任务编号。
        run: 当前验证运行。
        key: 材料 ID。
        attempt: 当前尝试 ID。
        own_evidence_only: 编写和审查限定本次执行证据，排除角色记录及上游材料。

    Returns:
        允许读取的材料，未授权或不存在时返回 None。
    """
    if own_evidence_only:
        return db.execute(
            """SELECT content,mime_type,summary,summary_error FROM verification_artifacts
               WHERE task_id=? AND run_id=? AND id=? AND attempt_id=? AND kind NOT GLOB 'review_*'""",
            (task_id, run["id"], key, attempt),
        ).fetchone()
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


def advance_version(db: Connection, commits: dict[str, str], run: Row) -> None:
    """写入补测后重新核对的受测提交。

    Args:
        db: 当前事务。
        commits: 每个仓库的提交 ID。
        run: 被更新的运行。
    """
    db.execute(
        "UPDATE verification_runs SET repo_commits_json=? WHERE id=?",
        (encode(commits), run["id"]),
    )


def ready_repositories(db: Connection, task: Row) -> dict[str, Row]:
    """读取已准备的仓库，调用方仍需检查当前授权。

    Args:
        db: 当前事务。
        task: 受测任务。

    Returns:
        仓库 ID 到申请记录的映射。
    """
    return {
        r["repo_id"]: r
        for r in db.execute(
            "SELECT * FROM repository_requests WHERE task_id=? AND status='ready'",
            (task["id"],),
        )
    }
