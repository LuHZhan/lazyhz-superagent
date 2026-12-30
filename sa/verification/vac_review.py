"""两名独立 Worker 通过受限 JSON 协议交接。仅宿主可以启动已审程序。"""

import hashlib
import json
from typing import TYPE_CHECKING

from ..db import verification_dao as dbs
from ..db.store import identifier
from ..errors import BackendError
from ..workers.worker import Worker
from .protocol import check, encode, nonempty, role_prompt
from .tools import TestTools
from .vac_rules import build_result

if TYPE_CHECKING:
    from .engine import Verification

MAX_DRAFTS = 3


def _digest(program: dict) -> str:
    """摘要覆盖完整有序测试步骤、绑定和断言。"""
    return hashlib.sha256(encode(program).encode()).hexdigest()


def _decision(reply: dict, digest: str, allowed: tuple[str, ...]) -> str:
    """审查意见只能针对当前版本，禁止夹带替换代码或结论。"""
    check(set(reply) == {"decision", "digest", "reason"} and reply["digest"] == digest
          and reply["decision"] in allowed and nonempty(reply["reason"]), "VaC 审查决定无效或程序摘要不一致")
    return reply["decision"]


class VaCReview:
    """一次尝试内保留独立的编写和审查会话，不共享对话记录。"""

    def __init__(self, engine: "Verification", tools: TestTools) -> None:
        """绑定同一冻结任务、版本与受控工具。"""
        self.engine, self.tools = engine, tools
        self.job, self.config = tools.job, tools.config
        self.sessions: dict[str, str] = {}

    def _save(self, phase: str, task: dict, data: dict) -> None:
        """保存独立审查记录。与用于验收的 vac_* 原始证据分开。"""
        with self.engine.store.transaction() as db:
            run, _ = self.tools._active(db)
            dbs.save_artifact(db, run, self.tools.attempt, "review_" + phase, encode({
                "phase": phase, "worker": task["workerId"], "session": task["threadId"], **data,
            }), tool=task["vacRole"], mime="application/json")

    def _ask(self, worker: Worker, task: dict, payload: dict) -> dict:
        """只接受本角色的 JSON 输出，每回合重新核验运行与仓库版本。"""
        def record(session: str, turn: str | None = None) -> None:
            """拒绝任一 Worker 复用另一角色的会话。"""
            owner = self.sessions.setdefault(session, task["workerId"])
            check(owner == task["workerId"], "VaC 编写和审查不能共用会话")
            self.engine._record_turn(task, session, turn)

        with self.engine.store.transaction() as db:
            self.tools._active(db)
        task["vacPhase"] = payload["phase"]
        response = worker.execute(task, encode(payload), record)
        check(not self.tools.execution_error, self.tools.execution_error or "设备核验失败")
        with self.engine.store.transaction() as db:
            run, _ = self.tools._active(db)
        check(self.engine.verify_version(self.tools.task_id, run) == self.tools.repos, "仓库权限已变化")
        check(response.kind == "result" and task.get("threadId"), "VaC 需要完整的角色回复")
        data = json.loads(response.text)
        check(isinstance(data, dict), "VaC 角色须返回 JSON 对象")
        return data

    def run(self) -> dict:
        """分别创建 Worker，使用同一个可取消的注册表管理生命周期。"""
        with self.engine.worker(self.tools.task_id, self.tools.attempt, self.config["instructions"], self.tools) as pair:
            writer, author = pair
            author["vacRole"] = "writer"
            reviewer = dict(author, workerId=identifier(), vacRole="reviewer",
                            verificationPrompt=self.config.get("review_instructions") or role_prompt("vac_reviewer"))
            with self.engine.guard:
                critic = self.engine.active[self.tools.attempt].get(reviewer)
            context = json.loads(self.job["input_json"])
            inputs = {k: context[k] for k in ("role", "acceptance_criteria", "repositories", "package",
                                                "repository_id", "supplements") if k in context}
            if self.tools.ontology:
                inputs["ontology"] = self.tools.ontology.manifest()
            if self.config.get("vac"):
                inputs["preset"] = self.config["vac"]
            points = self._ask(critic, reviewer, {"phase": "criteria", "acceptance_criteria": [
                {"id": key, "description": text} for key, text in self.tools.criteria.items()
            ]})
            review = points.get("points")
            check(isinstance(review, dict) and set(review) == set(self.tools.criteria)
                  and all(isinstance(row, list) and row and all(nonempty(p) for p in row) for row in review.values()),
                  "Reviewer 必须独立列出每个验收项的检查点")
            self._save("criteria", reviewer, {"points": review})
            author["attachments"], author["inputImages"] = self.engine.service.materials.worker_input(self.tools.task_id)
            feedback = ""
            for revision in range(1, MAX_DRAFTS + 1):
                program = self._ask(writer, author, {**inputs, "phase": "write", "revision": revision,
                                                      "feedback": feedback})
                digest = _digest(program)
                self._save("draft", author, {"revision": revision, "digest": digest, "program": program})
                try:
                    prepared = self.tools.prepare_rules(program)
                except ValueError as error:
                    feedback = f"SA 预检未通过，{error}"
                    self._save("preflight", author, {"digest": digest, "reason": feedback})
                    if revision == MAX_DRAFTS:
                        raise
                    continue
                reply = self._ask(critic, reviewer, {**inputs, "phase": "review", "digest": digest,
                                                     "revision": revision, "program": program})
                decision = _decision(reply, digest, ("execute", "changes_requested", "inconclusive"))
                self._save("decision", reviewer, reply)
                feedback = reply["reason"]
                if decision == "changes_requested":
                    continue
                if decision == "inconclusive":
                    break
                check(prepared and digest == _digest(program), "禁止执行空程序或审查后变更的程序")
                self.tools.review_digest = digest
                with self.tools.device_lock:
                    reports = [execute() for execute in prepared]
                result = build_result(reports, self.tools.criteria)
                if result["result"] in ("fail", "inconclusive"):
                    self._diagnose(critic, reviewer, digest, result)
                return result
            return self.tools.run_rules({"checks": [], "reason": feedback})

    def _diagnose(self, critic: Worker, reviewer: dict, digest: str, result: dict) -> None:
        """只为未通过的检查记录诊断意见，禁止修改机器判定或重新执行。

        Args:
            critic: 独立审查会话的 Worker。
            reviewer: 已完成执行前审批的身份。
            digest: 该批已审程序的摘要。
            result: Runtime 的原始节点输出，只读。
        """
        reports = []
        evidence_ids = []
        with self.engine.store.transaction() as db:
            run, _ = self.tools._active(db)
            for ref in result["artifacts"]:
                row = dbs.read_handoff(db, self.tools.task_id, run, ref, self.tools.attempt)
                check(row and row["mime_type"] == "application/json", "缺少本次 VaC 设备报告")
                report = json.loads(row["content"])
                if report["result"] == "pass":
                    continue
                evidence_ids.extend([report["report_id"], *report["references"]])
                reports.append({key: report[key] for key in ("report_id", "criterion_id", "result", "steps",
                                                             "assertions", "summary")})
        check(reports, "缺少需要诊断的 VaC 报告")
        reviewer["diagnosisRefs"] = evidence_ids
        try:
            reply = self._ask(critic, reviewer, {"phase": "diagnosis", "digest": digest, "reports": reports})
            _decision(reply, digest, ("product_defect", "test_defect", "inconclusive"))
        except (BackendError, OSError, ValueError) as error:
            # 模型不可用或回复不合规时，保留已有机器结果。取消与授权仍由宿主复查。
            reply = {"decision": "unavailable", "digest": digest,
                     "reason": f"诊断未完成（{type(error).__name__}），请查看原始设备报告"}
        self._save("diagnosis", reviewer, reply | {"reports": [r["report_id"] for r in reports]})
