"""Tester 可自主探索。Reviewer 只批准代码，机器结果不开放修改。"""

from ...errors import BackendError
from ..programs.evidence import Report
from ..programs.registry import ProgramRegistry
from ..protocol import StepOutput, program_digest
from .reviewer import MAX_DRAFTS, Participant, ReviewSession, decision_for


class ProgramDesign(ReviewSession):
    """按独立检查点、试跑、审批和正式执行推进一次设备验证。"""

    def run(self) -> StepOutput:
        """审核前可多次试跑，审批后只启动一次全新沙箱。"""
        registry = ProgramRegistry(self.tools)
        with self.sessions.worker(self.tools.task_id, self.tools.attempt, self.config["instructions"], self.tools) as (
            worker,
            task,
        ):
            task["vacRole"] = "writer"
            writer = Participant(worker, task)
            reviewer = Participant(*self.sessions.reviewer(task, self.config["review_instructions"]))
            self._collect_criteria(reviewer)
            task["attachments"], task["inputImages"] = self.materials.worker_input(self.tools.task_id)
            self.tools.probe = registry.probe
            try:
                digest, reason = self._submit(registry, writer, reviewer)
            finally:
                self.tools.probe = None
            with self.tools.device_lock:
                result, report = registry.finish(digest, reason)
            if digest and result["result"] != "pass":
                self._diagnose(reviewer, result, report)
            return result

    def _submit(self, registry: ProgramRegistry, writer: Participant, reviewer: Participant) -> tuple[str, str]:
        """每次变更都要重新试跑并重新审查。"""
        inputs = self._build_inputs()
        inputs["device_actions"] = self.config["device_actions"]
        feedback = ""
        for revision in range(1, MAX_DRAFTS + 1):
            submission = self._ask(writer, "write", {**inputs, "revision": revision, "feedback": feedback})
            try:
                program, receipt = registry.select(submission)
            except ValueError as exc:
                feedback = str(exc)
                self._save("preflight", writer, {"reason": feedback})
                continue
            digest = program_digest(program)
            draft = {"revision": revision, "digest": digest, "program": program}
            self._save("draft", writer, draft)
            reply = self._ask(reviewer, "review", {**draft, "trial": receipt})
            decision = decision_for(reply, digest, ("execute", "changes_requested", "inconclusive"))
            self._save("decision", reviewer, decision)
            feedback = decision["reason"]
            if decision["decision"] == "execute":
                return digest, feedback
            if decision["decision"] == "inconclusive":
                break
        return "", feedback

    def _diagnose(self, reviewer: Participant, result: StepOutput, report: Report) -> None:
        """仅对失败或证据不足附加意见，诊断错误不覆盖机器报告。"""
        refs = (*result["artifacts"], *(str(e["ref"]) for e in report["receipt"]["events"]))
        digest = report["digest"]
        try:
            reply = self._ask(reviewer, "diagnosis", report, evidence=refs)
            opinion = decision_for(reply, digest, ("product_defect", "test_defect", "inconclusive"))
        except (BackendError, OSError, ValueError) as exc:
            opinion = {"digest": digest, "decision": "unavailable", "reason": f"诊断未完成（{type(exc).__name__}）"}
        self._save("diagnosis", reviewer, {**opinion, "reports": result["artifacts"]})
