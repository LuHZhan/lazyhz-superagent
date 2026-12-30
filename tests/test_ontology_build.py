"""验证从公共资料到项目领域本体的两级构建和隔离边界。"""

import json
import unittest
from collections.abc import Callable
from copy import deepcopy
from unittest.mock import Mock

import test_verification as harness

from sa.db import ontology_dao
from sa.execution.source_search import search_source, source_context
from sa.ontology.metamodel import TEMPLATE
from sa.ontology.react import ground_react, react_context
from sa.ontology.semantics import ground_project
from sa.ontology.sources import SourceIndex
from sa.repositories.git import _git
from sa.workers.runtime import WorkerOutput
from sa.workers.tools import BoundWorkerTools, WorkerIdentity

REACT = {
    "terms": {
        name: {"definition": name, "sources": [ref]}
        for name, ref in (
            ("component", "props"),
            ("props", "props"),
            ("state", "state"),
            ("callback", "events"),
            ("conditional_rendering", "render"),
        )
    },
    "relations": [
        {"from": "component", "type": relation, "to": name, "sources": [ref]}
        for name, relation, ref in (
            ("props", "accepts", "props"),
            ("state", "owns", "state"),
            ("callback", "accepts", "events"),
            ("conditional_rendering", "uses", "render"),
        )
    ],
    "constraints": [{"term": "props", "rule": "子组件只读", "sources": ["props"]}],
}
PROJECT = {
    "terms": {
        "reading": {"kind": "capability", "definition": "阅读故事", "sources": ["S1"]},
        "reader": {"kind": "component", "definition": "阅读组件", "sources": ["S1"]},
    },
    "relations": [
        {"from": "reading", "type": "implemented_by", "to": "reader", "sources": ["S1"]},
        {"from": "reader", "type": "instance_of", "to": "react:component", "sources": ["S1"]},
    ],
    "constraints": [{"term": "reading", "rule": "需要故事", "sources": ["S3"]}],
    "mappings": {},
}


class DomainBuildTests(unittest.TestCase):
    """用任务授权、Git 导出和 SQLite 实测两次模型调用的边界。"""

    open = harness.VerificationTests.open

    def setUp(self) -> None:
        """创建一个未绑定验证运行的已授权仓库。"""
        harness.VerificationTests.setup_task(self)
        (self.path / "Reader.tsx").write_text(
            "function StoryReader({ story }) {\n  return story && <Text />;\n}\n",
            encoding="utf8",
        )
        _git(self.path, "add", "Reader.tsx")
        _git(self.path, "commit", "-m", "阅读组件")
        self.executor.search_source.side_effect = lambda _a, _e, m, _r, q, f: search_source(m[0].path, q, f)
        self.executor.source_context.side_effect = lambda _a, _e, m, _r, loc: source_context(m[0].path, loc)
        self.roles = []
        self.project = deepcopy(PROJECT)
        self.domain = deepcopy(REACT)
        self.corrected: dict | None = None
        self.corrections: list[dict] = []

    def factory(self, identity: WorkerIdentity, tools: BoundWorkerTools | None) -> Mock:
        """提供隔离的模型替身，真实调用 SA 取证工具。

        Args:
            identity: 当前阶段的角色授权。
            tools: 只有项目阶段可以读取导出仓库。

        Returns:
            用于构建候选的测试运行时。
        """

        def turn(task: dict, text: str, session: str | None, record: Callable) -> WorkerOutput:
            """检查输入和修正会话，返回当前阶段候选。"""
            ctx = json.loads(text)
            if session:
                self.assertEqual(session, identity.worker_id)
                self.assertEqual(task["ontologyBuild"], "project")
                self.assertEqual(ctx["allowed_frameworks"], ["react"])
                self.assertIn("validation_error", ctx)
                self.assertFalse(self.corrections)
                self.corrections.append(ctx)
                record(session, "correction")
                return WorkerOutput("result", json.dumps(self.corrected or self.project))
            self.roles.append((ctx["role"], identity.worker_id))
            self.assertEqual(ctx["metamodel"], TEMPLATE)
            if ctx["role"] == "domain_builder":
                self.assertIsNone(tools)
                self.assertEqual(ctx, json.loads(json.dumps(react_context())))
                self.assertEqual(task["issue"], "react")
                self.assertEqual(task["ontologyBuild"], "domain")
                self.assertNotIn("私有需求", text)
                return WorkerOutput("result", json.dumps(self.domain))
            self.assertEqual(task["ontologyBuild"], "project")
            self.assertEqual(ctx["focus"], "私有需求")
            self.assertEqual(ctx["domains"]["react"], ground_react(self.domain))
            self.assertIn("entity", ctx["project_kinds"])
            self.assertIsNotNone(tools)
            self.assertEqual({x["name"] for x in tools.definitions(task)}, {"source_search", "source_context"})
            with self.assertRaisesRegex(ValueError, "证据"):
                tools.call(task, "source_context", {"ref": "S1"}, "unknown")
            with self.assertRaisesRegex(ValueError, "仅允许"):
                tools.call(task, "source_context", {"path": "Reader.tsx"}, "forbidden")
            with self.assertRaisesRegex(ValueError, "证据"):
                tools.call(task, "source_context", {"ref": ["S1"]}, "invalid-ref")
            with self.assertRaisesRegex(ValueError, "文本"):
                tools.call(task, "source_search", {"query": "StoryReader", "path_filter": None}, "invalid-path")
            hits = tools.call(task, "source_search", {"query": "StoryReader", "path_filter": ""}, "search")
            ref = hits["matches"][0]["ref"]
            context = tools.call(task, "source_context", {"ref": ref}, "context")
            self.assertIn("return story", context["matches"][1]["excerpt"])
            record(identity.worker_id, "first")
            return WorkerOutput("result", json.dumps(self.project))

        return Mock(run_turn=turn)

    def test_build_and_reuse(self) -> None:
        """新领域先生成再供项目引用，反复构建复用公共知识且不要求设备映射。"""
        for previous in [None, 1]:
            result = self.engine.maintain_ontology("task", "app", ["react"], previous, "私有需求")
            self.assertEqual(result["version"], 1)
            self.assertEqual(result["dependencies"], {"react": 1})
        self.assertEqual([r for r, _ in self.roles], ["domain_builder", "ontology_builder", "ontology_builder"])
        self.assertEqual(len({worker for _, worker in self.roles}), 3)
        with self.store.transaction() as db:
            scope = db.execute("SELECT scope FROM ontology_versions WHERE kind='project'").fetchone()[0]
            snap = ontology_dao.load_snapshot(db, scope, 1)
        entry = self.engine.view("task")["knowledge"]["repositories"]["app"]
        self.assertEqual(entry["counts"], {"terms": 2, "relations": 2, "constraints": 1})
        self.assertFalse(snap.project["mappings"])
        self.assertEqual(snap.resolve("reading")["term"]["kind"], "capability")
        self.assertIn("Reader.tsx#2", snap.resolve("reading")["evidence"])
        self.assertEqual(snap.resolve("react:component")["relations"][0]["from"], "reader")
        self.assertNotIn("Reader.tsx", json.dumps(snap.domains))
        self.assertNotIn("excerpt", json.dumps(snap.project))
        self.assertFalse(self.engine.sessions.active)

    def test_public_generation(self) -> None:
        """旧版静态领域按需升级，旧项目仍指向原图，独立初始化不调用源码工具。"""
        legacy = {"metamodel": 1, "terms": {}, "mappings": {}}
        with self.store.transaction() as db:
            ontology_dao.publish_version(db, "domain", "react", legacy, None)
            ontology_dao.publish_version(db, "project", "old", {**legacy, "dependencies": {"react": 1}}, None)
        for version in (1, 2):
            versions = self.engine.initialize_domains("task", ["react"], {"react": version})
            self.assertEqual(versions, {"react": 2})
        self.assertEqual(len(self.roles), 1)
        self.executor.search_source.assert_not_called()
        self.executor.source_context.assert_not_called()
        with self.store.transaction() as db:
            self.assertEqual(ontology_dao.load_snapshot(db, "old", 1).domains["react"], legacy)
        with self.assertRaisesRegex(ValueError, "基线"):
            self.engine.initialize_domains("task", ["react"], {"react": 1})

    def test_reject_partial_build(self) -> None:
        """项目没有到技术领域的关系链时，不发布本轮生成的任一层。"""
        self.project["relations"].pop()
        with self.assertRaisesRegex(ValueError, "关系链"):
            self.engine.maintain_ontology("task", "app", ["react"], None, "私有需求")
        with self.store.transaction() as db:
            self.assertIsNone(db.execute("SELECT 1 FROM ontology_versions").fetchone())
        self.assertFalse(self.engine.sessions.active)
        self.assertEqual(len(self.corrections), 1)

    def test_repair_project(self) -> None:
        """同一会话仅修正候选，不重复创建领域、重新取证或保留非法关系。"""
        self.project["relations"].append({**self.project["relations"][1], "from": "reading"})
        self.project["frameworks"] = {"react-native": "S2"}
        self.corrected = deepcopy(PROJECT)
        result = self.engine.maintain_ontology("task", "app", ["react"], None, "私有需求")
        self.assertEqual(result["dependencies"], {"react": 1})
        self.assertEqual(len(self.roles), 2)
        self.assertEqual(len(self.corrections), 1)
        self.assertIn("reading 不能直接指向 react:component", self.corrections[0]["validation_error"])
        self.executor.search_source.assert_called_once()
        self.executor.source_context.assert_called_once()
        with self.store.transaction() as db:
            scope = db.execute("SELECT scope FROM ontology_versions WHERE kind='project'").fetchone()[0]
            snap = ontology_dao.load_snapshot(db, scope, 1)
        self.assertEqual(len(snap.project["relations"]), 2)
        self.assertEqual(snap.project["frameworks"], {})

    def test_empty_candidate(self) -> None:
        """明确缺少证据时停止，不要求 Builder 猜测一个图。"""
        self.project["terms"] = {}
        with self.assertRaisesRegex(ValueError, "术语"):
            self.engine.maintain_ontology("task", "app", ["react"], None, "私有需求")
        self.assertFalse(self.corrections)
        with self.store.transaction() as db:
            self.assertIsNone(db.execute("SELECT 1 FROM ontology_versions").fetchone())

    def test_project_boundary(self) -> None:
        """业务术语不能直接充当 React 组件，只枚举组件或无关业务也不能发布。"""
        index = SourceIndex()
        index.add_hits([{"path": "Reader.tsx", "line": n, "excerpt": "story", "sha256": "a" * 64} for n in range(1, 4)])
        domains = {"react": ground_react(self.domain)}
        edge = self.project["relations"][1]
        direct = {**edge, "from": "reading"}
        for edges, error in [
            ([direct], "通过项目实现"),
            ([edge], "关系链"),
            ([{**edge, "to": "react:unknown"}], "未登记术语"),
            ([{**edge, "to": "web:element"}], "未选择的领域"),
        ]:
            with self.subTest(edges=edges), self.assertRaisesRegex(ValueError, error):
                ground_project({**self.project, "relations": edges}, domains, index)
        self.project["terms"]["reading"]["kind"] = "component"
        with self.assertRaisesRegex(ValueError, "关系链"):
            ground_project(self.project, domains, index)

    def test_domain_isolation(self) -> None:
        """不允许领域引用伪造来源、项目映射或项目术语。"""
        for patch in [
            {"mappings": {}},
            {"relations": [{**REACT["relations"][0], "to": "app:reader"}]},
            {"constraints": [{**REACT["constraints"][0], "sources": ["S1"]}]},
            {"terms": {"component": {"definition": "组件", "sources": ["props"], "kind": "entity"}}},
        ]:
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                ground_react({**REACT, **patch})
