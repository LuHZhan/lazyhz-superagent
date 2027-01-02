"""冻结验证计划，在事务外生成补丁，提交前重新检查任务和仓库。"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from sqlite3 import Connection, Row

from ..db import ontology_dao
from ..db import verification_dao as dbs
from ..db.store import identifier
from ..execution.sandbox import freeze_sdk
from ..observability import TraceSink, trace_emit_safe
from ..repositories import Repository
from ..tasks.materials import AttachmentView, TaskMaterials
from . import mumu
from .environment import (
    DEVICE_PLAN_REQUIRED,
    VerificationEnvironment,
    build_test_paths,
    check_device_plan,
)
from .ontology_session import get_ontology_scope
from .plans import RepositoryPlans, selections
from .protocol import (
    Criterion,
    PlanStep,
    check,
    nonempty,
    plan,
    skills,
)
from .workspace import Candidate, candidates


@dataclass(frozen=True)
class _StartSnapshot:
    """Git 操作前后逐字段比较的验证输入，任何变化都要求用户重新确认。"""

    steps: list[PlanStep]
    plan_revision: int
    criteria: list[Criterion]
    criteria_revision: int
    candidates: dict[str, Candidate]
    project: str | None
    authorized: dict[str, Repository]
    by_repository: bool
    requirement: dbs.Requirement
    handoff: Row | None
    materials: list[AttachmentView]


@dataclass(frozen=True)
class VerificationStartup:
    """以同一份启动快照约束准备阶段和最终提交。"""

    environment: VerificationEnvironment
    plans: RepositoryPlans
    materials: TaskMaterials
    trace: TraceSink | None

    def _capture_start(
        self,
        db: Connection,
        task_id: str,
        clarify_run_id: str | None,
        clarification: str,
    ) -> _StartSnapshot:
        """在同一事务中核对启动条件并读取验证输入，不执行 Git 操作。

        Args:
            db: 当前事务。
            task_id: 受测任务。
            clarify_run_id: 需要澄清的待定运行，首次启动时为空。
            clarification: 用户为本轮补充的说明。

        Returns:
            含授权和交接信息的快照，供提交时复核。

        Raises:
            ValueError: 启动条件、清单、方案或仓库授权无效。
        """
        previous = dbs.get_latest_run(db, task_id)
        if previous and previous["status"] == "inconclusive":
            check(
                previous["id"] == clarify_run_id and nonempty(clarification) and len(clarification) <= 12000,
                "请为当前待定验证补充说明，限 12000 字",
            )
        else:
            check(clarify_run_id is None and not clarification, "待定验证已变化，请刷新")
            dbs.ensure_editable(db, task_id)
        task = dbs.get_task_row(db, task_id)
        items, criteria_revision, confirmed = dbs.get_criteria(db, task_id)
        check(confirmed, "请先确认验收清单")
        handoff = dbs.development_message(db, task_id)
        steps, plan_revision = dbs.get_plan(db, task_id)
        check(steps, "未选择测试方案，不启动验证")
        project, authorized = self.environment.get_scope(db, task_id)
        selected = [group["repository_id"] for group in selections(steps)]
        check(selected or not any(step["role"] == "real_test" for step in steps), DEVICE_PLAN_REQUIRED)
        repos = candidates(self.environment.workspace, db, task, selected or None)
        return _StartSnapshot(
            steps=steps,
            plan_revision=plan_revision,
            criteria=items,
            criteria_revision=criteria_revision,
            candidates=repos,
            project=project,
            authorized=authorized,
            by_repository=bool(selected),
            requirement=dbs.build_requirement(db, task),
            handoff=handoff,
            materials=self.materials.view(db, task_id),
        )

    def _freeze_plan(
        self,
        snapshot: _StartSnapshot,
        expected_commits: dict[str, str] | None,
    ) -> list[PlanStep]:
        """冻结实际要执行的节点，分仓库方案额外绑定设备和本体资源。

        Args:
            snapshot: 用户确认时对应的计划和可访问仓库。
            expected_commits: 确认页展示的提交，分仓库方案必填。

        Returns:
            本轮执行专用的节点配置，保留原计划供事务复核。

        Raises:
            ValueError: 计划、受测版本或资源不满足启动要求。
        """
        if not snapshot.by_repository:
            steps = plan(snapshot.steps, skills(self.environment.root), freeze=True)
            check_device_plan(steps)
            return steps

        steps = self.plans.confirmed_steps(snapshot.project, snapshot.authorized, snapshot.steps)
        check(expected_commits is not None, "请先核对所选仓库的受测版本")
        for step in steps:
            if step["role"] == "real_test" or step.get("tools"):
                step["runtime"] = mumu.freeze(self.environment.root.parent, step, self.environment.workspace.executor)
            if step.get("sandbox"):
                executor = self.environment.workspace.executor
                profile = executor.catalog.get(step["environment"])
                step.update(
                    sandbox_profile=asdict(profile),
                    image_id=executor.image_id(profile.image),
                    sdk_id=freeze_sdk(executor.state_dir),
                    plan_digest=self.plans.fingerprint(step["repository_id"]),
                )
            if step.get("ontology"):
                repo = snapshot.authorized[step["repository_id"]]
                step["ontology_scope"] = get_ontology_scope(snapshot.project, repo)
        return steps

    @staticmethod
    def _bind_knowledge_versions(
        db: Connection,
        steps: list[PlanStep],
        criteria: list[Criterion],
        expected: dict[str, int] | None,
    ) -> None:
        """复核用户预览的项目版本，把版本号写入本次运行的节点副本。

        Args:
            db: 启动验证时的写事务。
            steps: 本次运行独占的计划快照。
            criteria: 已确认的验收清单。
            expected: 用户确认的仓库与版本号。

        Raises:
            ValueError: 规格、仓库或版本不匹配，拒绝启动。
        """
        enabled = {step["id"]: step for step in steps if step.get("ontology")}
        required = set()
        for item in criteria:
            if "vac" in item:
                key = item["vac"]["step_id"]
                check(key in enabled, f"{item['id']} 的 VaC 规格未绑定启用项目知识的节点")
                required.add(key)
        versions = {}
        for key, step in enabled.items():
            scope = step["ontology_scope"]
            version = ontology_dao.get_latest(db, "project", scope)
            check(version is not None, f"{step['repository_id']} 尚未初始化项目知识，请先独立维护")
            check(key in required, f"{key} 缺少已确认的 VaC 规格")
            ontology_dao.load_snapshot(db, scope, version)
            versions[step["repository_id"]] = version
            step["ontology_version"] = version
        if enabled:
            check(expected is not None, "请先确认所选仓库的项目知识版本")
        if expected is not None:
            check(
                isinstance(expected, dict) and all(type(n) is int for n in expected.values()) and expected == versions,
                "知识版本已变化，请刷新后重新确认",
            )

    def _build_run_context(
        self,
        task_id: str,
        captured: _StartSnapshot,
        plan_snapshot: list[PlanStep],
        refs: dict[str, str],
        repo_commits: dict[str, str],
    ) -> dict[str, object]:
        """冻结验证输入及开发交接，聊天记录保留启动时的提交。

        Args:
            task_id: 受测任务。
            captured: 已复核版本和权限的需求快照。
            plan_snapshot: 已解析资源和 Skill 的执行计划。
            refs: 每个有改动仓库对应的补丁材料编号。
            repo_commits: 启动时实际读取的提交。

        Returns:
            各节点共享的验证上下文，澄清信息由启动方另行附加。
        """
        repos = captured.candidates
        handoff = captured.handoff
        context: dict[str, object] = {
            **captured.requirement,
            "task_id": task_id,
            "acceptance_criteria": captured.criteria,
            "patches": refs,
            "skipped": [key for key in captured.authorized if key not in repos],
            "test_paths": build_test_paths(repos, plan_snapshot),
            "paths": {k: repo.patterns for k, repo in repos.items()},
            "attachments": [item["id"] for item in captured.materials if item["status"] == "ready"],
            "coding_handoff": {
                "description": "开发任务分支已交接",
                "artifacts": list(refs.values()),
                "summary": handoff["text"] if handoff else "",
            },
        }
        if handoff:
            context["chat_handoff"] = {"message_id": handoff["id"], "commits": repo_commits}
        return context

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
        with self.environment.store.transaction() as db:
            captured = self._capture_start(db, task_id, clarify_run_id, clarification)
        check(
            expected_revision in (None, captured.criteria_revision) and expected_plan in (None, captured.plan_revision),
            "验收清单或计划已变化，请刷新",
        )
        plan_snapshot = self._freeze_plan(captured, expected_commits)

        # 停止容器、读取提交和生成补丁都在数据库事务之外完成。
        repos = captured.candidates
        self.environment.workspace.executor.stop_task(task_id)
        repo_commits = {k: repo.head() for k, repo in repos.items()}
        check(expected_commits is None or expected_commits == repo_commits, "受测版本已变化，请重新确认")
        patches = {k: repo.diff(repo_commits[k]) for k, repo in repos.items()}
        check(any(patches.values()), "没有已提交的候选改动，请先完成开发交接")
        run_id = identifier()
        with self.plans.edit_lock, self.environment.store.transaction() as db:
            current = self._capture_start(db, task_id, clarify_run_id, clarification)
            check(captured == current, "任务或计划已变化，请刷新后重新启动")
            self._bind_knowledge_versions(db, plan_snapshot, captured.criteria, knowledge_versions)
            self.environment.check_resources(plan_snapshot)
            if clarify_run_id:
                dbs.finish_inconclusive(db, clarify_run_id)
            dbs.create_run(
                db,
                run_id,
                task_id,
                plan_revision=captured.plan_revision,
                criteria_revision=captured.criteria_revision,
                plan_snapshot=plan_snapshot,
                repo_commits=repo_commits,
            )
            run = dbs.get_latest_run(db, task_id)
            refs = {}
            for repo_id, patch in patches.items():
                if patch:
                    refs[repo_id] = dbs.save_artifact(
                        db,
                        run,
                        None,
                        "coding_patch",
                        f"{repo_id}\n{patch}",
                        repository=repo_id if captured.by_repository else None,
                    )
            context = self._build_run_context(task_id, captured, plan_snapshot, refs, repo_commits)
            if clarify_run_id:
                context["clarification"] = {"message_id": identifier(), "text": clarification.strip()}
            dbs.start_steps(db, task_id, run_id, context)
        trace_emit_safe(
            self.trace,
            "verification.run.started",
            task_id=task_id,
            run_id=run_id,
            data={"repositories": list(repo_commits), "stepCount": len(plan_snapshot), "status": "running"},
        )
        return run_id
