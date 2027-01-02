"""测试结果完全由宿主计算。Reviewer 的诊断不参与判定。"""

import hashlib
from collections.abc import Mapping
from typing import TypedDict

from ...devices.gateway import ACTIONS, OBSERVE
from ..protocol import StepOutput, check, nonempty
from .runner import Receipt


class Report(TypedDict):
    """正式报告及其批准来源，空摘要仅用于未能取得批准的待定结果。"""

    digest: str
    receipt: Receipt


def result_for(ref: str, report: Report, criteria: dict[str, str]) -> StepOutput:
    """失败优先，缺失断言、异常退出和未获批准的程序都不能通过。"""
    receipt = report["receipt"]
    checks = receipt["checks"]
    error = receipt["error"]
    if not report["digest"] or set(checks) != set(criteria) or not checks:
        error = error or "未获审批或未覆盖全部验收项"
    evidence = []
    failed = False
    unknown = bool(error)
    if not error:
        for key, expected in criteria.items():
            item = checks[key]
            index = item["through"]
            check(
                type(index) is int
                and 0 < index <= len(receipt["events"])
                and receipt["events"][index - 1]["action"] in OBSERVE,
                "断言没有本次设备观察",
            )
            passed = item["passed"]
            check((type(passed) is bool or passed is None) and nonempty(item["observed"]), "断言记录无效")
            unknown |= passed is None
            failed |= passed is False
            evidence.append(
                {"criterion_id": key, "expected": expected, "observed": item["observed"], "references": [ref]}
            )
    result = "fail" if failed else "inconclusive" if unknown else "pass"
    summary = error or "\n".join(f"{r['criterion_id']} {r['observed']}" for r in evidence)
    return StepOutput(
        result=result,
        summary=summary,
        description="Python 沙箱设备测试",
        evidence=evidence,
        uncovered=list(criteria) if error else [],
        artifacts=[ref],
        uncertainty={"reason": summary, "references": [ref], "resume_condition": "核对起点、证据与审批后再运行"}
        if result == "inconclusive"
        else None,
    )


def verify_receipts(receipt: Receipt, raw: Mapping[str, tuple[str, bytes, str]], allowed: list[str]) -> None:
    """重新计算每个附件的摘要，并逐项核对真实事件、动作和顺序。"""
    events = receipt["events"]
    check([e["ref"] for e in events] == list(raw), "原始回执缺失、重复或顺序改变")
    for event in events:
        action = event["action"]
        kind, content, digest = raw[event["ref"]]
        check(
            action in allowed
            and kind == action
            and len(event["args"]) == ACTIONS[action]
            and hashlib.sha256(content).hexdigest() == digest,
            "原始证据摘要或设备操作不匹配",
        )
        if action == "screenshot":
            check(content.startswith(b"\x89PNG\r\n\x1a\n"), "截图无效")
        if action == "ui_tree":
            check(b"<hierarchy" in content, "界面树无效")
