"""编写和审查使用独立会话，执行后的意见只能附加到未通过的报告。"""

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TypedDict, cast

from ..db import verification_dao as dbs
from ..errors import BackendError
from ..tasks.materials import TaskMaterials
from ..vac.VaCIR import CheckReport, ReportSummary
from ..workers.runtime import VaCPhase, WorkerInput
from ..workers.worker import Worker
from .protocol import StepOutput, check, encode, nonempty, program_digest, role_prompt
from .sessions import VerificationSessions
from .tools import TestTools
from .vac_rules import build_result

MAX_DRAFTS = 3


@dataclass(frozen=True)
class _Participant:
    """固定角色与独立的任务输入。只有会话记录器可以更新本角色的 threadId。"""

    worker: Worker
    task: WorkerInput


@dataclass(frozen=True)
class _Approved:
    """审批绑定的程序摘要与已通过整批预检的检查。"""

    digest: str
    checks: tuple[Callable[[], ReportSummary], ...]


class _Decision(TypedDict):
    """模型只允许回复对指定版本的意见。"""

    digest: str
    decision: str
    reason: str


def _decision(reply: Mapping[str, object], digest: str, allowed: tuple[str, ...]) -> _Decision:
    """拒绝替换程序、伪造结论、引用其他版本或使用其他阶段的决定。"""
    check(
        set(reply) == {"decision", "digest", "reason"}
        and reply["digest"] == digest
        and reply["decision"] in allowed
        and nonempty(reply["reason"]),
        "VaC 审查决定无效或程序摘要不一致",
    )
    return cast(_Decision, reply)


class VaCReview:
    """将独立检查点、有限次修订、一次执行与可选诊断明确分开。"""

    def __init__(self, sessions: VerificationSessions, materials: TaskMaterials, tools: TestTools) -> None:
        """在同一可取消的验证尝试下管理两个角色。"""
        self.sessions, self.materials, self.tools = sessions, materials, tools
        self.config = tools.config
        self.session_owners: dict[str, str] = {}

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

    def _save(self, phase: str, actor: _Participant, data: Mapping[str, object]) -> None:
        """将角色记录与设备证据分开保存，不让其他角色读到会话内容。"""
        task = actor.task
        with self.sessions.store.transaction() as db:
            run, _ = self.tools.get_active_attempt(db)
            dbs.save_artifact(
                db,
                run,
                self.tools.attempt,
                "review_" + phase,
                encode(
                    {
                        "phase": phase,
                        "worker": task["workerId"],
                        "session": task["threadId"],
                        **data,
                    }
                ),
                tool=task["vacRole"],
                mime="application/json",
            )

    def _ask(
        self,
        actor: _Participant,
        phase: VaCPhase,
        payload: Mapping[str, object],
        *,
        evidence: tuple[str, ...] = (),
    ) -> dict[str, object]:
        """在回合前后核对授权，阶段和证据范围仅在当前回合生效。

        Args:
            actor: 当前角色，记录回执时更新其会话编号。
            phase: 本回合允许的操作阶段。
            payload: 已裁剪的模型输入。
            evidence: 诊断阶段允许读取的报告与原始记录编号。

        Returns:
            需由当前阶段继续校验的 JSON 对象。
        """
        task = actor.task

        def record(session: str, turn: str | None = None) -> None:
            """拒绝任一 Worker 复用另一角色的会话。"""
            owner = self.session_owners.setdefault(session, task["workerId"])
            check(owner == task["workerId"], "VaC 编写和审查不能共用会话")
            self.sessions.record_turn(task, session, turn)

        with self.sessions.store.transaction() as db:
            self.tools.get_active_attempt(db)
        current: WorkerInput = {**task, "vacPhase": phase}
        if phase == "diagnosis":
            current["diagnosisRefs"] = list(evidence)
        response = actor.worker.execute(current, encode({**payload, "phase": phase}), record)
        check(not self.tools.execution_error, self.tools.execution_error or "设备核验失败")
        with self.sessions.store.transaction() as db:
            run, _ = self.tools.get_active_attempt(db)
        check(self.tools.engine.verify_version(self.tools.task_id, run) == self.tools.repos, "仓库权限已变化")
        check(response.kind == "result" and task.get("threadId"), "VaC 需要完整的角色回复")
        data = json.loads(response.text)
        check(isinstance(data, dict), "VaC 角色须返回 JSON 对象")
        return data

    def _collect_criteria(self, reviewer: _Participant) -> None:
        """审查者先独立列出检查点，本回合只提供用户确认的验收项。"""
        items = [{"id": key, "description": text} for key, text in self.tools.criteria.items()]
        reply = self._ask(reviewer, "criteria", {"acceptance_criteria": items})
        points = reply.get("points")
        check(
            isinstance(points, dict)
            and set(points) == set(self.tools.criteria)
            and all(isinstance(row, list) and row and all(nonempty(p) for p in row) for row in points.values()),
            "Reviewer 必须独立列出每个验收项的检查点",
        )
        self._save("criteria", reviewer, {"points": points})

    def _build_inputs(self) -> dict[str, object]:
        """只传递本次节点可见的信息和知识清单。"""
        context = json.loads(self.tools.job["input_json"])
        allowed = ("role", "acceptance_criteria", "repositories", "package", "repository_id", "supplements")
        inputs = {key: context[key] for key in allowed if key in context}
        if self.tools.ontology:
            inputs["ontology"] = self.tools.ontology.manifest()
        if self.config.get("vac"):
            inputs["preset"] = self.config["vac"]
        return inputs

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
