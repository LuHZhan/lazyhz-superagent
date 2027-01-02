"""读取验证快照，生成工作台可见的计划、版本和路径预览。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TypedDict

from ..db import ontology_dao
from ..db import verification_dao as dbs
from .environment import VerificationEnvironment, build_test_paths
from .ontology_session import describe_knowledge, get_ontology_scope
from .plans import RepositoryPlans, selections
from .protocol import (
    build_prompt,
    check,
    role_prompt,
    skills,
)
from .sessions import VerificationSessions
from .workspace import candidates


class CommitPreview(TypedDict):
    commits: dict[str, str]
    planRevision: int
    skipped: list[str]
    busyDevices: list[str]
    knowledgeVersions: dict[str, int | None]


class VerifiedCandidate(TypedDict):
    task_id: str
    verification_run_id: str
    repositories: dict[str, str]


@dataclass(frozen=True)
class VerificationViews:
    """预览当前方案时读取实时配置，历史记录使用冻结结果。"""

    environment: VerificationEnvironment
    plans: RepositoryPlans
    sessions: VerificationSessions

    def view(self, task_id: str, run_id: str | None = None) -> dbs.VerificationSnapshot:
        """组装任务验证视图，历史记录沿用冻结配置。

        Args:
            task_id: 任务编号。
            run_id: 指定历史运行，缺省时展示当前计划。

        Returns:
            工作台需要的计划、运行和证据信息。
        """
        with self.environment.store.transaction() as db:
            data = dbs.build_verification_snapshot(db, task_id, run_id)
            row = dbs.get_latest_run(db, task_id)
            scope = self.environment.get_scope(db, task_id) if not run_id and not data["locked"] else None
            if scope:
                data["knowledge"] = describe_knowledge(db, *scope)
        data["project"] = scope[0] if scope else None
        data["choices"] = self.plans.choices(*scope) if scope else []
        data["selections"] = selections(data["steps"])
        run = data["run"]
        if run and run["status"] == "running" and run["attempts"]:
            run["waitingDevice"] = run["attempts"][-1]["id"] in self.sessions.get_waiting_attempts()
        if run and run["status"] == "verified" and not run["stale"]:
            try:
                check(row["id"] == run["id"], "历史验证")
                self.environment.verify_version(task_id, row)
            except (ValueError, OSError):
                run["stale"] = True
        if run_id is None and (not run or (run["stale"] and not data["locked"])):
            self._add_plan_preview(data)
        return data

    def _add_plan_preview(self, data: dbs.VerificationSnapshot) -> None:
        """为可编辑计划补充当前提示词和可写路径，不改写历史记录。

        Args:
            data: 已选定方案和仓库的工作台视图，原地补充预览字段。
        """
        task_id = data["taskId"]
        steps = data["steps"]
        if not steps:
            data.update(prompts={}, testPaths=[])
            return
        methods = skills(self.environment.root) if any(s.get("skill") for s in steps) else {}
        data["prompts"] = {s["id"]: build_prompt(s, methods) for s in steps if s["role"] != "human"}
        data["reviewPrompts"] = {
            s["id"]: role_prompt("program_reviewer" if s.get("sandbox") else "vac_reviewer")
            for s in steps
            if s["role"] == "real_test"
        }
        with self.environment.store.transaction() as db:
            task = dbs.get_task_row(db, task_id)
            try:
                selected = [g["repository_id"] for g in data["selections"]]
                repos = candidates(self.environment.workspace, db, task, selected or None)
            except (ValueError, OSError) as error:
                # 开发尚未交接或授权已变化时，仍可查看配置，不读取工作区。
                data["pathNotice"] = str(error) if isinstance(error, ValueError) else "暂时无法读取任务工作区"
                catalog = self.environment.workspaces._repositories(task)
                data["testPaths"] = [
                    {"id": k, "patterns": list(catalog[k].test_paths), "directories": [], "writable": False}
                    for k in dbs.ready_repositories(db, task)
                    if k in catalog
                ]
            else:
                data["testPaths"] = build_test_paths(repos, steps)

    def verified_candidate(self, task_id: str) -> VerifiedCandidate:
        """只向交付方提供仍有效的已验证版本，不执行交付。

        Args:
            task_id: 需要核对的开发任务。

        Returns:
            任务、通过的运行标识和仓库提交。

        Raises:
            ValueError: 当前版本未通过或验证结果已经过期。
        """
        run = self.view(task_id)["run"]
        check(run and run["status"] == "verified" and not run["stale"], "当前版本尚未验证通过")
        return {"task_id": task_id, "verification_run_id": run["id"], "repositories": run["commits"]}

    def preview_commits(self, task_id: str) -> CommitPreview:
        """确认前读取所选仓库的版本，不启动 Worker 或创建运行。

        Args:
            task_id: 任务编号。

        Returns:
            受测版本、草稿版本号、未选仓库和当前被占用的设备。

        Raises:
            ValueError: 计划为空、未交接或工作区状态无效。
        """
        with self.environment.store.transaction() as db:
            last = dbs.get_latest_run(db, task_id)
            if not last or last["status"] != "inconclusive":
                dbs.ensure_editable(db, task_id)
            steps, revision = dbs.get_plan(db, task_id)
            groups = selections(steps)
            check(groups, "请先选择仓库方案")
            scope = self.environment.get_scope(db, task_id)
            keys = [group["repository_id"] for group in groups]
            repos = candidates(self.environment.workspace, db, dbs.get_task_row(db, task_id), keys)
            versions = {
                key: ontology_dao.get_latest(db, "project", get_ontology_scope(scope[0], scope[1][key]))
                for key in keys
                if key in scope[1] and any(s.get("ontology") and s["repository_id"] == key for s in steps)
            }
        frozen = self.plans.confirmed_steps(*scope, steps)
        busy = self.plans.preview_resources(frozen)
        return {
            "commits": {key: repos[key].head() for key in keys},
            "planRevision": revision,
            "knowledgeVersions": versions,
            "skipped": [key for key in scope[1] if key not in keys],
            "busyDevices": busy,
        }
