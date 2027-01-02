"""编写和审查使用独立会话，执行后的意见只能附加到未通过的报告。"""

import json
from collections.abc import Callable
from dataclasses import dataclass

from ..db import verification_dao as dbs
from ..errors import BackendError
from ..vac.VaCIR import CheckReport, ReportSummary
from .design.reviewer import MAX_DRAFTS, ReviewSession
from .design.reviewer import Decision as _Decision
from .design.reviewer import Participant as _Participant
from .design.reviewer import decision_for as _decision
from .protocol import StepOutput, check, program_digest, role_prompt
from .vac_rules import build_result


@dataclass(frozen=True)
class _Approved:
    """审批绑定的程序摘要与已通过整批预检的检查。"""

    digest: str
    checks: tuple[Callable[[], ReportSummary], ...]


class VaCReview(ReviewSession):
    """将独立检查点、有限次修订、一次执行与可选诊断明确分开。"""

    def run(self) -> StepOutput:
        """仅执行获批的程序，返回 Runtime 的原始结论。"""
        with self.sessions.worker(
            self.tools.task_id,
            self.tools.attempt,
            self.config["instructions"],
            self.tools,
        ) as (worker, task):
            task["vacRole"] = "writer"
            writer = _Participant(worker, task)
            prompt = self.config.get("review_instructions") or role_prompt("vac_reviewer")
            reviewer = _Participant(*self.sessions.reviewer(task, prompt))
            self._collect_criteria(reviewer)
            task["attachments"], task["inputImages"] = self.materials.worker_input(self.tools.task_id)
            approved = self._review_drafts(writer, reviewer)
            if isinstance(approved, str):
                return self.tools.run_rules({"checks": [], "reason": approved})

            with self.tools.device_lock:
                reports = [execute() for execute in approved.checks]
            result = build_result(reports, self.tools.criteria)
            if result["result"] in ("fail", "inconclusive"):
                self._diagnose(reviewer, approved.digest, result)
            return result

    def _review_drafts(self, writer: _Participant, reviewer: _Participant) -> _Approved | str:
        """仅在预检或审查阶段允许修订，整个循环不发出设备操作。

        Returns:
            获批的检查批次，或无法批准的原因。

        Raises:
            ValueError: 审查回复无效、程序被改动或最终草稿仍无法通过预检。
        """
        inputs = self._build_inputs()
        feedback = ""
        for revision in range(1, MAX_DRAFTS + 1):
            program = self._ask(writer, "write", {**inputs, "revision": revision, "feedback": feedback})
            digest = program_digest(program)
            draft = {"revision": revision, "digest": digest, "program": program}
            self._save("draft", writer, draft)
            try:
                prepared = self.tools.prepare_rules(program, digest=digest)
            except ValueError as error:
                feedback = f"SA 预检未通过，{error}"
                self._save("preflight", writer, {"digest": digest, "reason": feedback})
                if revision == MAX_DRAFTS:
                    raise
                continue

            reply = self._ask(reviewer, "review", {**inputs, **draft})
            decision = _decision(reply, digest, ("execute", "changes_requested", "inconclusive"))
            self._save("decision", reviewer, decision)
            feedback = decision["reason"]
            if decision["decision"] == "changes_requested":
                continue
            if decision["decision"] == "inconclusive":
                return feedback
            check(prepared and digest == program_digest(program), "禁止执行空程序或审查后变更的程序")
            return _Approved(digest, tuple(prepared))
        return feedback

    def _diagnose(self, reviewer: _Participant, digest: str, result: StepOutput) -> None:
        """只读未通过项，诊断意见单独保存，既不改判也不重试操作。"""
        reports = []
        evidence_ids = []
        with self.sessions.store.transaction() as db:
            run, _ = self.tools.get_active_attempt(db)
            for ref in result["artifacts"]:
                row = dbs.read_handoff(db, self.tools.task_id, run, ref, self.tools.attempt, own_evidence_only=True)
                check(row and row["mime_type"] == "application/json", "缺少本次 VaC 设备报告")
                report: CheckReport = json.loads(row["content"])
                if report["result"] == "pass":
                    continue
                evidence_ids.extend([report["report_id"], *report["references"]])
                reports.append(
                    {
                        key: report[key]
                        for key in ("report_id", "criterion_id", "result", "steps", "assertions", "summary")
                    }
                )
        check(reports, "缺少需要诊断的 VaC 报告")
        try:
            reply = self._ask(
                reviewer, "diagnosis", {"digest": digest, "reports": reports}, evidence=tuple(evidence_ids)
            )
            opinion = _decision(reply, digest, ("product_defect", "test_defect", "inconclusive"))
        except (BackendError, OSError, ValueError) as error:
            # 模型不可用或回复不合规时保留机器结果。取消与授权仍由宿主复查。
            opinion = _Decision(
                decision="unavailable",
                digest=digest,
                reason=f"诊断未完成（{type(error).__name__}），请查看原始设备报告",
            )
        self._save("diagnosis", reviewer, {**opinion, "reports": [r["report_id"] for r in reports]})
