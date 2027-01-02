"""编写和审查使用独立会话，执行后的意见只能附加到未通过的报告。"""

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TypedDict, cast

from ...db import verification_dao as dbs
from ...tasks.materials import TaskMaterials
from ...workers.runtime import VaCPhase, WorkerInput
from ...workers.worker import Worker
from ..protocol import check, encode, nonempty
from ..sessions import VerificationSessions
from ..tools import TestTools

MAX_DRAFTS = 3


@dataclass(frozen=True)
class Participant:
    """固定角色与独立的任务输入。只有会话记录器可以更新本角色的 threadId。"""

    worker: Worker
    task: WorkerInput


class Decision(TypedDict):
    """模型只允许回复对指定版本的意见。"""

    digest: str
    decision: str
    reason: str


def decision_for(reply: Mapping[str, object], digest: str, allowed: tuple[str, ...]) -> Decision:
    """拒绝替换程序、伪造结论、引用其他版本或使用其他阶段的决定。"""
    check(
        set(reply) == {"decision", "digest", "reason"}
        and reply["digest"] == digest
        and reply["decision"] in allowed
        and nonempty(reply["reason"]),
        "审查决定无效或程序摘要不一致",
    )
    return cast(Decision, reply)


class ReviewSession:
    """将独立检查点、有限次修订、一次执行与可选诊断明确分开。"""

    def __init__(self, sessions: VerificationSessions, materials: TaskMaterials, tools: TestTools) -> None:
        """在同一可取消的验证尝试下管理两个角色。"""
        self.sessions, self.materials, self.tools = sessions, materials, tools
        self.config = tools.config
        self.session_owners: dict[str, str] = {}

    def _save(self, phase: str, actor: Participant, data: Mapping[str, object]) -> None:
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
        actor: Participant,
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
            check(owner == task["workerId"], "编写和审查不能共用会话")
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
        check(response.kind == "result" and task.get("threadId"), "需要完整的角色回复")
        data = json.loads(response.text)
        check(isinstance(data, dict), "角色须返回 JSON 对象")
        return data

    def _collect_criteria(self, reviewer: Participant) -> None:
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
