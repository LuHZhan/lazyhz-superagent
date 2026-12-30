"""复核验证使用的仓库授权、版本、测试路径和设备资源。"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path
from sqlite3 import Connection, Row
from typing import TYPE_CHECKING

from ..db import verification_dao as dbs
from ..db.store import Store
from ..repositories import Repository
from ..tasks.permissions import config_identity
from ..tasks.workspaces import TaskWorkspaces
from . import mumu
from .protocol import (
    PlanStep,
    build_prompt,
    check,
    skills,
)
from .workspace import Candidate, TestPaths, candidates, describe_paths

if TYPE_CHECKING:
    from ..tasks.workspace_tools import WorkspaceTools


DEVICE_PLAN_REQUIRED = "VaC 测试和设备观察需要仓库方案，请切换方案或移除需要设备的节点"


def build_test_paths(repos: dict[str, Candidate], steps: list[PlanStep]) -> list[TestPaths]:
    """每组的测试写入开关只作用于本仓库。

    Args:
        repos: 已交接的仓库。
        steps: 有序验证节点。

    Returns:
        仓库对应的实际写入范围。
    """
    if not steps:
        return []
    if "repository_id" not in steps[0]:
        return describe_paths(repos, steps[0]["write"])
    rows = []
    for step in steps:
        key = step["repository_id"]
        if step["role"] == "coding_test" and key in repos:
            rows.extend(describe_paths({key: repos[key]}, step["write"]))
    return rows


def check_device_plan(steps: list[PlanStep]) -> None:
    """升级前排队的 VaC 测试也必须绑定仓库和受控设备会话。

    Args:
        steps: 本次尚待执行的冻结节点。
    """
    for step in steps:
        if step.get("ontology"):
            check(
                step.get("ontology_version") and step.get("ontology_scope"), "旧版建模计划需要重新确认已发布的项目版本"
            )
        if step["role"] == "real_test" or step.get("tools"):
            check(step.get("repository_id") and step.get("runtime"), DEVICE_PLAN_REQUIRED)


@dataclass(frozen=True)
class VerificationEnvironment:
    """启动、预览和执行使用相同的版本与资源校验规则。"""

    store: Store
    workspaces: TaskWorkspaces
    workspace: WorkspaceTools | None
    root: Path

    def get_scope(self, db: Connection, task_id: str) -> tuple[str | None, dict[str, Repository]]:
        """获取当前任务已经批准读取的仓库。

        Args:
            db: 当前事务。
            task_id: 任务编号。

        Returns:
            项目 ID 和可选的仓库配置。
        """
        task = dbs.get_task_row(db, task_id)
        workspaces = self.workspaces
        project = workspaces.source_projects.get(task["source_instance"])
        catalog = workspaces._repositories(task)
        repos = {}
        for key, row in dbs.ready_repositories(db, task).items():
            repo = catalog.get(key)
            grant = {"access": "read", "decision": row["granted_decision"]}
            if (
                repo
                and row["granted_access"]
                and row["config"] == config_identity(repo)
                and workspaces._permitted(db, task, repo, grant)
            ):
                repos[key] = repo
        return project, repos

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
        expected = json.loads(run["repo_commits_json"])
        grouped = json.loads(run["plan_snapshot_json"])[0].get("repository_id")
        with self.store.transaction() as db:
            repos = candidates(self.workspace, db, dbs.get_task_row(db, task_id), expected if grouped else None)
        check({k: repo.head() for k, repo in repos.items()} == expected, "受测 commit 已改变，请中止并重新验证")
        return repos

    def check_resources(self, steps: list[PlanStep]) -> None:
        """在启动或设备交接前核对所用环境。

        Args:
            steps: 即将执行的节点。

        Raises:
            ValueError: 资源已停用，或 Metro 环境与准备时不一致。
        """
        check_device_plan(steps)
        methods = skills(self.root) if any(step.get("skill") for step in steps) else {}
        for step in steps:
            if step.get("skill"):
                method = methods.get(step["skill"])
                check(
                    method
                    and method["enabled"]
                    and step["role"] in method["roles"]
                    and method["tools"] == step["tools"]
                    and (step["role"] != "real_test" or method.get("vac") == step.get("vac"))
                    and build_prompt(step, methods) == step["instructions"],
                    f"Skill「{step['skill']}」已变化或停用，请重新确认测试方案",
                )
            if "environment" in step:
                self.workspace.executor.catalog.get(step["environment"])
            if "runtime" in step:
                mumu.check_access(self.root.parent, step)
                runtime = step["runtime"]
                current = self.workspace.executor.catalog.get(runtime["environment"])
                check(asdict(current) == runtime["profile"], "Metro 环境配置已变更，请重新确认方案")
