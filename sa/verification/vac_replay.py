"""独立执行已审 VaC。只读本机任务库，不创建 Worker，不改变工作台的验收结论。"""

import argparse
import hashlib
import json
import os
import sqlite3
import sys
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TypedDict
from urllib.parse import urlsplit

from ..db import ontology_dao, program_dao
from ..db import verification_dao as dbs
from ..db.store import Store, identifier, now
from ..execution.docker import DockerExecutor
from ..execution.environments import EnvironmentCatalog
from ..repositories import RepositoryCatalog
from ..sources.coding.env import project_values
from ..tasks.workspace_tools import WorkspaceTools
from ..tasks.workspaces import TaskWorkspaces
from ..vac.VaCEvidenceManager import review_reports
from ..vac.VaCIR import CheckReport, EvidenceRecord
from . import mumu
from .ontology_session import get_ontology_scope
from .plans import RepositoryPlans
from .programs.replay import replay_program
from .protocol import Criterion, PlanStep, StepOutput, check, encode, skills
from .tools import CheckContext, prepare_check
from .vac_ontology import VaCOntologySnapshot, bind_snapshot
from .vac_rules import bind_rules, build_result
from .workspace import Candidate, candidates


@dataclass(frozen=True)
class ReplayRequest:
    """从同一任务的指定尝试恢复程序，摘要由调用者提供。"""

    task_id: str
    attempt: str
    digest: str
    wait_for_start: bool = False


@dataclass(frozen=True)
class _ReplayPlan:
    """已核对的审批内容和受测环境，不保存上一次的观测或判定。"""

    source: ReplayRequest
    program: dict[str, object]
    config: PlanStep
    commit: str
    repo: Candidate
    items: list[Criterion]
    ontology: VaCOntologySnapshot | None


def _load_plan(workspace: WorkspaceTools, source: ReplayRequest) -> _ReplayPlan:
    """在同一事务读取审批、清单、仓库与知识快照，尚未操作设备。

    Args:
        workspace: 持有本地任务库的工作区。
        source: 用户指定的原始审批。

    Returns:
        通过任务归属、版本和审批校验的复跑输入。

    Raises:
        ValueError: 原审批无效，项目知识、计划、清单或授权已变化。
    """
    task_id = source.task_id
    with workspace.store.transaction() as db:
        run = dbs.get_latest_run(db, task_id)
        check(run and run["status"] != "running", "请指定没有进行中验证的任务")
        step = dbs.get_completed_attempt(db, run["id"], source.attempt)
        config: PlanStep = json.loads(run["plan_snapshot_json"])[step["step_index"]]
        loader = program_dao.approved if config.get("sandbox") else dbs.get_approved_vac
        program, approved = loader(db, run, step)
        check(approved == source.digest, "指定摘要与已审程序不一致")
        check(
            config["role"] == "real_test" and config["id"] == step["step_id"] and config.get("runtime"),
            "原 VaC 没有匹配的设备方案",
        )
        key = config["repository_id"]
        commit = json.loads(run["repo_commits_json"])[key]
        task = dbs.get_task_row(db, task_id)
        context = json.loads(run["context_json"])
        items, revision, confirmed = dbs.get_criteria(db, task_id)
        check(
            confirmed
            and revision == run["criteria_revision"]
            and items == context["acceptance_criteria"]
            and dbs.get_plan(db, task_id)[1] == run["plan_revision"]
            and dbs.build_requirement(db, task)["supplements"] == context["supplements"],
            "验收清单、补充说明或计划已变化，请重新审核",
        )
        repo = candidates(workspace, db, task, [key])[key]
        ontology = None
        if config.get("ontology"):
            project = workspace.workspaces.source_projects[task["source_instance"]]
            scope = get_ontology_scope(project, workspace.workspaces.catalog.for_project(project)[key])
            check(scope == config["ontology_scope"], "项目知识归属已变化")
            knowledge = ontology_dao.load_snapshot(db, scope, config["ontology_version"])
            check(knowledge.commit == commit, "独立复跑需要与受测提交一致的项目知识")
            ontology = bind_snapshot(knowledge, items, config, [])
    return _ReplayPlan(source, program, config, commit, repo, items, ontology)


@dataclass(frozen=True)
class _ReplayAccess:
    """按同一份审批检查设备配置和仍然生效的仓库授权。"""

    workspace: WorkspaceTools
    root: Path
    plan: _ReplayPlan

    def check_device(self) -> None:
        """核对当前设备和项目 Skill，旧审批不能扩展现有授权。"""
        config = self.plan.config
        mumu.check_access(self.root, config)
        if config.get("sandbox"):
            plans = RepositoryPlans(self.root / "verification-skills", self.workspace.workspaces, self.workspace, set)
            check(plans.fingerprint(config["repository_id"]) == config["plan_digest"], "本机方案已变化，需要重新审批")
        if config.get("skill"):
            skill = skills(self.root / "verification-skills").get(config["skill"])
            check(
                skill
                and skill["enabled"]
                and "real_test" in skill["roles"]
                and skill["tools"] == config["tools"]
                and skill.get("vac") == config.get("vac"),
                "原 VaC 的设备授权已变化",
            )

    def authorize(self) -> None:
        """每个操作前核对设备、权限与提交。Git 访问在事务外进行。"""
        self.check_device()
        key = self.plan.config["repository_id"]
        with self.workspace.store.transaction() as db:
            task = dbs.get_task_row(db, self.plan.source.task_id)
            current = candidates(self.workspace, db, task, [key])[key]
        check(
            self.plan.repo == current and current.head() == self.plan.commit, "受测 commit 或读取权限已变化，请重新审核"
        )


class _Record(TypedDict):
    """原始证据的相对文件名与回读校验信息。"""

    id: str
    kind: str
    file: str
    time: str
    digest: str


class _ReplayEvidence:
    """独占一个新目录。即使中途停止，已写入的操作回执仍可供核对。"""

    def __init__(self, output: Path, plan: _ReplayPlan) -> None:
        """在第一条设备操作前保存审批来源和实际程序。"""
        output.mkdir(exist_ok=False)
        self.output = output
        self.execution = identifier()
        self.records: list[_Record] = []
        self.metadata = {
            "execution": self.execution,
            "task": plan.source.task_id,
            "attempt": plan.source.attempt,
            "digest": plan.source.digest,
            "commit": plan.commit,
            "started_at": now(),
            "package": plan.config["package"],
        }
        (output / "program.json").write_bytes(encode(plan.program).encode())
        (output / "source.json").write_text(encode(self.metadata), encoding="utf8")

    def write(self, kind: str, data: EvidenceRecord | CheckReport, report_id: str | None) -> str:
        """按执行顺序落盘，每条原始记录分配独立编号，报告保留预分配编号。"""
        raw = encode(data).encode()
        ref = report_id or identifier()
        filename = f"{len(self.records):03}-{kind}.json"
        (self.output / filename).write_bytes(raw)
        self.records.append(
            {"id": ref, "kind": kind, "file": filename, "time": now(), "digest": hashlib.sha256(raw).hexdigest()}
        )
        return ref

    def finish(self, plan: _ReplayPlan, receipt: mumu.DeviceReceipt, result: StepOutput) -> None:
        """重新读取本轮证据并复核摘要与断言，仅在通过校验后生成结果文件。"""
        evidence = (row | {"content": (self.output / row["file"]).read_bytes()} for row in self.records)
        specs = None
        if plan.ontology:
            specs = {item["id"]: item["vac"] for item in plan.items if "vac" in item}
        review_reports(
            evidence,
            result,
            {item["id"] for item in plan.items},
            specs=specs,
            knowledge_version=plan.config.get("ontology_version"),
        )
        fields = ("device", "pid", "app_restarted", "image_id", "container", "commit_id")
        session = {key: receipt[key] for key in fields if key in receipt}
        summary = {
            **self.metadata,
            "device_session": session,
            "finished_at": now(),
            "records": self.records,
            "output": result,
        }
        (self.output / "result.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf8")


def replay_vac(workspace: WorkspaceTools, root: Path, source: ReplayRequest, output: Path) -> StepOutput:
    """独立冷启动并执行一份已审程序。只读任务库，重新采集设备证据。

    Args:
        workspace: 持有任务库排他锁及当前仓库授权的工作区。
        root: 当前项目的 .sa 配置目录。
        source: 原始任务、节点尝试及批准的程序摘要。
        output: 尚不存在的独立证据目录。

    Returns:
        本次 Runtime 的判定，不触发模型、改变原任务或覆盖历史结果。

    Raises:
        ValueError: 原审批、验收要求、版本、权限或新证据无效。
        OSError: 无法创建独立目录或持久化记录。
    """
    plan = _load_plan(workspace, source)
    config = plan.config
    if config.get("sandbox"):
        return replay_program(_ReplayAccess(workspace, root, plan), output)
    criteria = {item["id"]: item["description"] for item in plan.items}
    rules = bind_rules(plan.program, config, list(criteria), plan.ontology)
    access = _ReplayAccess(workspace, root, plan)
    access.authorize()
    executor = workspace.executor
    check(mumu.freeze(root, config, executor) == config["runtime"], "Metro 环境或镜像已变化，请重新审核")
    evidence = _ReplayEvidence(output, plan)
    with (
        TemporaryDirectory(prefix="sa-replay-") as directory,
        mumu.session(
            executor,
            config,
            evidence.execution,
            plan.repo,
            plan.commit,
            directory,
            access.check_device,
        ) as (device, receipt),
    ):
        check(receipt["commit_id"] == plan.commit, "设备加载的代码版本不一致")
        context = CheckContext(device, access.authorize, evidence.write, plan.ontology, source.digest)
        prepared = [prepare_check(*rule, context) for rule in rules]
        reports = [execute() for execute in prepared]
        if not plan.ontology and (not config.get("skill") or "device_screenshot" in config["tools"]):
            access.authorize()
            (output / "after.png").write_bytes(device.call("device_screenshot", {}))
    access.authorize()
    result = build_result(reports, criteria)
    evidence.finish(plan, receipt, result)
    return result


def main() -> int:
    """启动本地只读任务库和设备驱动，不加载模型配置或启动任务调度器。

    Returns:
        通过返回 0，业务失败返回 1，证据不足返回 2，执行异常返回 3。
    """
    parser = argparse.ArgumentParser(description="独立复跑已审核的本地 VaC 节点")
    parser.add_argument("--project-dir", type=Path, default=Path.cwd())
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--task", required=True)
    parser.add_argument("--attempt", required=True)
    parser.add_argument("--digest", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--wait-for-start", action="store_true", help="冷启动后等待操作者按审批中约定的起点准备页面")
    args = parser.parse_args()
    try:
        project = args.project_dir.resolve()
        root = project / ".sa"
        settings = project_values(
            os.environ, project, "SA_WORKTREE_ENABLED", "SA_DOCKER_BIN", "CODING_PROJECT", "CODING_ENDPOINT"
        )
        with closing(Store(args.data_dir, read_only=True)) as store:
            catalog = RepositoryCatalog.load(root / "repositories.toml")
            workspaces = TaskWorkspaces(store, catalog)
            workspaces.clone_root = args.data_dir / "workspaces"
            workspaces.source_projects.update({"local:" + p["id"]: p["id"] for p in catalog.local_projects()})
            if key := settings.get("CODING_PROJECT"):
                host = urlsplit(settings.get("CODING_ENDPOINT") or "https://e.coding.net/open-api").hostname
                workspaces.source_projects[f"coding:{host}/{key}"] = key
            environments = EnvironmentCatalog.load(root / "environments.toml")
            with closing(
                DockerExecutor(
                    args.data_dir / "containers", environments, docker_bin=settings.get("SA_DOCKER_BIN") or "docker"
                )
            ) as executor:
                workspace = WorkspaceTools(
                    workspaces,
                    executor,
                    worktree_enabled=(settings.get("SA_WORKTREE_ENABLED", "").lower() in ("1", "true", "yes")),
                )
                source = ReplayRequest(args.task, args.attempt, args.digest, args.wait_for_start)
                result = replay_vac(workspace, root, source, args.output)
        print(result["result"], result["summary"])
        return {"pass": 0, "fail": 1, "inconclusive": 2}[result["result"]]
    except (OSError, RuntimeError, ValueError, sqlite3.Error) as error:
        print(f"独立复跑未完成，{error}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
