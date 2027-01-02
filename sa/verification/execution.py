"""执行已领取的验证节点，管理连续设备会话和每次尝试的结果提交。"""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Callable
from contextlib import ExitStack, closing
from dataclasses import dataclass
from sqlite3 import Row
from tempfile import TemporaryDirectory

from ..db import ontology_dao
from ..db import verification_dao as dbs
from ..errors import BackendError
from ..observability import TraceSink
from ..tasks.materials import TaskMaterials
from . import mumu
from .design.tester import ProgramDesign
from .environment import VerificationEnvironment, check_device_plan
from .plans import DEVICE_FIELDS
from .protocol import (
    PlanStep,
    StepOutput,
    check,
    encode,
)
from .reports import trace_step
from .sessions import VerificationSessions, get_bound_attempt
from .tools import Device, TestTools
from .vac_ontology import VaCOntologySnapshot, bind_snapshot
from .vac_review import VaCReview
from .workspace import Candidate

logger = logging.getLogger(__name__)

ToolFactory = Callable[
    [dbs.VerificationJob, dict[str, Candidate], PlanStep, str, threading.Lock, Device | None],
    TestTools,
]


def can_share_session(current: PlanStep, following: PlanStep) -> bool:
    """核对相邻设备节点是否允许保留现场。

    Args:
        current: 正在结束的设备节点。
        following: 计划中紧接的节点。

    Returns:
        仓库、运行时和所有设备配置一致时为 True。
    """
    return all(current[k] == following.get(k) for k in DEVICE_FIELDS | {"repository_id", "runtime"})


@dataclass(frozen=True)
class VerificationExecution:
    """一次调度内只交接符合设备共享条件的连续节点。"""

    environment: VerificationEnvironment
    sessions: VerificationSessions
    materials: TaskMaterials
    build_tools: ToolFactory
    trace: TraceSink | None

    def execute(self, job: dbs.VerificationJob) -> None:
        """连续设备节点在同一调度线程中交接。每次只领取本次运行的下一步。

        Args:
            job: 已由调度器领取的节点。
        """
        task_id = job["task_id"]
        steps: list[PlanStep] = json.loads(job["plan_snapshot_json"])[job["step_index"] :]
        config = steps[0]
        trace_step(self.trace, task_id, job, config, "running")

        def check_active() -> None:
            """交接后使用当前尝试的身份核对取消状态和设备配置。"""
            check(not self.sessions.closed, "验证服务已关闭")
            with self.environment.store.transaction() as db:
                get_bound_attempt(db, task_id, job["id"], "running")
            mumu.check_access(self.environment.root.parent, config)

        try:
            check_device_plan(steps)
            with self.sessions.reserve_device(job, config), ExitStack() as session:
                with self.environment.store.transaction() as db:
                    run, _ = get_bound_attempt(db, task_id, job["id"], "running")
                repos = self.environment.verify_version(task_id, run)
                if "runtime" not in config:
                    output = self._execute_attempt(job, config, repos)
                    self._commit_attempt(job, config, output, share_device=False)
                    return

                check_active()
                session_id = job["id"]
                repo_id = config["repository_id"]
                commit = json.loads(run["repo_commits_json"])[repo_id]
                directory = session.enter_context(TemporaryDirectory(prefix="sa-metro-"))
                device, receipt = session.enter_context(
                    mumu.session(
                        self.environment.workspace.executor,
                        config,
                        session_id,
                        repos[repo_id],
                        commit,
                        directory,
                        check_active,
                    )
                )
                check(receipt["commit_id"] == commit, "设备加载的版本与受测版本不一致")

                for index, config in enumerate(steps):
                    check_active()
                    if index:
                        self.environment.check_resources([config])
                        check(self.environment.verify_version(task_id, run) == repos, "仓库权限已变化")
                        if device.verify:
                            device.verify()
                    run = self._record_device_session(job, receipt, session_id, reused=index > 0)

                    output = self._execute_attempt(job, config, repos, device)
                    share = (
                        output["result"] == "pass"
                        and index + 1 < len(steps)
                        and can_share_session(config, steps[index + 1])
                    )
                    if not share:
                        # 最后一步要等转发和容器成功回收后才能通过。
                        session.close()
                    elif device.verify:
                        device.verify()
                    self.environment.verify_version(task_id, run)
                    run, following = self._commit_attempt(job, config, output, share_device=share)
                    if following is None:
                        break
                    job = following
                    trace_step(self.trace, task_id, job, steps[index + 1], "running")
        except Exception as error:
            self._record_execution_error(job, config, error)
            if not isinstance(error, (BackendError, OSError, ValueError)):
                logger.exception("验证节点发生未预期异常，任务 %s，尝试 %s", task_id, job["id"])

    def _commit_attempt(
        self,
        job: dbs.VerificationJob,
        config: PlanStep,
        output: StepOutput,
        *,
        share_device: bool,
    ) -> tuple[Row, dbs.VerificationJob | None]:
        """提交结果。复用设备时必须在同一事务内领取相邻节点，避免被调度器抢先领取。

        Args:
            job: 已执行的验证尝试。
            config: 当前节点的冻结配置。
            output: 待核验的节点结果。
            share_device: 相邻节点是否共用当前设备会话。

        Returns:
            提交前核对的运行记录和已领取的下一步，不交接时后者为空。

        Raises:
            ValueError: 尝试已失效、结果无效或无法领取相邻节点。
        """
        task_id = job["task_id"]
        following = None
        with self.environment.store.transaction() as db:
            run, step = get_bound_attempt(db, task_id, job["id"], "running")
            state, waiting = dbs.accept_step_result(db, run, step, output)
            if share_device:
                following = dbs.claim_step(db, job["run_id"])
                check(following and following["step_index"] == job["step_index"] + 1, "设备节点交接失败")
        trace_step(self.trace, task_id, job, config, output["result"], state, waiting)
        return run, following

    def _record_device_session(
        self,
        job: dbs.VerificationJob,
        receipt: mumu.DeviceReceipt,
        session_id: str,
        *,
        reused: bool,
    ) -> Row:
        """为每个节点保存独立的设备依据，重用时不重复计入应用重启和资源回收。

        Args:
            job: 当前验证尝试。
            receipt: 本轮设备连接回执。
            session_id: 首个节点的尝试 ID。
            reused: 当前节点是否沿用上一节点的设备。

        Returns:
            写入依据时核对过的运行记录。
        """
        proof = dict(receipt, session_id=session_id, reused=reused)
        if reused:
            proof.update(app_restarted=False, recovered_sessions=0)
        with self.environment.store.transaction() as db:
            run, _ = get_bound_attempt(db, job["task_id"], job["id"], "running")
            dbs.save_artifact(
                db,
                run,
                job["id"],
                "device_session",
                encode(proof),
                tool="device_session",
                mime="application/json",
            )
        return run

    def _record_execution_error(self, job: dbs.VerificationJob, config: PlanStep, error: Exception) -> None:
        """只对仍有效的尝试记录失败，取消后返回的异常不能覆盖取消状态。

        Args:
            job: 发生异常时实际持有的节点。
            config: 当前冻结配置。
            error: 执行或会话回收抛出的异常。
        """
        task_id = job["task_id"]
        with self.environment.store.transaction() as db:
            failed = dbs.record_error(db, job, job["id"], error)
        if failed:
            trace_step(self.trace, task_id, job, config, "failed_execution", "failed")
        else:
            trace_step(self.trace, task_id, job, config, "cancelled")

    def _execute_attempt(
        self,
        job: dbs.VerificationJob,
        config: PlanStep,
        repos: dict[str, Candidate],
        device: Device | None = None,
    ) -> StepOutput:
        """执行一次节点尝试。只在相邻节点间共享已核验的设备。

        Args:
            job: 已领取且仍有效的节点。
            config: 本次运行冻结的节点配置。
            repos: 已核对受测提交的仓库。
            device: 仅设备节点持有的会话客户端。

        Returns:
            节点结果。VaC 的结果由 SA 汇总本次报告或证据缺口得出。
        """
        with (
            self.sessions.register_writer(job["id"]) as lock,
            TemporaryDirectory(prefix="sa-test-") as directory,
            closing(self.build_tools(job, repos, config, directory, lock, device)) as tools,
        ):
            if config.get("sandbox"):
                return ProgramDesign(self.sessions, self.materials, tools).run()
            if config.get("ontology"):
                tools.ontology = self._load_ontology(tools, config)
                if not tools.ontology.bindings:
                    gaps = tools.ontology.gaps
                    reason = "；".join(f"{key} {reason}" for key, reason in gaps.items())
                    return tools.run_rules({"checks": [], "reason": reason})
            if config["role"] == "real_test":
                return VaCReview(self.sessions, self.materials, tools).run()
            return self._run_agent(job, tools, config)

    def _load_ontology(self, tools: TestTools, config: PlanStep) -> VaCOntologySnapshot:
        """读取启动时冻结的项目版本，跨提交核对全部证据，不调用 Builder。

        Args:
            tools: 当前尝试的受控源码读取工具。
            config: 冻结的仓库、节点和版本。

        Returns:
            本次独立的规格绑定和证据缺口。
        """
        tools.check_ontology_access()
        key = config["repository_id"]
        with self.environment.store.transaction() as db:
            run, _ = get_bound_attempt(db, tools.task_id, tools.attempt, "running")
            tools.engine.ensure_ontology_scope(db, tools.task_id, config)
            knowledge = ontology_dao.load_snapshot(db, config["ontology_scope"], config["ontology_version"])
            commit = json.loads(run["repo_commits_json"])[key]
        changed = []
        if knowledge.commit != commit:
            paths = sorted({entry["path"] for entry in knowledge.project["evidence"].values()})
            with tools.source_mounts() as (environment, mounts):
                digests = tools.executor.source_digests(tools.attempt, environment, mounts, key, paths)
            changed = knowledge.changed_sources(digests)
        criteria = json.loads(tools.job["input_json"])["acceptance_criteria"]
        result = bind_snapshot(knowledge, criteria, config, changed)
        tools.check_ontology_access()
        with self.environment.store.transaction() as db:
            run, _ = get_bound_attempt(db, tools.task_id, tools.attempt, "running")
            check(json.loads(run["repo_commits_json"])[key] == commit, "本次受测提交已变化")
            used = {name for config in result.bindings.values() for name in config["targets"]}
            record = {
                **result.manifest(),
                "commit": commit,
                "changed": changed,
                "resolved": {name: knowledge.resolve(name) for name in sorted(used)},
            }
            ref = dbs.save_artifact(
                db, run, tools.attempt, "ontology_snapshot", encode(record), tool="ontology", mime="application/json"
            )
            summary = f"项目知识 v{knowledge.version}，可核验 {len(result.bindings)} 项，未绑定 {len(result.gaps)} 项"
            dbs.save_summary(db, tools.attempt, ref, summary, None)
        return result

    def _run_agent(
        self,
        job: dbs.VerificationJob,
        tools: TestTools,
        config: PlanStep,
    ) -> dict[str, object]:
        """非 VaC 角色返回节点结论并允许一次格式自纠。

        Args:
            job: 已领取的尝试。
            tools: 本次尝试的工具集。
            config: 冻结的节点定义。

        Returns:
            返回已校验的输出。执行器在资源回收或设备交接成功后再推进。

        Raises:
            ValueError: 设备核验中断或节点输出仍然无效。
        """
        attempt, task_id = job["id"], job["task_id"]

        with self.sessions.worker(task_id, attempt, config["instructions"], tools) as (worker, task):
            with self.environment.store.transaction() as db:
                get_bound_attempt(db, task_id, attempt, "running")
            task["attachments"], task["inputImages"] = self.materials.worker_input(task_id)
            text = job["input_json"]
            for correction in range(2):
                response = worker.execute(
                    task, text, lambda session, turn: self.sessions.record_turn(task, session, turn)
                )
                if tools.execution_error:
                    raise ValueError(tools.execution_error)
                with self.environment.store.transaction() as db:
                    run, step = get_bound_attempt(db, task_id, attempt, "running")
                self.environment.verify_version(task_id, run)
                try:
                    check(response.kind == "result", "请返回节点结果")
                    output = json.loads(response.text)
                    with self.environment.store.transaction() as db:
                        run, step = get_bound_attempt(db, task_id, attempt, "running")
                        dbs.check_output(db, run, step, output)
                    return output
                except ValueError as error:
                    if correction or "threadId" not in task:
                        raise
                    text = f"输出未通过校验，请仅修正结果格式或引用，不重复执行操作。{error}"
                    tools.finished = True
