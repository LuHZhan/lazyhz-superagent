"""共享语义、仓库版本和独立验收规格的边界回归。"""

import json
import sqlite3
import unittest
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

import test_vac_ontology as chapter
import test_verification as harness

from sa.db import ontology_dao
from sa.db.store import SCHEMA
from sa.ontology import SourceIndex
from sa.ontology.semantics import SemanticSnapshot, build_domains, ground_project
from sa.repositories.catalog import Repository
from sa.vac.program import compile_program, ensure_acceptance, validate_spec
from sa.vac.program_driver import ProgramDriver
from sa.vac.VaCCompiler import validate_and_bind
from sa.verification.environment import check_device_plan
from sa.verification.ontology_session import get_ontology_scope
from sa.verification.protocol import BUILDER_SKILL, encode, plan, role_prompt
from sa.verification.vac_ontology import bind_snapshot
from sa.verification.vac_rules import bind_rules

STEP = {"id": "app:android", "repository_id": "app", "package": chapter.PACKAGE, "ontology": True}
HITS = [
    {"path": "Chapters.tsx", "line": number, "excerpt": line, "sha256": "a" * 64}
    for number, line in enumerate(chapter.SOURCE.splitlines()[:4], 1)
]


def _ground(proposal: dict, hits: list[dict] = HITS) -> dict:
    """模拟受信检索，使用生产代码解析引用和选择器。"""
    sources = SourceIndex()
    sources.add_hits(hits)
    return ground_project(proposal, build_domains(["react-native"]), sources)


def _snapshot() -> SemanticSnapshot:
    """创建已固定的项目和领域依赖。"""
    project = _ground(chapter.PROPOSAL)
    project["dependencies"] = {"react-native": 1}
    return SemanticSnapshot(1, "commit", project, build_domains(["react-native"]))


class SemanticTests(unittest.TestCase):
    """覆盖声明、来源、范围与能力隔离。"""

    def test_skill_examples(self) -> None:
        """项目建模不预填业务场景，Tester 的独立示例仍须满足解释器。"""
        skill = BUILDER_SKILL.read_text(encoding="utf8")
        self.assertIn("source_context", skill)
        self.assertIn("project_kinds", skill)
        self.assertNotIn("章节", skill)
        self.assertNotIn("chapter_dialog", skill)
        text = next(s for s in role_prompt("ontology_test").splitlines() if s.startswith('{"checks"'))
        spec = {
            **chapter.SPEC,
            "target": "panel",
            "prepare": ["entry"],
            "trigger": {**chapter.SPEC["trigger"], "exclude": "panel"},
        }
        ensure_acceptance(compile_program(json.loads(text)["checks"][0]["request"]), validate_spec(spec))

    def test_role_limit(self) -> None:
        """旧方案保持原样，只有 VaC 节点接受布尔开关。"""
        android = {"role": "real_test", "id": "android"}
        self.assertNotIn("ontology", plan([harness.CODE, android], {})[-1])
        self.assertTrue(plan([harness.CODE, {**android, "ontology": True}], {})[-1]["ontology"])
        for steps in [
            [{**harness.CODE, "ontology": True}],
            [harness.CODE, {**android, "ontology": 1}],
            [harness.CODE, {**harness.HUMAN, "ontology": True}],
        ]:
            with self.subTest(steps=steps), self.assertRaises(ValueError):
                plan(steps, {})

    def test_old_plan(self) -> None:
        """升级前已排队的建模节点不再自动调用 Builder 或设备。"""
        with self.assertRaisesRegex(ValueError, "旧版建模计划"):
            check_device_plan([{**STEP, "role": "real_test", "builder_instructions": "legacy"}])

    def test_source_binding(self) -> None:
        """编号只能来自本次检索，不能用无关行、相似常量或自行提交的路径。"""
        for fields in [
            {"sources": []},
            {"sources": ["S9"]},
            {"sources": ["S1"]},
            {"sources": [{"path": "Chapters.tsx", "line": 2}]},
            {"description": "入口"},
            {"id": chapter.PACKAGE + ":id/chapter"},
            {"id": chapter.PACKAGE + ":id/"},
        ]:
            proposal = deepcopy(chapter.PROPOSAL)
            proposal["mappings"]["chapter_entry"].update(fields)
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                _ground(proposal)

    def test_framework_version(self) -> None:
        """框架声明取自本仓库，和领域本体的发布版本分别记录。"""
        package = {**HITS[0], "path": "app/package.json", "excerpt": '"react-native": "^0.80.0",'}
        proposal = {**chapter.PROPOSAL, "frameworks": {"react-native": "S5"}}
        project = _ground(proposal, [*HITS, package])
        project["dependencies"] = {"react-native": 1}
        snapshot = replace(_snapshot(), project=project)
        self.assertEqual(snapshot.manifest()["frameworks"], {"react-native": "^0.80.0"})
        term = snapshot.resolve("react-native:view")
        self.assertEqual(term["framework"]["sources"], ["app/package.json#1"])
        self.assertIn("app/package.json#1", term["evidence"])
        self.assertEqual(snapshot.changed_sources({"Chapters.tsx": "a" * 64}), ["app/package.json"])
        for wrong in [{"path": "app.ts"}, {"excerpt": '"react": "18.0"'}]:
            with self.assertRaisesRegex(ValueError, "版本声明"):
                _ground(proposal, [*HITS, {**package, **wrong}])
        for value in [{"react": "S5"}, {"react-native": "0.80.0"}, []]:
            with self.assertRaises(ValueError):
                _ground({**proposal, "frameworks": value}, [*HITS, package])

    def test_native_selectors(self) -> None:
        """原生资源、中文无障碍描述和重复命中。"""
        proposal = deepcopy(chapter.PROPOSAL)
        item = proposal["mappings"]["chapter_entry"]
        item["sources"] = ["S2", "S2"]
        for excerpt in ['android:id="@+id/chapter_entry"', "root.findViewById(R.id.chapter_entry)"]:
            hits = deepcopy(HITS)
            hits[1]["excerpt"] = excerpt
            result = _ground(proposal, hits)
            self.assertEqual(len(result["mappings"]["chapter_entry"]["sources"]), 1)
        del item["id"]
        item["description"] = "章节入口"
        hits[1]["excerpt"] = 'contentDescription="章节入口"'
        result = _ground(proposal, hits)
        self.assertEqual(result["mappings"]["chapter_entry"]["description"], "章节入口")

    def test_invalid_graph(self) -> None:
        """拒绝伪造运行状态、外部依赖、重复映射和悬空引用。"""
        for field, value in [
            ("mappings", {"other": chapter.PROPOSAL["mappings"]["chapters"]}),
            ("terms", {"react-native:view": {"definition": "覆盖域", "sources": ["S1"]}}),
            ("relations", [{"from": "chapters", "type": "contains", "to": "web:element", "sources": ["S1"]}]),
            ("constraints", [{"term": "bad", "rule": "x", "sources": ["S1"]}]),
            ("mappings", dict.fromkeys(("chapters", "chapter_entry"), chapter.PROPOSAL["mappings"]["chapters"])),
            ("observed", True),
            ("actions", ["tap"]),
            ("dependencies", {}),
            ("evidence", {}),
        ]:
            with self.subTest(field=field), self.assertRaises(ValueError):
                _ground({**chapter.PROPOSAL, field: value})
        for domains in ([], ["app"], ["android", "android"], [{}]):
            with self.assertRaises(ValueError):
                build_domains(domains)

    def test_query_isolation(self) -> None:
        """可沿领域关系解析本项目，不可检索未选择领域，工具返回副本。"""
        snapshot = _snapshot()
        self.assertEqual(snapshot.browse("VIEW"), {"ids": ["react-native:view"]})
        resolved = snapshot.resolve("react-native:view")
        self.assertEqual(resolved["relations"][0]["from"], "chapter_dialog")
        self.assertIn("Chapters.tsx#4", resolved["evidence"])
        self.assertIn("react-native:catalog", resolved["evidence"])
        shared = snapshot.resolve("react-native:pressable")
        self.assertEqual(shared["relations"][0]["to"], "react-native:view")
        self.assertTrue(shared["constraints"])
        resolved["relations"].clear()
        self.assertTrue(snapshot.resolve("react-native:view")["relations"])
        self.assertNotIn("terms", snapshot.manifest())
        self.assertNotIn("excerpt", encode(snapshot.project))
        for key in ["web:element", "other", [], "", "android:resource_id"]:
            with self.assertRaises(ValueError):
                snapshot.resolve(key)

    def test_symbol_mapping(self) -> None:
        """可查询源码符号，但不能直接用符号驱动手势。"""
        proposal = deepcopy(chapter.PROPOSAL)
        proposal["mappings"]["backdrop"] = {"symbol": "Pressable", "sources": ["S3"]}
        knowledge = replace(_snapshot(), project=_ground(proposal))
        self.assertEqual(knowledge.resolve("backdrop")["mapping"]["symbol"], "Pressable")
        bound = bind_snapshot(knowledge, [{"id": "AC-2", "vac": chapter.SPEC}], STEP, [])
        self.assertIn("缺少可用的设备映射", bound.gaps["AC-2"])


class ProgramTests(unittest.TestCase):
    """验证 DSL、驱动授权、确认规格三处检查彼此独立。"""

    def setUp(self) -> None:
        """构造每个测试独立的版本和验收项。"""
        self.snapshot = _snapshot()
        self.items = [{"id": "AC-2", "vac": deepcopy(chapter.SPEC)}, {"id": "AC-1"}]
        self.bound = bind_snapshot(self.snapshot, self.items, STEP, [])
        self.request = deepcopy(chapter.CHECK["request"])

    def _preflight(self, request: dict) -> None:
        """运行实际的编译、授权和验收预检，不发送任何设备请求。"""
        payload = {"checks": [{"criterion_id": "AC-2", "request": request}]}
        key, config, program = bind_rules(payload, STEP, ["AC-2"], self.bound)[0]
        driver = ProgramDriver(config, Mock(), Mock(), Mock())
        self.bound.validate_plan(key, validate_and_bind(program, driver))
        driver.call.assert_not_called()

    def test_tester_boundary(self) -> None:
        """禁止跳过快照、自行绑定或用无效来源执行。"""
        self._preflight(self.request)
        for extra in ({"targets": {}}, {"screen": "chapters"}, {"criterion_id": "AC-1"}, {"spec": {}}):
            with self.assertRaises(ValueError):
                bind_rules({"checks": [{**chapter.CHECK, **extra}]}, STEP, ["AC-1", "AC-2"], self.bound)
        with self.assertRaises(ValueError):
            bind_rules({"checks": [chapter.CHECK]}, STEP, ["AC-2"])
        changed = bind_snapshot(self.snapshot, self.items, STEP, ["file.tsx"])
        self.assertFalse(changed.bindings)
        self.assertIn("file.tsx", changed.gaps["AC-2"])

    def test_preset_boundary(self) -> None:
        """预设的包、页面、目标、动作和关联是权限上限。"""
        targets = self.bound.bindings_for("AC-2")["targets"]
        targets["chapter_dialog"]["outside"] = "backdrop"
        preset = {
            "package": chapter.PACKAGE,
            "screen": "chapters",
            "targets": targets,
            "actions": ["tap_outside", "tap_element", "wait_until_visible"],
        }
        for change in [
            {"package": "other"},
            {"screen": "backdrop"},
            {"targets": {}},
            {"actions": ["tap_element", "wait_until_visible"]},
            {"targets": {**targets, "chapter_dialog": {"id": "different"}}},
        ]:
            bound = bind_snapshot(self.snapshot, self.items, {**STEP, "vac": {**preset, **change}}, [])
            self.assertFalse(bound.bindings)
        self.bound = bind_snapshot(self.snapshot, self.items, {**STEP, "vac": preset}, [])
        self._preflight(self.request)
        self.assertEqual(set(self.bound.bindings_for("AC-2")["actions"]), {"tap", "wait_until"})

    def test_trigger_order(self) -> None:
        """错误预期、缺少前提、替代触发、补救和无界程序都须在执行前拒绝。"""
        steps = self.request["steps"]
        back = {"action": "back", "target": "chapter_dialog"}
        for actions in [
            steps[1:],
            steps[:1] + steps[2:],
            steps[:-1] + [back],
            [*steps, back],
            [*steps, steps[-1]],
            [*steps, steps[1]],
            steps * 12,
            steps[:-1] + [{"action": "tap_outside", "target": "chapter_dialog"}],
            steps[:-1] + [{"action": "tap", "target": "backdrop", "coordinates": [5, 5]}],
            steps[:-1] + [{"action": "tap", "target": "backdrop", "exclude": "chapter_dialog"}],
        ]:
            with self.subTest(actions=actions), self.assertRaises(ValueError):
                self._preflight({**self.request, "steps": actions})
        for change in [{"target": "backdrop"}, {"expected": True}, {"expected": 0}, {"property": "other"}]:
            with self.assertRaises(ValueError):
                self._preflight({**self.request, "expect": [{**self.request["expect"][0], **change}]})

    def test_state_only(self) -> None:
        """只检查状态时不允许借返回键或点击目标准备前提。"""
        spec = {**chapter.SPEC, "trigger": None}
        self.items[0]["vac"] = spec
        self.bound = bind_snapshot(self.snapshot, self.items, STEP, [])
        self._preflight({**self.request, "steps": self.request["steps"][:1]})
        with self.assertRaises(ValueError):
            self._preflight(self.request)
        for change in (
            {"expected": 0},
            {"prepare": [spec["target"]]},
            {"trigger": {"action": "shell"}},
            {"actions": []},
            {"screen": "../other"},
            {"property": "visible?"},
        ):
            with self.assertRaises(ValueError):
                validate_spec({**spec, **change})

    def test_malformed_expression(self) -> None:
        """拒绝额外参数和未经授权的矩形。"""
        for extra in [{"bounds": "chapters"}, {"id": "forged"}]:
            request = deepcopy(self.request)
            request["steps"][-1]["point"]["safe_point"]["subtract"][0].update(extra)
            with self.assertRaises(ValueError):
                self._preflight(request)


class VersionTests(unittest.TestCase):
    """真实 SQLite 的独立版本、旧快照、并发基线和回滚。"""

    def setUp(self) -> None:
        """使用与生产库相同的表结构，关闭时释放内存数据库。"""
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.executescript(SCHEMA)
        self.snapshot = _snapshot()
        self.domain = self.snapshot.domains["react-native"]
        with self.db:
            ontology_dao.publish_version(self.db, "domain", "react-native", self.domain, None)
            ontology_dao.publish_version(self.db, "project", "app", self.snapshot.project, None, "a")

    def test_scope_isolation(self) -> None:
        """项目、仓库和登记来源决定隔离范围，节点名称不参与版本划分。"""
        repo = Repository("app", "app", "app", Path("a"), "remote", "main", True)
        scope = get_ontology_scope("demo", repo)
        self.assertNotEqual(scope, get_ontology_scope("other", repo))
        self.assertNotEqual(scope, get_ontology_scope("demo", replace(repo, remote_url="other")))
        self.assertNotEqual(scope, get_ontology_scope("demo", replace(repo, id="web")))
        with self.assertRaises(ValueError):
            ontology_dao.load_snapshot(self.db, "web", 1)

    def test_frozen_dependencies(self) -> None:
        """新领域发布不改变旧项目，多个项目可引用不同领域版本且不共享映射。"""
        newer = deepcopy(self.domain)
        newer["terms"]["react-native:view"]["definition"] = "新版"
        web = {**self.snapshot.project, "dependencies": {"react-native": 2}, "mappings": {}}
        with self.db:
            ontology_dao.publish_version(self.db, "domain", "react-native", newer, 1)
            ontology_dao.publish_version(self.db, "project", "web", web, None, "b")
        app = ontology_dao.load_snapshot(self.db, "app", 1)
        other = ontology_dao.load_snapshot(self.db, "web", 1)
        self.assertNotEqual(app.resolve("react-native:view")["term"], other.resolve("react-native:view")["term"])
        self.assertIsNone(other.resolve("backdrop")["mapping"])
        self.assertTrue(app.resolve("backdrop")["mapping"])

    def test_concurrent_publish(self) -> None:
        """相同内容复用，不同内容拒绝过期基线，连带发布的领域也回滚。"""
        with self.db:
            self.assertEqual(ontology_dao.publish_version(self.db, "project", "app", self.snapshot.project, None), 1)
        with self.assertRaisesRegex(ValueError, "不同的知识版本"), self.db:
            ontology_dao.publish_version(self.db, "domain", "web", build_domains(["web"])["web"], None)
            ontology_dao.publish_version(self.db, "project", "app", {**self.snapshot.project, "relations": []}, None)
        self.assertIsNone(ontology_dao.get_latest(self.db, "domain", "web"))
        self.assertEqual(ontology_dao.get_latest(self.db, "project", "app"), 1)

    def test_damaged_version(self) -> None:
        """依赖损坏时禁止静默改用最新版本。"""
        self.db.execute("UPDATE ontology_versions SET content='{}' WHERE kind='domain'")
        with self.assertRaisesRegex(ValueError, "摘要"):
            ontology_dao.load_snapshot(self.db, "app", 1)
