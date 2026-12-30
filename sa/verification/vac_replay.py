"""独立执行已审 VaC。只读本机任务库，不创建 Worker，不改变工作台的验收结论。"""

import argparse
import hashlib
import json
import os
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from ..db import ontology_dao
from ..db import verification_dao as dbs
from ..db.store import Store, identifier, now
from ..execution.docker import DockerExecutor
from ..execution.environments import EnvironmentCatalog
from ..repositories import RepositoryCatalog
from ..sources.coding.env import project_values
from ..tasks.workspace_tools import WorkspaceTools
from ..tasks.workspaces import TaskWorkspaces
from ..vac.VaCEvidenceManager import review_reports
from . import mumu
from .ontology_session import get_ontology_scope
from .protocol import check, encode, skills
from .tools import prepare_check
from .vac_ontology import bind_snapshot
from .vac_rules import bind_rules, build_result
from .workspace import candidates


def replay_vac(
    workspace: WorkspaceTools, root: Path, task_id: str, attempt: str, digest: str, output: Path,
) -> dict:
    """独立冷启动一次，从审批记录取程序，所有观测和回执重新采集。

    Args:
        workspace: 持有本机任务库排他锁及当前仓库权限的工作区。
        root: 当前项目的 .sa 配置目录。
        task_id: 原验收任务。
        attempt: 经过独立审查的 VaC 节点尝试编号。
        digest: 调用方指定的已批程序摘要。
        output: 尚不存在的证据目录，每次复跑独占。

    Returns:
        本轮独立的节点结果，不推进或覆盖原始任务。

    Raises:
        ValueError: 原审批、验收要求、版本、权限或新证据不再有效。
        OSError: 无法创建独立目录或持久化记录。
    """
    store, executor = workspace.store, workspace.executor
    with store.transaction() as db:
        run = dbs.get_latest_run(db, task_id)
        check(run and run["status"] != "running", "请指定没有进行中验证的任务")
        step = db.execute("SELECT * FROM verification_steps WHERE id=? AND run_id=?", (attempt, run["id"])).fetchone()
        check(step and step["status"] == "completed", "只能独立复跑最近一轮中已完成的 VaC 尝试")
        program, approved = dbs.get_approved_vac(db, run, step)
        check(approved == digest, "指定摘要与已审程序不一致")
        config = json.loads(run["plan_snapshot_json"])[step["step_index"]]
        check(config["role"] == "real_test" and config["id"] == step["step_id"] and config.get("runtime"),
              "原 VaC 没有匹配的设备方案")
        key = config["repository_id"]
        commit = json.loads(run["repo_commits_json"])[key]
        task = dbs.get_task_row(db, task_id)
        context = json.loads(run["context_json"])
        items, revision, confirmed = dbs.get_criteria(db, task_id)
        check(confirmed and revision == run["criteria_revision"] and items == context["acceptance_criteria"]
              and dbs.get_plan(db, task_id)[1] == run["plan_revision"]
              and dbs.build_requirement(db, task)["supplements"] == context["supplements"],
              "验收清单、补充说明或计划已变化，请重新审核")
        repo = candidates(workspace, db, task, [key])[key]
        ontology = None
        if config.get("ontology"):
            project = workspace.workspaces.source_projects[task["source_instance"]]
            scope = get_ontology_scope(project, workspace.workspaces.catalog.for_project(project)[key])
            check(scope == config["ontology_scope"], "项目知识归属已变化")
            knowledge = ontology_dao.load_snapshot(db, scope, config["ontology_version"])
            check(knowledge.commit == commit, "独立复跑需要与受测提交一致的项目知识")
            ontology = bind_snapshot(knowledge, items, config, [])
    criteria = {item["id"]: item["description"] for item in items}
    rules = bind_rules(program, config, list(criteria), ontology)

    def check_access() -> None:
        """核对当前设备和项目 Skill，旧审批不得扩展当前权限。"""
        mumu.check_access(root, config)
        if config.get("skill"):
            skill = skills(root / "verification-skills").get(config["skill"])
            check(skill and skill["enabled"] and "real_test" in skill["roles"]
                  and skill["tools"] == config["tools"] and skill.get("vac") == config.get("vac"),
                  "原 VaC 的设备授权已变化")

    def authorize() -> None:
        """每个操作前重新核对授权、工作区及受测版本。"""
        check_access()
        with store.transaction() as db:
            current = candidates(workspace, db, dbs.get_task_row(db, task_id), [key])[key]
        check(repo == current and current.head() == commit, "受测 commit 或读取权限已变化，请重新审核")

    authorize()
    check(mumu.freeze(root, config, executor) == config["runtime"], "Metro 环境或镜像已变化，请重新审核")
    output.mkdir(exist_ok=False)
    execution = identifier()
    records = []

    def write(kind: str, data: dict, report_id: str | None) -> str:
        """原始依据逐条写入新目录，保留中断前已经发出的操作。

        Args:
            kind: 本次记录类型。
            data: 驱动或 Runtime 的原始依据。
            report_id: 报告预分配的编号，其他记录新建编号。

        Returns:
            本次新产生的证据 ID。
        """
        if kind == "vac_request":
            data["data"]["review_digest"] = digest
        raw = encode(data).encode()
        ref = report_id or identifier()
        filename = f"{len(records):03}-{kind}.json"
        (output / filename).write_bytes(raw)
        records.append({"id": ref, "kind": kind, "file": filename, "time": now(),
                        "digest": hashlib.sha256(raw).hexdigest()})
        return ref

    (output / "program.json").write_bytes(encode(program).encode())
    metadata = {"execution": execution, "task": task_id, "attempt": attempt, "digest": digest,
                "commit": commit, "started_at": now(), "package": config["package"]}
    (output / "source.json").write_text(encode(metadata), encoding="utf8")
    with TemporaryDirectory(prefix="sa-replay-") as directory, mumu.session(
        executor, config, execution, repo, commit, directory, check_access,
    ) as (device, receipt):
        check(receipt["commit_id"] == commit, "设备加载的代码版本不一致")
        metadata["device_session"] = {k: receipt[k] for k in (
            "device", "pid", "app_restarted", "image_id", "container", "commit_id"
        ) if k in receipt}
        prepared = [prepare_check(*rule, device, authorize, write, ontology) for rule in rules]
        reports = [execute() for execute in prepared]
        if not ontology and (not config.get("skill") or "device_screenshot" in config["tools"]):
            authorize()
            (output / "after.png").write_bytes(device.call("device_screenshot", {}))
    authorize()
    result = build_result(reports, criteria)
    evidence = (row | {"content": (output / row["file"]).read_bytes()} for row in records)
    specs = {c["id"]: c["vac"] for c in items if "vac" in c} if ontology else None
    review_reports(evidence, result, set(criteria), specs=specs, knowledge_version=config.get("ontology_version"))
    (output / "result.json").write_text(json.dumps(
        {**metadata, "finished_at": now(), "records": records, "output": result}, ensure_ascii=False, indent=2,
    ), encoding="utf8")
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
    args = parser.parse_args()
    try:
        project = args.project_dir.resolve()
        root = project / ".sa"
        settings = project_values(os.environ, project, "SA_WORKTREE_ENABLED", "SA_DOCKER_BIN")
        with closing(Store(args.data_dir, read_only=True)) as store:
            catalog = RepositoryCatalog.load(root / "repositories.toml")
            workspaces = TaskWorkspaces(store, catalog)
            workspaces.clone_root = args.data_dir / "workspaces"
            workspaces.source_projects.update({"local:" + p["id"]: p["id"] for p in catalog.local_projects()})
            environments = EnvironmentCatalog.load(root / "environments.toml")
            with closing(DockerExecutor(args.data_dir / "containers", environments,
                                        docker_bin=settings.get("SA_DOCKER_BIN") or "docker")) as executor:
                workspace = WorkspaceTools(workspaces, executor, worktree_enabled=(
                    settings.get("SA_WORKTREE_ENABLED", "").lower() in ("1", "true", "yes")))
                result = replay_vac(workspace, root, args.task, args.attempt, args.digest, args.output)
        print(result["result"], result["summary"])
        return {"pass": 0, "fail": 1, "inconclusive": 2}[result["result"]]
    except (OSError, RuntimeError, ValueError, sqlite3.Error) as error:
        print(f"独立复跑未完成，{error}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
