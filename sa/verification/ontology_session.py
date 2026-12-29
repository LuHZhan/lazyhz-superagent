"""VaC 节点的只读建模会话。负责授权、工具分派、历史查询和事务发布。"""

import hashlib
import json
import re
from copy import deepcopy

from ..db import ontology_dao, verification_dao
from ..execution.source_search import validate_query
from ..ontology import SourceIndex, VersionCatalog
from ..ontology.versions import Definition
from ..repositories.catalog import Repository
from ..tasks.permissions import config_identity
from ..workers.runtime import WorkerInput
from ..workers.tools import ToolDefinition
from .protocol import PlanStep, check, encode
from .tools import STRING, TestTools, definition
from .vac_ontology import (
    VaCOntologySnapshot,
    check_coverage,
    compile_page,
    ground_instances,
)


def get_ontology_scope(project: str, repository: Repository, step: PlanStep) -> str:
    """仓库重新登记、包名或预设改变时必须重新建立可信的控件映射。

    Args:
        project: SA 登记的项目。
        repository: 受测仓库登记。
        step: 已冻结的 VaC 节点。

    Returns:
        隔离键，不将仓库地址带入模型会话。
    """
    identity = [
        project, step["repository_id"], config_identity(repository), step["package"],
        step.get("skill"), step.get("vac"),
    ]
    return hashlib.sha256(encode(identity).encode()).hexdigest()


class OntologySession:
    """单次建模的临时证据表与可复用页面。与 Tester 分开注册工具。"""

    def __init__(self, tools: TestTools, scope: str) -> None:
        """固定本次可见的历史基线和受测版本，后续发布按此基线比较。

        Args:
            tools: 已绑定当前尝试和仓库的工具集。
            scope: 由 SA 算出的本体隔离键。
        """
        self.tools = tools
        self.scope = scope
        self.repo_id = tools.config["repository_id"]
        self.sources = SourceIndex()
        with tools.engine.store.transaction() as db:
            run, _ = tools.engine.bound(db, tools.task_id, tools.attempt, "running")
            commit = json.loads(run["repo_commits_json"])[self.repo_id]
            self.history = VersionCatalog(ontology_dao.list_versions(db, scope), commit)

    def build_input(self) -> str:
        """准备最小的建模输入，保留需求、授权仓库和开发交接。

        Returns:
            仅交给 Builder 的任务上下文。
        """
        context = json.loads(self.tools.job["input_json"])
        context["role"] = "ontology_builder"
        context["versions"] = dict(self.history.versions)
        if notes := self.tools.config.get("prompt"):
            context["node_notes"] = notes
        if self.tools.config.get("vac"):
            context["preset"] = self.tools.config["vac"]
        return encode(context)

    def definitions(self, task: WorkerInput) -> list[ToolDefinition]:
        """除 Tester 的读取工具外，提供字面量检索和历史定义查询。

        Args:
            task: SA 生成的建模会话身份。

        Returns:
            不含命令、设备操作、写入或发布权限的工具定义。
        """
        return self.tools.definitions(task) + [
            definition("vac_source_search", "查找标识、声明和引用。path_filter 为路径子串，可传空串",
                       query=STRING, path_filter=STRING),
            definition("vac_ontology_read", "查询历史页面并复核来源，空串列出版本", screen=STRING),
        ]

    def call(self, task: WorkerInput, name: str, arguments: dict[str, object], call_id: str) -> dict[str, object]:
        """授权受测仓库的检索，其他读取仍经过已有的工具分派。

        Args:
            task: 当前建模会话身份。
            name: 模型请求的工具。
            arguments: 工具参数。
            call_id: 工具调用编号。

        Returns:
            仅本次尝试可引用的结果。
        """
        check(task.get("assignmentId") == self.tools.attempt and not self.tools.finished
              and not self.tools.ontology, "建模会话已结束")
        if name not in {"vac_source_search", "vac_ontology_read"}:
            return self.tools.call(task, name, arguments, call_id)
        check(isinstance(arguments, dict), "本体查询参数无效")
        if name == "vac_ontology_read":
            check(set(arguments) == {"screen"} and isinstance(arguments["screen"], str), "需要本体页面名")
            return self._read_page(arguments["screen"])
        check(set(arguments) == {"query", "path_filter"}, "源码查询只接受搜索词与路径过滤条件")
        query, path_filter = arguments["query"], arguments["path_filter"]
        validate_query(query, path_filter)
        with self.tools.source_mounts() as (environment, mounts):
            found = self.tools.executor.search_source(
                self.tools.attempt, environment, mounts, self.repo_id, query, path_filter,
            )
        return {"matches": self.sources.add_hits(found["matches"]), "truncated": found["truncated"]}

    def _read_digests(self, paths: list[str]) -> dict[str, str]:
        """在当前授权的只读导出中复核历史版本依赖的文件。

        Args:
            paths: 存储层记录的来源路径。

        Returns:
            仍可读取的相对路径与文件摘要。
        """
        with self.tools.source_mounts() as (environment, mounts):
            return self.tools.executor.source_digests(
                self.tools.attempt, environment, mounts, self.repo_id, paths,
            )

    def _read_page(self, screen: str) -> dict[str, object]:
        """相同提交直接使用，不同提交复核所有引用文件，不复用失效定位。

        Args:
            screen: 页面标记，空串表示索引。

        Returns:
            页面定义与可复用状态，过期时只返回待复核的文件路径。
        """
        tools = self.tools
        tools.check_ontology_access()
        if not screen:
            return {"versions": dict(self.history.versions)}
        check(screen in self.history.versions, "当前项目没有该本体页面")
        version = self.history.versions[screen]
        with tools.engine.store.transaction() as db:
            commit, page = ontology_dao.read_version(db, self.scope, screen, version)
        changed = self.history.review(screen, page, commit, self._read_digests)
        if changed:
            return {"screen": screen, "version": version, "reusable": False, "changed": changed}
        return {"version": version, "reusable": True, "page": page}

    def _resolve_page(self, candidate: dict[str, object]) -> Definition:
        """校验版本引用或将当前临时证据编号归一为来源。

        Args:
            candidate: Builder 选择的历史版本或新定义。

        Returns:
            来源已经绑定的独立页面。
        """
        check(isinstance(candidate, dict) and isinstance(candidate.get("screen"), str)
              and re.fullmatch(r"[\w.-]{1,100}", candidate["screen"]), "页面需要有效的 screen 标记")
        screen = candidate["screen"]
        if set(candidate) == {"screen", "version"}:
            return self.history.get_verified(screen, candidate["version"])
        return ground_instances(candidate, self.sources)

    def publish(self, proposal: dict[str, object]) -> VaCOntologySnapshot:
        """先验证所有页面，再由 SA 只读观测，最后在同一事务内发布和存档。

        Args:
            proposal: Builder 提议的项目知识、验收项关联和缺口。

        Returns:
            不随其他任务后续发布而变化的本次 Tester 输入。
        """
        check(isinstance(proposal, dict) and set(proposal) == {"pages", "coverage", "gaps"},
              "建模结果需要 pages、coverage 和 gaps")
        candidates = proposal["pages"]
        check(isinstance(candidates, list) and len(candidates) <= 32, "建模结果最多包含 32 个页面")
        tools = self.tools
        pages = {}
        for candidate in candidates:
            page = self._resolve_page(candidate)
            screen = page["screen"]
            check(screen not in pages, "本体页面重复")
            pages[screen] = compile_page(page, tools.config)
        coverage, gaps = proposal["coverage"], proposal["gaps"]
        check_coverage(coverage, gaps, tools.criteria, pages)

        xml = tools.observe_ontology() if pages else ""
        observations = {screen: page.observe(xml) for screen, page in pages.items()}
        tools.check_ontology_access()
        versions = {}
        with tools.engine.store.transaction() as db:
            run, _ = tools.engine.bound(db, tools.task_id, tools.attempt, "running")
            check(json.loads(run["repo_commits_json"])[self.repo_id] == self.history.commit, "建模期间受测提交已变化")
            for screen, page in pages.items():
                versions[screen] = ontology_dao.publish_page(
                    db, self.scope, page.definition, self.history.versions.get(screen),
                    self.history.commit, tools.attempt,
                )
            snapshot = VaCOntologySnapshot(pages, versions, observations, deepcopy(coverage), deepcopy(gaps))
            record = snapshot.read("")
            record["pages"] = {key: page.definition for key, page in pages.items()}
            record["observations"] = observations
            record["reused"] = [
                key for key, version in versions.items() if version == self.history.versions.get(key)
            ]
            ref = verification_dao.save_artifact(
                db, run, tools.attempt, "ontology_build", encode(record),
                tool="ontology_builder", mime="application/json",
            )
            summary = (f"本次使用 {len(pages)} 个页面，复用 {len(record['reused'])} 个。"
                       f"已关联 {len(coverage)} 条验收项，{len(gaps)} 条缺少依据。")
            verification_dao.save_summary(db, tools.attempt, ref, summary, None)
        return snapshot
