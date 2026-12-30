"""AI 只编写检查。SA 绑定应用与动作，整批预检后独立执行并汇总结论。"""

from pathlib import Path

from ..vac.program import compile_program
from ..vac.VaCBindings import LINKS, DeviceBindings
from ..vac.VaCEvidenceManager import EvidenceEntry
from ..vac.VaCIR import ReportSummary, Verdict
from .protocol import PlanStep, StepOutput, Uncertainty, check, nonempty
from .vac_ontology import VaCOntologySnapshot
from .vac_targets import BUILTIN_ACTIONS, bind_targets

CAPABILITIES = Path(__file__).resolve().parents[1] / "vac"


def read_capability(key: str, preset: DeviceBindings | None = None) -> str:
    """按内置能力和节点授权读取索引或一项说明，不接受文件路径。

    Args:
        key: index 或内置动作、断言标识。
        preset: 所选 Skill 的冻结配置。草稿和未选 Skill 的节点使用平台索引。

    Returns:
        当前可用能力的 Markdown 索引或单项说明。

    Raises:
        ValueError: 标识未知或当前节点不可用。
    """
    actions = set(BUILTIN_ACTIONS)
    if preset:
        actions.intersection_update(preset["actions"])
        actions = {
            name
            for name in actions
            if name not in LINKS or any(LINKS[name] in target for target in preset["targets"].values())
        }
    assertions = {"visible"}
    if not preset:
        assertions.update({"selected", "lower_half", "same_label", "appeared"})
    if "read_position" in actions:
        assertions.add("position_unchanged")
    allowed = actions | assertions
    if key == "index":
        lines = (CAPABILITIES / "capabilities.md").read_text(encoding="utf8").splitlines()
        return "\n".join(line for line in lines if not line.startswith("- `") or line.split("`")[1] in allowed)
    check(isinstance(key, str) and key in allowed, "未知或未授权的 VaC 能力")
    folder = "actions" if key in actions else "assertions"
    return (CAPABILITIES / folder / f"{key}.md").read_text(encoding="utf8")


def bind_rules(
    payload: dict[str, object],
    step: PlanStep,
    criteria: list[str],
    ontology: VaCOntologySnapshot | None = None,
) -> list[tuple[str, DeviceBindings, dict[str, object]]]:
    """按当前节点的定位方式选定控件，留给驱动预检后再执行。

    Args:
        payload: Tester 生成的规则列表或缺口。
        step: 冻结的 VaC 节点，可能包含项目 Skill。
        criteria: 本次已确认的验收项编号。
        ontology: SA 固定的项目版本和验收规格。

    Returns:
        依次包含验收项编号、驱动绑定与原始检查请求的列表。没有可执行项时返回空列表。

    Raises:
        ValueError: 规则缺少依据，或模型尝试覆盖绑定和权限。
    """
    check(not step.get("ontology") or ontology is not None, "本体尚未发布，不能直接提交控件")
    check(isinstance(payload, dict) and isinstance(payload.get("checks"), list), "VaC 需要 checks 规则列表")
    checks = payload["checks"]
    if not checks:
        check(set(payload) == {"checks", "reason"} and nonempty(payload["reason"]), "缺少可执行规则时须说明原因")
        return []
    check(set(payload) == {"checks"} and len(checks) <= 32, "VaC 只接受最多 32 个检查，不能提交结论或权限")
    result = []
    for item in checks:
        check(isinstance(item, dict) and item.get("criterion_id") in criteria, "验收项不在本次确认清单内")
        fields = {"criterion_id", "request"}
        request = item.get("request")
        if ontology is not None:
            check(set(item) == fields, "本体模式由 SA 绑定控件，不接受 Tester 改写")
            check(all(key != item["criterion_id"] for key, _, _ in result), "同一规格不能重复执行")
            config = ontology.bindings_for(item["criterion_id"])
            request = compile_program(request)
        elif step.get("skill"):
            check(set(item) == fields, "不能改写所选 Skill 的控件或授权")
            config = step["vac"]
        else:
            check(set(item) == fields | {"screen", "targets"}, "VaC 需要页面标记和目标，不能指定应用或授权")
            config = bind_targets(step["package"], item["screen"], item["targets"])
        result.append((item["criterion_id"], config, request))
    return result


def build_result(reports: list[ReportSummary], criteria: dict[str, str]) -> StepOutput:
    """从本次报告生成节点结论，失败优先，缺证待定。

    Args:
        reports: 已执行的检查报告摘要。
        criteria: 本次验收项及其描述。

    Returns:
        逐项附有报告引用的结论，未测试项留给全链汇总。
    """
    evidence: list[EvidenceEntry] = []
    tested, refs = set(), []
    for report in reports:
        key = report["criterion_id"]
        tested.add(key)
        refs.append(report["report_id"])
        evidence.append(
            {
                "criterion_id": key,
                "expected": criteria[key],
                "observed": report["summary"],
                "references": [report["report_id"]],
            }
        )
    outcomes = {r["result"] for r in reports}
    verdict: Verdict = "fail" if "fail" in outcomes else "inconclusive" if "inconclusive" in outcomes else "pass"
    summary = "\n".join(f"{r['criterion_id']} {r['summary']}" for r in reports)
    uncertainty: Uncertainty | None = None
    if verdict == "inconclusive":
        uncertainty = {
            "reason": summary,
            "references": refs,
            "resume_condition": "核对页面标记、控件和场景前提后重新验证",
        }
    return {
        "result": verdict,
        "description": f"VaC 核验了 {len(tested)} 个验收项",
        "summary": summary,
        "evidence": evidence,
        "artifacts": refs,
        "uncovered": [k for k in criteria if k not in tested],
        "uncertainty": uncertainty,
    }
