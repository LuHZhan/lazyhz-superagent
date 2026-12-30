"""VaC 使用 SA 的原始记录作为依据，报告引用一次调用内的全部记录。"""

import hashlib
import json
from collections.abc import Callable, Iterable, Mapping
from sqlite3 import Row
from typing import NamedTuple, TypedDict, cast
from uuid import uuid4

from .program import GESTURES, ensure_acceptance
from .VaCIR import (
    AcceptanceSpec,
    AssertionResult,
    CheckReport,
    EvidenceRecord,
    ExecutedStep,
    ReportSummary,
    VaCIR,
    Verdict,
)
from .VaCOracle import VaCOracle


class StoredEvidence(NamedTuple):
    """按证据 ID 索引的记录类型和原始内容。"""

    kind: str
    data: Mapping[str, object]


class VaCEvidenceManager:
    """每次核验持有一个报告编号，原始依据随执行持久化。"""

    def __init__(
        self, criterion_id: str, write: Callable[[str, EvidenceRecord | CheckReport, str | None], str]
    ) -> None:
        """绑定验收项和当前尝试的写入函数。

        Args:
            criterion_id: 当前已确认的验收项编号。
            write: 保存一条记录并返回存储编号，报告使用预分配的编号。
        """
        self.criterion_id = criterion_id
        self.write = write
        self.report_id = str(uuid4())
        self.references: list[str] = []

    def begin(self, plan: VaCIR) -> None:
        """在首个设备操作前保留计划，未完成的调用也能追溯。

        Args:
            plan: 已通过整体验证的请求。
        """
        self.save("request", plan)

    def save(self, kind: str, data: Mapping[str, object]) -> str:
        """立即保存一份原始依据。

        Args:
            kind: 请求、操作、界面、步骤或异常。
            data: 本次采集到的内容。

        Returns:
            SA 分配的原始记录编号。
        """
        record: EvidenceRecord = {
            "report_id": self.report_id,
            "criterion_id": self.criterion_id,
            "data": data,
        }
        evidence_id = self.write("vac_" + kind, record, None)
        self.references.append(evidence_id)
        return evidence_id

    def finish(
        self,
        history: list[ExecutedStep],
        assertions: list[AssertionResult],
        verdict: Verdict,
        reason: str,
    ) -> ReportSummary:
        """保存完整报告，将业务判定与工具调用状态分开。

        Args:
            history: 已执行行为与逐步回执。
            assertions: 有序的逐条判定。
            verdict: 本次验收项的整体结论。
            reason: 前提不成立的原因，正常采集时为空。

        Returns:
            供测试流程汇总的报告摘要，完整报告可按 report_id 读取。
        """
        summary = reason or "，".join(
            f"{item['target']}.{item['property']} 预期 {json.dumps(item['expected'])}，实测 {json.dumps(item['observed'])}"
            for item in assertions
        )
        report_summary: ReportSummary = {
            "report_id": self.report_id,
            "criterion_id": self.criterion_id,
            "result": verdict,
            "summary": summary,
        }
        report: CheckReport = {
            **report_summary,
            "steps": history,
            "assertions": assertions,
            "references": self.references,
        }
        self.write("vac_report", report, self.report_id)
        return report_summary


def _verify_report_evidence(report: CheckReport, originals: dict[str, StoredEvidence]) -> None:
    """核对证据归属和步骤顺序，使用报告记录的实测值重新计算判定。

    Args:
        report: 当前尝试的判定报告。
        originals: 按记录编号索引的本次调用原始材料。

    Raises:
        ValueError: 引用缺失、错配或判定与固定请求不符。
    """
    evidence_ids = report["references"]
    if not evidence_ids or evidence_ids != list(originals) or originals[evidence_ids[0]].kind != "vac_request":
        raise ValueError("VaC 原始依据缺失或归属不符")

    # 首条记录必须是预检后的请求。存储内容可能损坏，先核对后续遍历依赖的结构。
    request = originals[evidence_ids[0]].data
    if (
        not isinstance(request, dict)
        or not request.get("steps")
        or not request.get("expect")
        or not isinstance(request["steps"], list)
        or not isinstance(request["expect"], list)
    ):
        raise ValueError("VaC 原始请求缺少步骤或断言")
    plan = cast(VaCIR, request)
    executed_steps = report["steps"]
    planned_steps = plan["steps"]
    if len(executed_steps) > len(planned_steps):
        raise ValueError("VaC 步骤引用与请求不符")

    for executed, planned in zip(executed_steps, planned_steps):
        step_record = originals.get(executed["ref"])
        if (
            step_record is None
            or step_record.kind != "vac_step"
            or executed != {**planned, "ref": executed["ref"]}
            or step_record.data["step"] != planned
        ):
            raise ValueError("VaC 步骤引用与请求不符")

    if report["result"] != "inconclusive" and (
        len(executed_steps) != len(planned_steps) or originals[evidence_ids[-1]].kind != "vac_source"
    ):
        raise ValueError("VaC 缺少步骤或最终依据")

    observations = {(item["target"], item["property"]): item["observed"] for item in report["assertions"]}
    if VaCOracle.compare(plan["expect"], observations) != (report["result"], report["assertions"]):
        raise ValueError("VaC 断言和判定不一致")


class EvidenceEntry(TypedDict):
    """引用本次核验记录的验收依据。"""

    criterion_id: str | None
    expected: str
    observed: str
    references: list[str]


class ReportReview(TypedDict):
    """核对 VaC 报告所需的结论与验收依据。"""

    result: Verdict
    evidence: list[EvidenceEntry]


def _check_spec_evidence(
    report: CheckReport,
    originals: dict[str, StoredEvidence],
    spec: AcceptanceSpec | None,
    version: int | None,
) -> None:
    """核对已确认规格、项目版本和按顺序保存的实际手势。

    Args:
        report: 已通过原始记录校验的本次报告。
        originals: 按操作顺序保存的报告依据。
        spec: 该验收项在当前节点确认的规格。
        version: 启动时冻结的项目版本。

    Raises:
        ValueError: 缺少规格，版本变化，或手势与现场回执不一致。
    """
    request = originals[report["references"][0]].data
    if version is not None and request.get("ontology", {}).get("version") != version:
        raise ValueError("VaC 请求与冻结的项目知识版本不符")
    if not spec or request.get("bindings", {}).get("spec") != spec:
        raise ValueError("VaC 报告与已确认的独立验收规格不符")
    ensure_acceptance(cast(VaCIR, request), spec)
    gestures = []
    for step in report["steps"]:
        if step["action"] not in GESTURES:
            continue
        detail = originals[step["ref"]].data["detail"]
        if step["action"] != "back" and detail.get("target") != step["target"]:
            raise ValueError("VaC 手势目标与计划不一致")
        coordinates = [] if step["action"] == "back" else detail.get("coordinates")
        gestures.append({"action": step["action"], "coordinates": coordinates})
    receipts = [r.data.get("arguments") for r in originals.values() if r.kind == "vac_receipt"]
    if gestures != receipts:
        raise ValueError("VaC 手势或坐标与设备回执不一致")


def _verified_reports(
    rows: Iterable[Row],
    criteria: set[str],
    specs: dict[str, AcceptanceSpec] | None,
    knowledge_version: int | None,
) -> dict[str, CheckReport]:
    """先核对摘要、验收项和原始记录，再将完整报告交给结论校验。

    Args:
        rows: 当前尝试和代码版本下的全部 VaC 记录。
        criteria: 本次允许核验的验收项。
        specs: 已确认的验收规格，非本体模式为空。
        knowledge_version: 冻结的项目知识版本。

    Returns:
        按报告编号索引的完整报告。

    Raises:
        ValueError: 摘要异常、记录错配或存在未完成的核验。
    """
    reports: dict[str, CheckReport] = {}
    evidence_by_check: dict[tuple[str, str], dict[str, StoredEvidence]] = {}
    for row in rows:
        if hashlib.sha256(row["content"]).hexdigest() != row["digest"]:
            raise ValueError("VaC 记录摘要不匹配")
        record = json.loads(row["content"])
        report_id = record["report_id"]
        criterion_id = record["criterion_id"]
        if criterion_id not in criteria:
            raise ValueError("VaC 验收项不属于本次清单")
        if row["kind"] == "vac_report":
            if row["id"] != report_id:
                raise ValueError("VaC 报告编号不符")
            reports[report_id] = record
        else:
            originals = evidence_by_check.setdefault((report_id, criterion_id), {})
            originals[row["id"]] = StoredEvidence(row["kind"], record["data"])

    reviewed = set()
    for report_id, report in reports.items():
        originals = evidence_by_check.pop((report_id, report["criterion_id"]), {})
        _verify_report_evidence(report, originals)
        if specs is not None:
            key = report["criterion_id"]
            if key in reviewed:
                raise ValueError("同一验收规格存在重复报告")
            reviewed.add(key)
            _check_spec_evidence(report, originals, specs.get(key), knowledge_version)
    if evidence_by_check:
        raise ValueError("存在未完成的 VaC 核验")
    return reports


def review_reports(
    rows: Iterable[Row],
    output: ReportReview,
    criteria: set[str],
    *,
    specs: dict[str, AcceptanceSpec] | None = None,
    knowledge_version: int | None = None,
) -> None:
    """从存储核对整个尝试，防止只引用通过的记录。

    Args:
        rows: SA 按任务、运行、尝试和版本过滤的 VaC 记录，按写入顺序排列。
        output: 已通过通用节点协议的输出。
        criteria: 本次固定验收项编号。
        specs: 已确认的验收规格，非本体模式为空。
        knowledge_version: 启动时冻结的项目知识版本。

    Raises:
        ValueError: 记录不完整、验收项错配或节点结论与报告冲突。
    """
    reports = _verified_reports(rows, criteria, specs, knowledge_version)
    results = {report["result"] for report in reports.values()}
    if output["result"] == "pass" and results != {"pass"}:
        raise ValueError("真实测试通过需要本次全部 VaC 核验通过")
    if "fail" in results and output["result"] != "fail":
        raise ValueError("不能忽略本次失败的 VaC 核验")
    for entry in output["evidence"]:
        matched = [reports[ref] for ref in entry["references"] if ref in reports]
        if any(report["criterion_id"] != entry["criterion_id"] for report in matched):
            raise ValueError("VaC 报告与举证验收项不符")
        if output["result"] == "pass" and not matched:
            raise ValueError("每个已测验收项都需要本次 VaC 判定报告")
