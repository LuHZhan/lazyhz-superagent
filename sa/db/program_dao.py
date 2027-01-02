"""从同一次尝试的宿主记录复核程序批准、证据和结果。"""

import hashlib
import json
from sqlite3 import Connection, Row

from ..verification.programs.evidence import Report, result_for, verify_receipts
from ..verification.programs.manifest import Program, verify
from ..verification.protocol import PlanStep, StepOutput, check, encode, nonempty, program_digest


def evidence_version(run: Row, step: Row) -> str:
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


def get_approved_program(db: Connection, run: Row, step: Row, *, sandbox: bool) -> tuple[dict[str, object], str]:
    """只从当前节点的执行前审查记录恢复程序，不使用上次结果或事后诊断。

    Args:
        db: 当前事务。
        run: 原验证运行。
        step: 指定的设备测试尝试。
        sandbox: 检查 Python 源码或旧版规则。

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
           AND kind IN ('review_criteria','review_draft','review_decision','review_preflight','vac_request','program_request')
           ORDER BY rowid""",
        (run["task_id"], run["id"], step["id"], evidence_version(run, step)),
    ):
        if row["kind"] in ("vac_request", "program_request"):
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
        and draft["program"].get("source" if sandbox else "checks"),
        "VaC 程序版本或审查意见不一致",
    )
    return draft["program"], digest


def _inputs(run: Row, step: Row) -> tuple[PlanStep, dict[str, str], str]:
    """仅取冻结的验收条件与该节点对应的受测提交。"""
    config = json.loads(run["plan_snapshot_json"])[step["step_index"]]
    check(config["id"] == step["step_id"] and config.get("sandbox") is True, "需要当前的沙箱设备节点")
    criteria = {c["id"]: c["description"] for c in json.loads(step["input_json"])["acceptance_criteria"]}
    return config, criteria, json.loads(run["repo_commits_json"])[config["repository_id"]]


def probe_source(db: Connection, run: Row, step: Row, key: str) -> dict[str, object]:
    """提交和复跑使用同一查询，限制为当前尝试和受测提交的完整试跑。"""
    row = db.execute(
        """SELECT content,digest FROM verification_artifacts
           WHERE id=? AND task_id=? AND run_id=? AND attempt_id=? AND commit_id=?
           AND kind='program_probe' AND tool='sandbox_run' AND success=1""",
        (key, run["task_id"], run["id"], step["id"], evidence_version(run, step)),
    ).fetchone()
    check(row and hashlib.sha256(row["content"]).hexdigest() == row["digest"], "需要当前尝试真实完成的试跑编号")
    return json.loads(row["content"])


def approved(db: Connection, run: Row, step: Row) -> tuple[Program, str]:
    """读取独立审批的最终版本，必须能找到同一尝试真实试跑的源代码。"""
    config, criteria, commit = _inputs(run, step)
    program, digest = get_approved_program(db, run, step, sandbox=True)
    selected = verify(program, config, criteria, commit, digest)
    trial = probe_source(db, run, step, selected["probe_id"])
    check(
        trial["source"] == selected["source"]
        and not trial["receipt"]["error"]
        and set(trial["receipt"]["checks"]) == set(criteria),
        "试跑和获批的源代码不一致或未完整运行",
    )
    return selected, digest


def check_result(db: Connection, run: Row, step: Row, version: str, output: StepOutput) -> None:
    """只承认正式运行，排除探索截图、旧报告以及诊断意见。"""
    config, criteria, _ = _inputs(run, step)
    rows = list(
        db.execute(
            """SELECT id,kind,content,digest,tool FROM verification_artifacts
       WHERE task_id=? AND run_id=? AND attempt_id=? AND commit_id=?
       AND kind IN ('program_request','program_device','program_report') ORDER BY rowid""",
            (run["task_id"], run["id"], step["id"], version),
        )
    )
    check(rows and rows[-1]["kind"] == "program_report" and rows[-1]["tool"] == "program_report", "缺少正式报告")
    for row in rows:
        check(hashlib.sha256(row["content"]).hexdigest() == row["digest"], "正式证据摘要不匹配")
    final = rows[-1]
    report: Report = json.loads(final["content"])
    if report["digest"]:
        program, digest = approved(db, run, step)
        check(
            rows[0]["kind"] == "program_request"
            and json.loads(rows[0]["content"]) == {"digest": digest}
            and digest == report["digest"] == program_digest(program),
            "审批与执行摘要不匹配",
        )
        check(all(row["kind"] == "program_device" for row in rows[1:-1]), "正式报告需要唯一执行请求")
        raw = {r["id"]: (r["tool"], r["content"], r["digest"]) for r in rows[1:-1]}
        verify_receipts(report["receipt"], raw, config["device_actions"])
    else:
        check(len(rows) == 1 and report["receipt"]["error"] and output["result"] == "inconclusive", "未审批无法判定")
    check(result_for(final["id"], report, criteria) == output, "程序结论与机器报告不符")
