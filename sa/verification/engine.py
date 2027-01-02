"""协调验收条件、计划、验证启动、执行和人工确认。"""

from __future__ import annotations

import json
from contextlib import AbstractContextManager
from functools import partial
from pathlib import Path
from sqlite3 import Connection, Row
from typing import TYPE_CHECKING

from ..db import ontology_dao
from ..db import verification_dao as dbs
from ..db.store import identifier
from ..errors import BackendError
from ..execution.docker import DockerExecutor
from ..observability import trace_emit_safe
from ..ontology.semantics import KnowledgeManifest, ensure_domains
from ..workers.runtime import WorkerInput
from ..workers.tools import WorkerTools
from ..workers.worker import Worker
from . import mumu
from .criteria import CriteriaDraft
from .environment import VerificationEnvironment
from .execution import VerificationExecution
from .ontology_session import OntologyBuilder, get_ontology_scope, prepare_domains
from .plans import RepositoryPlans, selections
from .protocol import (
    Criterion,
    CriterionDraft,
    PlanStep,
    check,
    encode,
    nonempty,
    plan,
    role_prompt,
    skills,
)
from .reports import ReportSummary, summarize, trace_step
from .sessions import VerificationSessions, get_bound_attempt
from .startup import VerificationStartup
from .tools import TestTools
from .views import CommitPreview, VerificationViews, VerifiedCandidate
from .workspace import Candidate

if TYPE_CHECKING:
    from ..tasks.service import TaskService
    from ..tasks.workspace_tools import WorkspaceTools


class Verification:
    def __init__(self, service: TaskService, root: Path, workspace: WorkspaceTools | None) -> None:
        """为本地服务建立验证执行器并回收中断的设备资源。

        Args:
            service: 任务服务。
            root: Skill 目录。
            workspace: 已授权的工作区工具。
        """
        self.service, self.store = service, service.store
        self.workspace, self.root = workspace, root
        self.sessions = VerificationSessions(self.store, service.workers)
        self.environment = VerificationEnvironment(self.store, service.workspaces, workspace, root)
        self.plans = RepositoryPlans(root, service.workspaces, workspace, self.sessions.get_busy_instances)
        self.views = VerificationViews(self.environment, self.plans, self.sessions)
        if workspace is not None and isinstance(workspace.executor, DockerExecutor):
            mumu.recover(workspace.executor)

    @property
    def closed(self) -> bool:
        """返回验证服务是否已停止接收新会话。"""
        return self.sessions.closed

    def get_waiting_attempts(self) -> set[str]:
        """返回正在等待设备的尝试，供任务列表展示。"""
        return self.sessions.get_waiting_attempts()

    def select_plans(self, task_id: str, groups: list[dict[str, str]], revision: int) -> None:
        """保存按仓库分组的选择，空选择不会创建验证运行。

        Args:
            task_id: 任务编号。
            groups: 有序的仓库与方案选择。
            revision: 用户开始编辑时的计划版本。

        Raises:
            ValueError: 权限、方案或草稿版本失效。
        """
        with self.store.transaction() as db:
            dbs.ensure_editable(db, task_id)
            scope = self.environment.get_scope(db, task_id)
        check(type(revision) is int, "缺少计划版本")
        steps = self.plans.resolve(*scope, groups)
        with self.store.transaction() as db:
            check(scope == self.environment.get_scope(db, task_id), "任务仓库已变化，请刷新")
            dbs.save_plan(db, task_id, steps, revision)

    def view(self, task_id: str, run_id: str | None = None) -> dbs.VerificationSnapshot:
        """组装任务验证视图，历史记录沿用冻结配置。

        Args:
            task_id: 任务编号。
            run_id: 指定历史运行，缺省时展示当前计划。

        Returns:
            工作台需要的计划、运行和证据信息。
        """
        return self.views.view(task_id, run_id)

    def initialize_domains(
        self,
        task_id: str,
        domains: list[str],
        previous: dict[str, int | None],
    ) -> dict[str, int]:
        """单独构建公共领域，模型只接收公共资料，不读取任何项目源码。

        Args:
            task_id: 用户打开项目知识的任务。
            domains: 明确勾选的领域名称。
            previous: 工作台显示的各领域版本。

        Returns:
            每个领域的发布版本。
        """
        ensure_domains(domains)
        check(
            isinstance(previous, dict)
            and previous.keys() == set(domains)
            and all(v is None or type(v) is int and v > 0 for v in previous.values()),
            "请核对所选领域的基线版本",
        )
        with self.store.transaction() as db:
            dbs.ensure_editable(db, task_id)
            check(self.environment.get_scope(db, task_id)[1], "没有获准读取的项目仓库")
            check(
                all(ontology_dao.get_latest(db, "domain", name) == previous[name] for name in domains),
                "领域基线版本已变化，请刷新",
            )
        documents = prepare_domains(self, task_id, previous)
        with self.store.transaction() as db:
            dbs.ensure_editable(db, task_id)
            check(self.environment.get_scope(db, task_id)[1], "没有获准读取的项目仓库")
            return ontology_dao.publish_domains(db, documents, previous)

    def maintain_ontology(
        self,
        task_id: str,
        repository_id: str,
        domains: list[str],
        previous: int | None,
        focus: str = "",
    ) -> KnowledgeManifest:
        """按工作台显式请求维护一份项目知识，不创建测试运行或设备会话。

        Args:
            task_id: 任务编号。
            repository_id: 已交接的仓库标识。
            domains: 本次选择的领域依赖。
            previous: 工作台看到的项目基线版本，首次为 None。
            focus: 可选的构建关注范围。

        Returns:
            本次发布的项目版本与依赖清单。

        Raises:
            ValueError: 仓库、基线或候选校验失败。
        """
        builder = OntologyBuilder(self, task_id, repository_id)
        return builder.build(domains, previous, focus)

    def ensure_ontology_scope(self, db: Connection, task_id: str, config: PlanStep) -> None:
        """对照冻结的项目身份复核知识查询和设备操作权限。

        Args:
            db: 当前验证事务。
            task_id: 已绑定本次节点的任务。
            config: 启动时冻结的节点与仓库身份。

        Raises:
            ValueError: 项目、仓库登记或读取授权发生变化。
        """
        key = config["repository_id"]
        project, catalog = self.environment.get_scope(db, task_id)
        check(
            key in catalog and get_ontology_scope(project, catalog[key]) == config["ontology_scope"],
            "项目知识归属或仓库权限发生变化",
        )

    def verified_candidate(self, task_id: str) -> VerifiedCandidate:
        """只向交付方提供仍有效的已验证版本，不执行交付。

        Args:
            task_id: 需要核对的开发任务。

        Returns:
            任务、通过的运行标识和仓库提交。

        Raises:
            ValueError: 当前版本未通过或验证结果已经过期。
        """
        return self.views.verified_candidate(task_id)

    def read_artifact(self, task_id: str, key: str) -> Row | None:
        """读取指定任务下的一项材料。

        Args:
            task_id: 工作台当前任务。
            key: 证据 ID。

        Returns:
            原始内容和媒体类型，未找到时返回 None。
        """
        with self.store.transaction() as db:
            return dbs.read_artifact(db, task_id, key)

    def list_skills(self) -> list[dict[str, object]]:
        """列出已安装的方法，省略正文和设备绑定。

        Returns:
            可在工作台选择的 Skill 元数据。
        """
        return [
            {k: entry[k] for k in ("id", "name", "roles", "tools", "requires_device")}
            for entry in skills(self.root).values()
            if entry["enabled"]
        ]

    def save_plan(self, task_id: str, steps: list[PlanStep], revision: int | None = None) -> None:
        """仅更新已有的旧版独立计划，新任务通过仓库方案选择节点。

        Args:
            task_id: 任务编号。
            steps: 旧版自定义步骤。
            revision: 当前计划版本。

        Raises:
            ValueError: 没有可编辑的旧计划或节点配置无效。
        """
        clean = plan(steps, skills(self.root))
        with self.store.transaction() as db:
            saved, _ = dbs.get_plan(db, task_id)
            check(saved and not selections(saved), "请通过仓库方案调整本次选择")
            dbs.save_plan(db, task_id, clean, revision)

    def save_criteria_draft(self, task_id: str, items: list[Criterion], *, revision: int | None = None) -> None:
        """保存验收草稿，已确认的清单将回到草稿状态。

        Args:
            task_id: 所属任务 ID。
            items: 全部验收项，允许为空。
            revision: 读取时的清单版本，省略时使用当前版本。

        Raises:
            ValueError: 清单不可编辑、版本过期或验收项无效。
        """
        with self.store.transaction() as db:
            dbs.save_criteria_draft(db, task_id, items, revision=revision)

    def confirm_criteria(self, task_id: str, items: list[Criterion], *, revision: int | None = None) -> None:
        """确认当前清单，测试由调用方另行启动。

        Args:
            task_id: 所属任务 ID。
            items: 本次待确认的全部验收项，至少一条。
            revision: 读取时的清单版本，省略时使用当前版本。

        Raises:
            ValueError: 清单不可编辑、版本过期、清单为空或验收项无效。
        """
        with self.store.transaction() as db:
            dbs.confirm_criteria(db, task_id, items, revision=revision)

    def worker(
        self,
        task_id: str,
        attempt: str,
        prompt: str,
        tools: WorkerTools | None = None,
    ) -> AbstractContextManager[tuple[Worker, WorkerInput]]:
        """每次创建独立的身份及 Runtime，退出时关闭会话并释放占用。

        Args:
            task_id: 验证所属任务。
            attempt: 正在处理的尝试，供取消和记录会话使用。
            prompt: 当前角色的指令。
            tools: 该角色可用的工具，不传时禁止调用工具。

        Returns:
            管理独立 Worker 和本轮输入的上下文管理器。
        """
        return self.sessions.worker(task_id, attempt, prompt, tools)

    def draft(self, task_id: str) -> list[CriterionDraft]:
        """读取需求并在独立会话中生成验收建议，不写入任务。

        Args:
            task_id: 当前可编辑任务。

        Returns:
            由原始材料及图片提炼的验收条件，不包含能力标注。

        Raises:
            ValueError: 当前不可编辑或模型输出无效。
        """
        with self.store.transaction() as db:
            dbs.ensure_editable(db, task_id)
            source = dbs.build_requirement(db, dbs.get_task_row(db, task_id))
        draft = CriteriaDraft()
        with self.worker(task_id, identifier(), role_prompt("criteria"), draft) as (worker, task):
            task["attachments"], task["inputImages"] = self.service.materials.worker_input(task_id)
            output = worker.execute(task, encode(source), lambda *_: None)
            check(output.kind == "result" and nonempty(output.text), "未生成有效的验收清单")
            return draft.items(output.text)

    def summarize(
        self,
        task_id: str,
        attempt: str,
        ref: str,
        content: str,
    ) -> ReportSummary:
        """将已保存的长报告分段交给无工具的独立会话，再记录摘要或失败原因。

        Args:
            task_id: 报告所属任务。
            attempt: 必须持续有效的节点尝试。
            ref: 原始报告的记录编号。
            content: 已持久化的报告全文。

        Returns:
            原文引用、字符数和摘要，生成失败时摘要为 None 并附提示。
        """
        return summarize(self.sessions, task_id, attempt, ref, content)

    def preview_commits(self, task_id: str) -> CommitPreview:
        """确认前读取所选仓库的版本，不启动 Worker 或创建运行。

        Args:
            task_id: 任务编号。

        Returns:
            受测版本、草稿版本号、未选仓库和当前被占用的设备。

        Raises:
            ValueError: 计划为空、未交接或工作区状态无效。
        """
        return self.views.preview_commits(task_id)

    def start(
        self,
        task_id: str,
        expected_revision: int | None = None,
        expected_plan: int | None = None,
        expected_commits: dict[str, str] | None = None,
        *,
        clarify_run_id: str | None = None,
        clarification: str = "",
        knowledge_versions: dict[str, int] | None = None,
    ) -> str:
        """绑定开发交接，在 Git 操作前后复核计划、授权及任务输入。

        Args:
            task_id: 当前任务。
            expected_revision: 已确认的验收清单版本。
            expected_plan: 已确认的计划版本。
            expected_commits: 分仓库确认页展示的受测版本。
            clarify_run_id: 需要补充说明的待定运行。
            clarification: 带给新一轮各节点的澄清。
            knowledge_versions: 工作台确认时显示的仓库知识版本。

        Returns:
            新建的验证运行 ID。

        Raises:
            ValueError: 计划、授权、版本或交接条件不再满足。
        """
        startup = VerificationStartup(self.environment, self.plans, self.service.materials, self.service.trace)
        return startup.start(
            task_id,
            expected_revision,
            expected_plan,
            expected_commits,
            clarify_run_id=clarify_run_id,
            clarification=clarification,
            knowledge_versions=knowledge_versions,
        )

    @staticmethod
    def bound(db: Connection, task_id: str, attempt: str, status: str) -> tuple[Row, Row]:
        """在读写结果前核对当前运行和尝试仍然有效。

        Args:
            db: 当前事务。
            task_id: 受测任务。
            attempt: 尝试 ID。
            status: 当前操作要求的尝试状态。

        Returns:
            运行与尝试两条记录。

        Raises:
            ValueError: 已取消、被后续尝试取代或状态已变化。
        """
        return get_bound_attempt(db, task_id, attempt, status)

    def verify_version(self, task_id: str, run: Row) -> dict[str, Candidate]:
        """核对本次验证涉及的仓库及其最新受测版本。

        Args:
            task_id: 任务编号。
            run: 本次验证运行。

        Returns:
            仍匹配的候选仓库。

        Raises:
            ValueError: 仓库授权失效或受测版本已改变。
        """
        return self.environment.verify_version(task_id, run)

    def claim(self) -> dbs.VerificationJob | None:
        """在短事务内领取下一次验证尝试。

        Returns:
            已领取的节点，没有待执行节点时返回 None。
        """
        with self.store.transaction() as db:
            return dbs.claim_step(db)

    def execute(self, job: dbs.VerificationJob) -> None:
        """连续设备节点在同一调度线程中交接。每次只领取本次运行的下一步。

        Args:
            job: 已由调度器领取的节点。
        """
        execution = VerificationExecution(
            self.environment,
            self.sessions,
            self.service.materials,
            partial(TestTools, self),
            self.service.trace,
        )
        execution.execute(job)

    def cancel(self, task_id: str, run_id: str) -> None:
        """撤销当前运行，提交状态后停止仍在执行的 Worker 和容器。

        Args:
            task_id: 受测任务。
            run_id: 用户操作时看到的运行 ID。

        Raises:
            ValueError: 运行已经结束或被替换。
        """
        with self.store.transaction() as db:
            run = dbs.get_latest_run(db, task_id)
            check(run and run["id"] == run_id, "验证运行已变化")
            attempt = dbs.get_latest_attempt(db, run_id)["id"]
        with self.sessions.wait_for_writes(attempt), self.store.transaction() as db:
            check(
                dbs.is_verification_locked(db, task_id) and dbs.get_latest_run(db, task_id)["id"] == run_id,
                "验证已结束",
            )
            current = dbs.get_latest_attempt(db, run_id)
            dbs.cancel_run(db, run_id)
        if current["status"] == "waiting_human":
            config = json.loads(run["plan_snapshot_json"])[current["step_index"]]
            trace_step(self.service.trace, task_id, current, config, "cancelled")
        trace_emit_safe(
            self.service.trace,
            "verification.run.finished",
            task_id=task_id,
            run_id=run_id,
            data={"status": "cancelled"},
        )
        if self.sessions.stop_worker(attempt):
            self.workspace.executor.stop_task(attempt)

    def step_action(self, task_id: str, key: str, action: str, data: dict[str, object]) -> None:
        """复核受测提交后保存人工结论，同一次尝试重复提交时保持幂等。

        Args:
            task_id: 受测任务。
            key: 计划中的节点 ID。
            action: 目前支持人工提交。
            data: 工作台传入的尝试、结论和证据。

        Raises:
            ValueError: 节点、提交或证据不符合要求。
        """
        check(action == "human-submit", "不支持节点重试，请从编码测试重新验证")
        attempt = data.get("attemptId")
        check(nonempty(attempt), "需要当前节点的尝试 ID")
        with self.store.transaction() as db:
            run = dbs.get_latest_run(db, task_id)
            step = dbs.get_latest_attempt(db, run["id"]) if run else None
            if dbs.is_human_step_submitted(db, task_id, attempt, key):
                return
            check(step and step["step_id"] == key and step["id"] == attempt, "节点或尝试已失效")
            self.bound(db, task_id, attempt, "waiting_human")
        config = json.loads(run["plan_snapshot_json"])[step["step_index"]]
        try:
            self.verify_version(task_id, run)
        except (ValueError, OSError, BackendError) as error:
            with self.store.transaction() as db:
                failed = dbs.record_error(db, step, attempt, error)
            if failed:
                trace_step(self.service.trace, task_id, step, config, "failed_execution", "failed")
            raise
        with self.plans.edit_lock, self.store.transaction() as db:
            if dbs.is_human_step_submitted(db, task_id, attempt, key):
                return
            check(
                dbs.get_latest_run(db, task_id) == run and dbs.get_latest_attempt(db, run["id"]) == step, "节点已变化"
            )
            self.bound(db, task_id, attempt, "waiting_human")
            situation = data.get("evidence")
            check(nonempty(situation) and data.get("result") in ("pass", "fail"), "需要人工结论和实际验收依据")
            ref = dbs.save_artifact(db, run, attempt, "human_record", situation, tool="human")
            items = json.loads(step["input_json"])["acceptance_criteria"]
            covered = data.get("covered", [])
            check(
                isinstance(covered, list) and covered and all(k in [i["id"] for i in items] for k in covered),
                "请选择实测项",
            )
            evidence = [
                {"criterion_id": i["id"], "expected": i["description"], "observed": situation, "references": [ref]}
                for i in items
                if i["id"] in covered
            ]
            state, waiting = dbs.accept_step_result(
                db,
                run,
                step,
                {
                    "result": data["result"],
                    "description": situation,
                    "summary": situation,
                    "evidence": evidence,
                    "artifacts": [ref],
                    "uncertainty": None,
                    "uncovered": [i["id"] for i in items if i["id"] not in covered],
                },
            )
        trace_step(self.service.trace, task_id, step, config, data["result"], state, waiting)

    def close(self) -> None:
        """停止接收新会话，关闭所有活动验证 Worker。"""
        self.sessions.close()
