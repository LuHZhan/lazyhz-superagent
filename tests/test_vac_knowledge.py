"""本体版本与类型边界。通过真实 SQLite 验证发布与证据记录的原子性。"""

import json
import sqlite3
import tempfile
import threading
import unittest
from contextlib import nullcontext
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

import test_vac_ontology as chapter
import test_verification as harness

from sa.db import ontology_dao, verification_schema
from sa.errors import BackendError, FatalToolError
from sa.ontology import SourceIndex
from sa.repositories.catalog import Repository
from sa.vac.VaCAndroid import AndroidDriver
from sa.vac.VaCCompiler import validate_and_bind
from sa.verification.ontology_session import OntologySession, get_ontology_scope
from sa.verification.protocol import BUILDER_SKILL, encode, plan, role_prompt
from sa.verification.tools import TestTools
from sa.verification.vac_ontology import (
    check_coverage,
    check_plan,
    compile_page,
    ground_instances,
)
from sa.verification.vac_rules import bind_rules

STEP = {"repository_id": "app", "package": chapter.PACKAGE, "ontology": True}
CRITERIA = {"AC-1": "回归通过", "AC-2": "点击弹层外部后应关闭"}
HITS = {
    f"S{number}": {"path": "Chapters.tsx", "line": number, "excerpt": line, "sha256": "a" * 64}
    for number, line in enumerate(chapter.SOURCE.splitlines()[:4], 1)
}


def _ground_page(page: dict, hits: dict) -> dict:
    """按检索顺序登记模拟证据，调用正式的控件核对流程。

    Args:
        page: 待验证的页面。
        hits: 以 S1、S2 等编号区分的源码命中。

    Returns:
        包含已核对来源的页面。
    """
    sources = SourceIndex()
    sources.add_hits(list(hits.values()))
    return ground_instances(page, sources)


class PageTests(unittest.TestCase):
    """校验共享页面和本次验收关联的不同职责。"""

    def test_skill_examples(self) -> None:
        """直接解析随包发布的两个示例，防止提示词与实际校验器逐渐偏离。"""
        skill = BUILDER_SKILL.read_text(encoding="utf8")
        proposal = json.loads(skill.split("```json", 1)[1].split("```", 1)[0])
        example = next(line for line in role_prompt("ontology_test").splitlines() if line.startswith('{"checks"'))
        evidence = {
            f"S{line}": {"path": "Example.tsx", "line": line, "excerpt": excerpt, "sha256": "e" * 64}
            for line, excerpt in enumerate([
                'testID="chapter_list"', 'testID="chapter_entry"', 'testID="backdrop"',
                'testID="chapter_dialog"', "onPress={closePanel}",
            ], 1)
        }
        page = compile_page(_ground_page(proposal["pages"][0], evidence), STEP)
        check_coverage(proposal["coverage"], proposal["gaps"], {**CRITERIA, "AC-3": "下拉关闭"}, {"chapters": page})
        check = json.loads(example)["checks"][0]
        driver = AndroidDriver(page.bindings, Mock(), Mock(), Mock())
        request = validate_and_bind(check["request"], driver)
        check_plan(request, page, proposal["coverage"][check["criterion_id"]])

    def test_role_limit(self) -> None:
        """旧方案保持原样，只有 VaC 节点接受布尔开关。"""
        android = {"role": "real_test", "id": "android"}
        self.assertNotIn("ontology", plan([harness.CODE, android], {})[-1])
        self.assertTrue(plan([harness.CODE, {**android, "ontology": True}], {})[-1]["ontology"])
        for steps in [[{**harness.CODE, "ontology": True}], [harness.CODE, {**android, "ontology": 1}],
                      [harness.CODE, {**harness.HUMAN, "ontology": True}]]:
            with self.subTest(steps=steps), self.assertRaises(ValueError):
                plan(steps, {})

    def test_source_binding(self) -> None:
        """引用必须来自当次搜索，不能拿相似 ID、任意位置或其他控件的证据补齐。"""
        for fields in [{"sources": []}, {"sources": ["S9"]}, {"sources": ["S1"]},
                       {"sources": [{"path": "Chapters.tsx", "line": 2}]}, {"description": "入口"},
                       {"id": chapter.PACKAGE + ":id/chapter"}, {"id": chapter.PACKAGE + ":id/"}]:
            page = deepcopy(chapter.PAGE)
            page["instances"]["chapter_entry"].update(fields)
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                _ground_page(page, HITS)

    def test_native_selectors(self) -> None:
        """支持 Android 原生资源引用与带中文的无障碍描述，重复命中按行归一。"""
        page = deepcopy(chapter.PAGE)
        item = page["instances"]["chapter_entry"]
        item["sources"] = ["S2", "S2"]
        for excerpt in ['android:id="@+id/chapter_entry"', "root.findViewById(R.id.chapter_entry)"]:
            sources = {**HITS, "S2": {**HITS["S2"], "excerpt": excerpt}}
            result = _ground_page(page, sources)
            self.assertEqual(len(result["instances"]["chapter_entry"]["sources"]), 1)
        del item["id"]
        item["description"] = "章节入口"
        sources = {**HITS, "S2": {**HITS["S2"], "excerpt": 'contentDescription="章节入口"'}}
        config = compile_page(_ground_page(page, sources), STEP).bindings
        self.assertEqual(config["targets"]["chapter_entry"], {"description": "章节入口"})

    def test_class_facets(self) -> None:
        """父类的属性可以继承。拒绝循环、伪造观测、悬空引用和错误的目标类型。"""
        base = _ground_page(chapter.PAGE, HITS)
        page = compile_page(base, STEP)
        self.assertEqual(page.model.instances["chapter_dialog"].kind.slots["visible"], "bool")
        self.assertEqual(page.bindings["targets"]["chapter_dialog"]["outside"], "backdrop")
        allowed = {"tap_element", "wait_until_visible", "tap_outside", "press_back"}
        self.assertEqual(set(page.bindings["actions"]), allowed)
        for group, name, change in [
            ("classes", "Widget", {"parent": "Dialog"}),
            ("classes", "Dialog", {"parent": "Missing"}),
            ("classes", "Dialog", {"slots": {"visible": "string"}}),
            ("classes", "Dialog", {"slots": {"outside": "Button"}}),
            ("classes", "Dialog", {"slots": {"outside": "Missing"}}),
            ("classes", "Dialog", {"actions": ["tap"]}),
            ("classes", "Dialog", {"actions": ["tap_outside", "tap_outside"]}),
            ("classes", "Dialog", {"actions": ["swipe_down"]}),
            ("classes", "Widget", {"slots": {"position_unchanged": "bool"}}),
            ("instances", "chapter_dialog", {"class": "Unknown"}),
            ("instances", "chapter_dialog", {"slots": {"visible": True}}),
            ("instances", "chapter_dialog", {"slots": {"outside": ["backdrop"]}}),
            ("instances", "chapter_dialog", {"slots": {"outside": "chapter_dialog"}}),
            ("instances", "chapter_dialog", {"slots": {"outside": "unknown"}}),
            ("instances", "chapter_dialog", {"slots": {}}),
            ("instances", "chapter_entry", {"id": chapter.PACKAGE + ":id/backdrop"}),
            ("instances", "chapter_entry", {"id": "other.app:id/chapter_entry"}),
        ]:
            candidate = deepcopy(base)
            candidate[group][name].update(change)
            with self.subTest(name=name, change=change), self.assertRaises(ValueError):
                compile_page(candidate, STEP)
        no_actions = deepcopy(base)
        for spec in no_actions["classes"].values():
            spec.pop("actions", None)
        with self.assertRaisesRegex(ValueError, "读取或操作动作"):
            compile_page(no_actions, STEP)

    def test_adapter_limits(self) -> None:
        """合法的本体声明仍须受驱动约束，不能向 VaC 注册新手势或新属性。"""
        for extra in [
            {"actions": ["reserve"]},
            {"slots": {"available": "bool"}},
            {"slots": {"outside": "bool"}},
            {"slots": {"visible": "Widget"}},
        ]:
            page = _ground_page(chapter.PAGE, HITS)
            page["classes"]["Extra"] = extra
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                compile_page(page, STEP)

    def test_preset_boundary(self) -> None:
        """已选 Skill 的包、页面、标识、关联和动作都是上限，不能被本体扩大。"""
        page = _ground_page(chapter.PAGE, HITS)
        preset = compile_page(page, STEP).bindings
        del preset["dynamic"]
        preset["actions"] = ["tap_element", "wait_until_visible", "tap_outside", "press_back", "back"]
        self.assertNotIn("back", compile_page(page, {**STEP, "vac": preset}).bindings["actions"])
        targets = preset["targets"]
        for change in [{"screen": "other"}, {"package": "other.package"}, {"actions": ["tap_element"]},
                       {"targets": {**targets, "chapters": {"id": "other"}}},
                       {"targets": {**targets, "chapter_dialog": {"id": targets["chapter_dialog"]["id"]}}}]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                compile_page(page, {**STEP, "vac": {**preset, **change}})

    def test_observation_limits(self) -> None:
        """未展开时状态未知。遮挡、歧义和缺失不得提供肯定的定位提示。"""
        page = compile_page(_ground_page(chapter.PAGE, HITS), STEP)
        self.assertIsNone(page.observe(harness.CLOSED)["chapter_dialog"])
        self.assertTrue(page.observe(harness.OPENED)["chapter_dialog"])
        self.assertEqual(page.observe(harness.OPENED.replace(chapter.PACKAGE, "other.app", 1)), {})
        duplicate = harness.OPENED.replace("id/backdrop", "id/chapter_dialog")
        self.assertIsNone(page.observe(duplicate)["chapter_dialog"])
        with self.assertRaisesRegex(ValueError, "界面树"):
            page.observe("<incomplete>")

    def test_criteria_partition(self) -> None:
        """验收项必须逐条关联或说明缺口，不能用无关页面或只读动作替代业务操作。"""
        pages = {"chapters": compile_page(_ground_page(chapter.PAGE, HITS), STEP)}
        covered = {"AC-2": chapter.LINK}
        check_coverage(covered, chapter.GAP, CRITERIA, pages)
        for coverage, gaps in [(covered, {}), (covered, CRITERIA), ({}, CRITERIA), (covered, {"AC-1": ""}),
                               ({"AC-2": {**chapter.LINK, "trigger": "wait_until_visible"}}, chapter.GAP),
                               ({"AC-2": {**chapter.LINK, "target": "backdrop"}}, chapter.GAP)]:
            with self.subTest(coverage=coverage, gaps=gaps), self.assertRaises(ValueError):
                check_coverage(coverage, gaps, CRITERIA, pages)

    def test_state_only(self) -> None:
        """状态核对可以先点击入口，但不能把弹层关掉之后才去检查它是否关闭。"""
        definition = deepcopy(chapter.PAGE)
        definition["classes"]["Widget"]["actions"] = ["press_back"]
        page = compile_page(_ground_page(definition, HITS), STEP)
        link = {**chapter.LINK, "trigger": ""}
        enter, wait, outside = harness.CHECK["request"]["steps"]
        rule = {"target": "chapter_dialog", "property": "visible", "expected": True}
        check_plan({"steps": [enter, wait], "expect": [rule]}, page, link)
        close = {"action": "press_back", "target": "chapter_dialog"}
        for gesture in [outside, close, {**close, "target": "chapters"}]:
            with self.subTest(gesture=gesture), self.assertRaisesRegex(ValueError, "仅核对状态"):
                check_plan({"steps": [enter, wait, gesture], "expect": [{**rule, "expected": False}]}, page, link)

    def test_trigger_order(self) -> None:
        """同一弹层可用于两种交互，按钮、依赖槽和断言须与本次验收关联一致。"""
        definition = deepcopy(chapter.PAGE)
        dialog = definition["classes"]["Dialog"]
        dialog["slots"]["handle"] = "Widget"
        dialog["actions"].extend(["swipe_down", "read_visibility"])
        definition["instances"]["chapter_dialog"]["slots"]["handle"] = "handle"
        definition["instances"]["handle"] = {"id": "drag_handle", "class": "Widget", "sources": ["S5"]}
        handle = {"path": "Panel.tsx", "line": 10, "excerpt": 'testID="drag_handle"', "sha256": "c" * 64}
        page = compile_page(_ground_page(definition, {**HITS, "S5": handle}), STEP)
        links = {"AC-2": chapter.LINK, "AC-3": {**chapter.LINK, "trigger": "swipe_down"}}
        check_coverage(links, chapter.GAP, {**CRITERIA, "AC-3": "下拉关闭"}, {"chapters": page})
        request = harness.CHECK["request"]
        check_plan(request, page, links["AC-2"])
        panel = "chapter_dialog"
        swipe = {"action": "swipe_down", "target": panel}
        read = {"action": "read_visibility", "target": panel}
        tap = request["steps"][-1]
        check_plan({**request, "steps": [swipe, read]}, page, links["AC-3"])
        with self.assertRaisesRegex(ValueError, "指定触发动作"):
            check_plan(request, page, links["AC-3"])
        for steps in [[swipe], [tap, tap], [tap, swipe], [{**tap, "target": "chapters"}]]:
            with self.subTest(steps=steps), self.assertRaises(ValueError):
                check_plan({**request, "steps": steps}, page, chapter.LINK)
        for change in [{"target": "chapter_entry"}, {"property": "position_unchanged"}]:
            rule = {**request["expect"][0], **change}
            with self.subTest(change=change), self.assertRaises(ValueError):
                check_plan({**request, "expect": [rule]}, page, chapter.LINK)


class VersionTests(unittest.TestCase):
    """隔离外部执行，保留版本表、建模校验、事务、历史查询和证据记录。"""

    def setUp(self) -> None:
        """准备真实的版本和产物表，绑定一项运行中尝试。"""
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(verification_schema.SCHEMA)
        self.db.execute(
            """INSERT INTO verification_steps(id,run_id,step_id,step_index,role,attempt_no,status,input_json)
               VALUES ('attempt','run','android',0,'real_test',1,'running','{}')"""
        )
        self.db.commit()
        self.tools = Mock(
            config=STEP, attempt="attempt", task_id="task", criteria=CRITERIA, finished=False, ontology=None,
        )
        self.tools.engine.store.transaction.side_effect = lambda: self.db
        self.run = {"task_id": "task", "id": "run", "repo_commits_json": encode({"app": "first"}),
                    "plan_snapshot_json": encode([STEP])}
        self.tools.engine.bound.return_value = (self.run, {})
        self.tools.observe_ontology.return_value = harness.CLOSED
        self.tools.source_mounts.side_effect = lambda: nullcontext(("default", []))
        self.task = {"assignmentId": "attempt"}
        self.reference = {**chapter.PROPOSAL, "pages": [{"screen": "chapters", "version": 0}]}
        self.builder = OntologySession(self.tools, "project")
        self.builder.sources.add_hits(list(HITS.values()))

    def test_scope_isolation(self) -> None:
        """不同项目、仓库登记、应用和权限预设不共享控件。"""
        repo = Repository("app", "客户端", "app", Path("app"), "remote", "main", True)
        scope = get_ontology_scope("demo", repo, STEP)
        self.assertNotEqual(scope, get_ontology_scope("other", repo, STEP))
        self.assertNotEqual(scope, get_ontology_scope("demo", replace(repo, remote_url="other"), STEP))
        for change in [{"repository_id": "other"}, {"package": "other.app"}, {"skill": "other"},
                       {"vac": {"targets": {}}}]:
            self.assertNotEqual(scope, get_ontology_scope("demo", repo, {**STEP, **change}))
        self.builder.publish(chapter.PROPOSAL)
        self.assertEqual(ontology_dao.list_versions(self.db, "other"), {})

    def _bound_builder(self) -> OntologySession:
        """为授权测试提供真实的工具分派，仓库和设备使用替身。

        Returns:
            只可读取当前尝试所用仓库的建模器。
        """
        directory = self.enterContext(tempfile.TemporaryDirectory())
        context = {
            "acceptance_criteria": [{"id": key, "description": text} for key, text in CRITERIA.items()],
            "repositories": [{"id": "app", "permissions": {"read": True, "write_paths": [], "execute": False}}],
        }
        job = {"id": "attempt", "task_id": "task", "input_json": encode(context)}
        repos = {"app": Mock(environment="default")}
        engine = self.tools.engine
        engine.closed = False
        engine.verify_version.return_value = repos
        tools = TestTools(engine, job, repos, {**STEP, "role": "real_test"}, directory, threading.Lock(), Mock())
        self.addCleanup(tools.close)
        return OntologySession(tools, "project")

    def test_revoked_search(self) -> None:
        """搜索返回后权限被撤销时，不能把命中发给模型或分配证据编号。"""
        builder = self._bound_builder()
        tools = builder.tools
        tools.executor.search_source.return_value = {"matches": list(HITS.values()), "truncated": False}
        tools.engine.verify_version.side_effect = [tools.repos, {}]
        with self.assertRaisesRegex(FatalToolError, "权限已变化"):
            builder.call(self.task, "vac_source_search", {"query": "testID", "path_filter": ""}, "find")
        with self.assertRaisesRegex(ValueError, "本次源码证据"):
            builder.sources.resolve("entry", ["S1"])
        self.assertIn("权限已变化", tools.execution_error)
        tools.device.call.assert_not_called()

    def test_search_failure(self) -> None:
        """超时属于执行异常，不能继续向 Tester 提供上次读取的内容。"""
        builder = self._bound_builder()
        tools = builder.tools
        tools.executor.search_source.side_effect = BackendError("容器超时")
        with self.assertRaisesRegex(FatalToolError, "容器超时"):
            builder.call(self.task, "vac_source_search", {"query": "testID", "path_filter": ""}, "find")
        with self.assertRaisesRegex(FatalToolError, "容器超时"):
            builder.call(self.task, "vac_capability_read", {"id": "index"}, "retry")
        self.assertEqual(ontology_dao.list_versions(self.db, "project"), {})

    def test_builder_boundaries(self) -> None:
        """错误尝试、附带路径命令、缺失授权和建模结束后都不能再次导出源码。"""
        builder = self._bound_builder()
        args = {"query": "testID", "path_filter": ""}
        for identity, query in [({"assignmentId": "old"}, args), (self.task, {**args, "repository_id": "other"}),
                                (self.task, {**args, "query": "first\nsecond"})]:
            with self.subTest(query=query), self.assertRaises(ValueError):
                builder.call(identity, "vac_source_search", query, "find")
        builder.tools.permissions.clear()
        with self.assertRaisesRegex(FatalToolError, "源码建模"):
            builder.call(self.task, "vac_source_search", args, "denied")
        builder.tools.finished = True
        with self.assertRaisesRegex(ValueError, "已结束"):
            builder.call(self.task, "vac_source_search", args, "late")
        builder.tools.executor.search_source.assert_not_called()
        builder.tools.repos["app"].export.assert_not_called()

    def test_fixed_version(self) -> None:
        """必须先查才能复用，后续发布不改变 Tester 读到的版本和验收关联。"""
        original = self.builder.publish(chapter.PROPOSAL)
        second = OntologySession(self.tools, "project")
        with self.assertRaisesRegex(ValueError, "已复核"):
            second.publish(self.reference)
        page = second.call(self.task, "vac_ontology_read", {"screen": "chapters"}, "reuse")
        self.assertTrue(page["reusable"])
        page["page"]["instances"].clear()
        reused = second.publish(self.reference)
        self.assertEqual(reused.versions, {"chapters": 0})
        self.tools.executor.source_digests.assert_not_called()
        entry = self.db.execute("SELECT content FROM verification_artifacts ORDER BY rowid DESC").fetchone()
        self.assertEqual(json.loads(entry["content"])["reused"], ["chapters"])
        second.sources.add_hits(list(HITS.values()))
        change = deepcopy(chapter.PROPOSAL)
        change["pages"][0]["instances"]["chapter_dialog"]["label"] = "章节面板"
        updated = second.publish(change)
        self.assertEqual(updated.versions, {"chapters": 1})
        self.assertEqual(original.read("chapters")["page"]["instances"]["chapter_dialog"]["label"], "章节详情")
        self.assertEqual(reused.read("chapters"), original.read("chapters"))
        with self.assertRaisesRegex(ValueError, "范围"):
            reused.read("other")

    def test_changed_commit(self) -> None:
        """无关提交可复用，经核对发生变更或删除的来源必须重新取证。"""
        self.builder.publish(chapter.PROPOSAL)
        self.run["repo_commits_json"] = encode({"app": "second"})
        second = OntologySession(self.tools, "project")
        digests = self.tools.executor.source_digests
        digests.return_value = {"Chapters.tsx": "a" * 64}
        result = second.call(self.task, "vac_ontology_read", {"screen": "chapters"}, "unchanged")
        self.assertTrue(result["reusable"])
        digests.assert_called_once_with("attempt", "default", [], "app", ["Chapters.tsx"])
        self.assertEqual(second.publish(self.reference).versions, {"chapters": 0})
        for current in [{"Chapters.tsx": "b" * 64}, {}]:
            digests.return_value = current
            stale = second.call(self.task, "vac_ontology_read", {"screen": "chapters"}, "stale")
            self.assertFalse(stale["reusable"])
            self.assertEqual(stale["changed"], ["Chapters.tsx"])
            self.assertNotIn("page", stale)
            with self.assertRaisesRegex(ValueError, "已复核"):
                second.publish(self.reference)
        second.sources.add_hits([{**hit, "sha256": "b" * 64} for hit in HITS.values()])
        self.assertEqual(second.publish(chapter.PROPOSAL).versions, {"chapters": 1})

    def test_concurrent_publish(self) -> None:
        """同义结果复用，过期尝试不得覆盖他人的新定义。"""
        contender = OntologySession(self.tools, "project")
        contender.sources.add_hits(list(HITS.values()))
        self.builder.publish(chapter.PROPOSAL)
        same = deepcopy(chapter.PROPOSAL)
        same["pages"][0]["classes"]["Dialog"]["actions"].reverse()
        self.assertEqual(contender.publish(same).versions, {"chapters": 0})
        same["pages"][0]["instances"]["chapter_dialog"]["label"] = "其他名称"
        with self.assertRaisesRegex(ValueError, "新版本"):
            contender.publish(same)
        self.assertEqual(ontology_dao.list_versions(self.db, "project"), {"chapters": 0})

    def test_publication_rollback(self) -> None:
        """记录失败、取消和受测版本变化均不能留下半份本体。"""
        with (
            patch("sa.db.verification_dao.save_artifact", side_effect=ValueError("存档失败")),
            self.assertRaisesRegex(ValueError, "存档失败"),
        ):
            self.builder.publish(chapter.PROPOSAL)
        self.assertEqual(ontology_dao.list_versions(self.db, "project"), {})
        self.tools.engine.bound.side_effect = ValueError("尝试已结束")
        with self.assertRaisesRegex(ValueError, "已结束"):
            self.builder.publish(chapter.PROPOSAL)
        self.tools.engine.bound.side_effect = None
        self.run["repo_commits_json"] = encode({"app": "second"})
        with self.assertRaisesRegex(ValueError, "受测提交"):
            self.builder.publish(chapter.PROPOSAL)
        self.assertEqual(ontology_dao.list_versions(self.db, "project"), {})

    def test_damaged_page(self) -> None:
        """定义与摘要不一致时拒绝使用。"""
        self.builder.publish(chapter.PROPOSAL)
        self.db.execute("UPDATE verification_ontology_versions SET definition_json='{}'")
        second = OntologySession(self.tools, "project")
        with self.assertRaisesRegex(ValueError, "摘要"):
            second.call(self.task, "vac_ontology_read", {"screen": "chapters"}, "read")

    def test_tester_boundary(self) -> None:
        """Tester 只能引用已关联的验收项，不能跳过建模或自己注入选择器。"""
        snapshot = self.builder.publish(chapter.PROPOSAL)
        rules = {"checks": [harness.CHECK]}
        with self.assertRaisesRegex(ValueError, "尚未发布"):
            bind_rules(rules, STEP, list(CRITERIA))
        for change in [{"criterion_id": "AC-1"}, {"targets": {}}, {"screen": "other"}]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                bind_rules({"checks": [{**harness.CHECK, **change}]}, STEP, list(CRITERIA), snapshot)
        bound = bind_rules(rules, STEP, list(CRITERIA), snapshot)
        self.assertEqual(bound[0][1]["package"], chapter.PACKAGE)
