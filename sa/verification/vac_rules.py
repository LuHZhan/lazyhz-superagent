"""AI 只编写检查。SA 绑定应用与动作，整批预检后独立执行并汇总结论。"""

from pathlib import Path

from ..vac.VaCBindings import LINKS, READS, check_bindings
from .protocol import check, nonempty

# 默认只允许按控件定位的行为，不开放原始坐标、无目标返回键或设备命令。
BUILTIN_ACTIONS = sorted(READS | LINKS.keys() | {"tap_element", "press_back"})
CAPABILITIES = Path(__file__).resolve().parents[1] / "vac"


def read_capability(key: str, preset: dict | None = None) -> str:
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
        actions = {name for name in actions if name not in LINKS or
                   any(LINKS[name] in target for target in preset["targets"].values())}
    assertions = {"visible"}
    if "read_position" in actions:
        assertions.add("position_unchanged")
    allowed = actions | assertions
    if key == "index":
        lines = (CAPABILITIES / "capabilities.md").read_text(encoding="utf8").splitlines()
        return "\n".join(line for line in lines if not line.startswith("- `") or line.split("`")[1] in allowed)
    check(isinstance(key, str) and key in allowed, "未知或未授权的 VaC 能力")
    folder = "actions" if key in actions else "assertions"
    return (CAPABILITIES / folder / f"{key}.md").read_text(encoding="utf8")


def bind_rules(payload: dict, step: dict, criteria: list[str]) -> list[tuple[str, dict, dict]]:
    """绑定本次规则。整批完成结构、目标、动作与断言检查后才允许操作设备。"""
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
        if step.get("skill"):
            check(set(item) == fields, "不能改写所选 Skill 的控件或授权")
            config = step["vac"]
        else:
            check(set(item) == fields | {"screen", "targets"}, "VaC 需要页面标记和目标，不能指定应用或授权")
            targets = item["targets"]
            check(isinstance(targets, dict) and 1 <= len(targets) <= 64, "VaC 需要 1–64 个控件")
            config = {"package": step["package"], "actions": BUILTIN_ACTIONS,
                      "screen": item["screen"], "targets": targets}
            check_bindings(config, ["device_ui_tree", "device_action"])
            config["dynamic"] = True
            for spec in targets.values():
                selector = spec.get("id", spec.get("description"))
                check(len(selector) <= 512 and selector == selector.strip(), "控件标识过长或有首尾空白")
                if ":" in spec.get("id", ""):
                    check(selector.startswith(step["package"] + ":id/"), "控件 ID 超出受测应用")
        result.append((item["criterion_id"], config, item["request"]))
    return result


def build_result(reports: list[dict], criteria: dict[str, str]) -> dict:
    """只按本次报告生成节点结论。失败优先，缺证待定，其余未测试项留给全链汇总。"""
    evidence, tested, refs = [], set(), []
    for report in reports:
        key = report["criterion_id"]
        tested.add(key)
        refs.append(report["report_id"])
        evidence.append({"criterion_id": key, "expected": criteria[key], "observed": report["summary"],
                         "references": [report["report_id"]]})
    outcomes = {r["result"] for r in reports}
    verdict = "fail" if "fail" in outcomes else "inconclusive" if "inconclusive" in outcomes else "pass"
    summary = "\n".join(f"{r['criterion_id']} {r['summary']}" for r in reports)
    uncertainty = None
    if verdict == "inconclusive":
        uncertainty = {"reason": summary, "references": refs, "resume_condition": "核对页面标记、控件和场景前提后重新验证"}
    return {"result": verdict, "description": f"VaC 核验了 {len(tested)} 个验收项", "summary": summary,
            "evidence": evidence, "artifacts": refs, "uncovered": [k for k in criteria if k not in tested],
            "uncertainty": uncertainty}
