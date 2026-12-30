"""以 #4729 的弹层交互为例。源码、会话回复和设备树均为测试夹具。"""

import json
import unittest
from collections.abc import Callable
from copy import deepcopy
from unittest.mock import Mock

import test_verification as harness

from sa.db import ontology_dao
from sa.execution.docker import WorkspaceMount
from sa.execution.source_search import search_source, source_digests
from sa.repositories.git import _git
from sa.verification.protocol import encode
from sa.workers.runtime import WorkerOutput
from sa.workers.tools import BoundWorkerTools, WorkerIdentity

PACKAGE = "com.example.reader"
SOURCE = """<View testID="com.example.reader:id/chapters">
  <Button testID="com.example.reader:id/chapter_entry" onPress={open} />
  <Pressable testID="com.example.reader:id/backdrop" onPress={close} />
  <Panel testID="com.example.reader:id/chapter_dialog" />
</View>
"""
OPENED = harness.OPENED.replace('id/backdrop"', 'id/backdrop" clickable="true" enabled="true"')
SPEC = {
    "step_id": "app:android",
    "screen": "chapters",
    "prepare": ["chapter_entry"],
    "target": "chapter_dialog",
    "property": "visible",
    "expected": False,
    "trigger": {"action": "tap", "target": "backdrop", "exclude": "chapter_dialog"},
}
NAMES = ["chapters", "chapter_entry", "backdrop", "chapter_dialog"]
PROPOSAL = {
    "terms": {name: {"definition": name + " 控件", "sources": [f"S{i}"]} for i, name in enumerate(NAMES, 1)},
    "mappings": {name: {"id": PACKAGE + ":id/" + name, "sources": [f"S{i}"]} for i, name in enumerate(NAMES, 1)},
    "relations": [{"from": "chapter_dialog", "type": "instance_of", "to": "react-native:view", "sources": ["S4"]}],
    "constraints": [{"term": "backdrop", "rule": "需要已注册关闭回调", "sources": ["S3"]}],
}
CHECK = {
    "criterion_id": "AC-2",
    "request": {
        "steps": [
            {"action": "tap", "target": "chapter_entry"},
            {"action": "wait_until", "target": "chapter_dialog"},
            {
                "action": "tap",
                "target": "backdrop",
                "point": {"safe_point": {"subtract": [{"bounds": "backdrop"}, {"bounds": "chapter_dialog"}]}},
            },
        ],
        "expect": [{"target": "chapter_dialog", "property": "visible", "expected": False}],
    },
}


class OntologyFlowTests(unittest.TestCase):
    """用正式调度、只读 Git 导出和 SQLite 测试建模、生成规则与执行的交接。"""

    setUp = harness.VerificationTests.setUp
    open = harness.VerificationTests.open
    run_step = harness.VerificationTests.run_step

    def _start_ontology(self, *, publish: bool = True, start: bool = True) -> None:
        """在临时任务分支加入章节页，启用建模并运行首个编码节点。"""
        (self.path / "Chapters.tsx").write_text(SOURCE, encoding="utf8")
        _git(self.path, "add", "Chapters.tsx")
        _git(self.path, "commit", "-m", "章节详情页")
        self.head = _git(self.path, "rev-parse", "HEAD")
        self.engine.confirm_criteria(
            "task",
            [
                {"id": "AC-1", "description": "回归通过"},
                {"id": "AC-2", "description": "点击章节详情弹层外空白处，弹层关闭", "vac": SPEC},
            ],
        )
        harness.select_device_plan(self, "")
        inventory = self.engine.plans.inventory()
        self.assertEqual(set(inventory["ontologyPrompts"]), {"builder", "tester"})
        repo = inventory["repositories"][0]
        repo["config"]["steps"]["android"]["ontology"] = True
        self.engine.plans.save_form(
            {
                "project": "demo",
                "repository": "app",
                "revision": repo["revision"],
                "config": repo["config"],
            }
        )
        revision = self.engine.view("task")["planRevision"]
        self.engine.select_plans("task", [{"repository_id": "app", "plan_id": "basic"}], revision)
        self.assertNotIn("builderPrompts", self.engine.view("task"))
        harness.simulate_session(self)
        self.executor.search_source.side_effect = self._search_source
        self.executor.source_digests.side_effect = lambda _id, _env, mounts, _repo, paths: source_digests(
            mounts[0].path,
            paths,
        )
        self.client.call.side_effect = [harness.CLOSED, "", OPENED, OPENED, "", harness.CLOSED, harness.CLOSED]
        self.proposal = deepcopy(PROPOSAL)
        self.rules = {"checks": [deepcopy(CHECK)]}
        self.sessions = []
        if publish:
            manifest = self.engine.maintain_ontology("task", "app", ["react-native"], None)
            self.assertEqual(
                manifest, {"version": 1, "dependencies": {"react-native": 1}, "metamodel": 1, "frameworks": {}}
            )
            self.assertEqual(self.engine.view("task")["knowledge"]["repositories"]["app"]["targets"], sorted(NAMES))
            self.client.call.assert_not_called()
        if not start:
            return
        self.engine.start("task", expected_commits={"app": self.head}, knowledge_versions={"app": 1})
        run = self.run_step()
        self.assertEqual(run["status"], "running", run["error"])

    def _search_source(
        self,
        attempt: str,
        environment: str,
        mounts: list[WorkspaceMount],
        repo: str,
        query: str,
        path_filter: str,
    ) -> dict:
        """在实际导出的受测版本运行与容器相同的搜索程序。

        Args:
            attempt: 获得这次搜索授权的尝试。
            environment: 仓库环境。
            mounts: 验证服务导出的只读仓库。
            repo: 本次受测仓库。
            query: 字面搜索词。
            path_filter: 只匹配包含该文本的路径。

        Returns:
            实际命中的源码行及其摘要。
        """
        self.assertTrue(attempt)
        self.assertEqual((environment, repo), ("default", "app"))
        self.assertEqual([(m.repository_id, m.access) for m in mounts], [("app", "read")])
        self.assertNotEqual(mounts[0].path, self.path)
        return search_source(mounts[0].path, query, path_filter)

    def factory(self, identity: WorkerIdentity, tools: BoundWorkerTools) -> Mock:
        """仅替换模型回复，保留每个 Worker 的工具注册、身份检查和会话记录。

        Args:
            identity: 本次会话的独立身份。
            tools: 已绑定身份的工具集。

        Returns:
            使用测试夹具的运行时。
        """
        default = harness.VerificationTests.factory(self, identity, tools)

        def turn(task: dict, text: str, session: str | None, record: Callable) -> WorkerOutput:
            """建模和测试通过公开工具查询同一批有来源的实例。

            Args:
                task: 当前委派和角色指令。
                text: SA 提交的本轮任务上下文。
                session: 需要续接的会话，建模和规则生成时均为空。
                record: 保存会话标识的回调。

            Returns:
                建模候选、测试规则或原编码节点的结果。
            """
            if not tools or task.get("vacRole") == "reviewer" or json.loads(text)["role"] == "coding_test":
                return default.run_turn(task, text, session, record)
            context = json.loads(text)
            if session:
                self.assertEqual(session, identity.worker_id)
                record(session, "revision")
                return WorkerOutput("result", encode(self.rules))
            self.sessions.append((context["role"], identity.worker_id))
            record(identity.worker_id, "turn")
            names = {tool["name"] for tool in tools.definitions(task)}
            if context["role"] == "ontology_builder":
                self.assertIn("build-ontology", task["verificationPrompt"])
                self.assertEqual(names, {"source_search", "source_context"})
                self.assertNotIn("acceptance_criteria", context)
                if context["previous_ids"]:
                    self.assertEqual(context["previous_ids"], sorted(NAMES))
                with self.assertRaisesRegex(ValueError, "仅允许"):
                    tools.call(task, "device_action", {}, "denied")
                hits = tools.call(task, "source_search", {"query": PACKAGE + ":id/", "path_filter": ""}, "find")
                self.assertEqual([hit["ref"] for hit in hits["matches"]], ["S1", "S2", "S3", "S4"])
                return WorkerOutput("result", encode(self.proposal))
            self.assertEqual(
                names, {"test_read", "artifact_read", "vac_capability_read", "browse_semantics", "resolve_semantics"}
            )
            self.assertIn("resolve_semantics", task["verificationPrompt"])
            expected = {item["id"] for item in context["acceptance_criteria"] if item.get("vac")}
            self.assertEqual(set(context["ontology"]["coverage"]), expected)
            remaining = {item["id"] for item in context["acceptance_criteria"]} - expected
            self.assertEqual(set(context["ontology"]["gaps"]), remaining)
            self.assertNotIn("terms", context["ontology"])
            self.assertEqual(context["acceptance_criteria"][1]["vac"], SPEC)
            ids = tools.call(task, "browse_semantics", {"query": "chapter_dialog"}, "browse")
            self.assertEqual(ids, {"ids": ["chapter_dialog"]})
            term = tools.call(task, "resolve_semantics", {"id": "chapter_dialog"}, "resolve")
            self.assertEqual(term["relations"][0]["to"], "react-native:view")
            self.assertNotIn("excerpt", encode(term))
            self.assertEqual(term["evidence"]["Chapters.tsx#4"]["line"], 4)
            self.assertEqual(len(term["evidence"]["Chapters.tsx#4"]["sha256"]), 64)
            with self.assertRaisesRegex(ValueError, "未授权"):
                tools.call(task, "source_search", {"query": "x", "path_filter": ""}, "denied")
            with self.assertRaisesRegex(ValueError, "未授权"):
                tools.call(task, "vac_capability_read", {"id": "tap_outside"}, "denied")
            return WorkerOutput("result", encode(self.rules))

        return Mock(run_turn=turn)

    def test_first_build(self) -> None:
        """证据文件指向受测提交。只在两个会话都退出后才发送手势。"""
        self._start_ontology()
        replies = iter(self.client.call.side_effect)

        def respond(name: str, arguments: dict, *, timeout: float = 20) -> str:
            """执行前需要找到对当前程序的独立审批。

            Args:
                name: SA 驱动请求的观察或手势。
                arguments: 当前动作参数。
                timeout: 当前操作可用时限，单位为秒。

            Returns:
                夹具中的下一份界面树或动作回执。
            """
            with self.store.transaction() as db:
                review = db.execute(
                    "SELECT content FROM verification_artifacts WHERE kind='review_decision'"
                ).fetchone()
                self.assertEqual(json.loads(review[0])["decision"], "execute")
            self.assertIn(name, {"device_ui_tree", "device_action"})
            self.assertIsInstance(arguments, dict)
            self.assertGreater(timeout, 0)
            return next(replies)

        self.client.call.side_effect = respond
        run = self.run_step()
        self.assertEqual(run["status"], "verified", run["error"])
        self.assertEqual(run["builderPrompts"], {})
        self.assertNotIn("ontology_scope", run["steps"][-1])
        self.assertEqual([role for role, _ in self.sessions], ["ontology_builder", "real_test"])
        self.assertEqual(len({worker for _, worker in self.sessions}), 2)
        build = next(r for r in run["artifacts"] if r["kind"] == "ontology_snapshot")
        data = json.loads(self.engine.read_artifact("task", build["id"])["content"])
        self.assertEqual(data["version"], 1)
        self.assertEqual(data["dependencies"], {"react-native": 1})
        request = next(r["detail"]["data"] for r in run["artifacts"] if r["kind"] == "vac_request")
        self.assertEqual(request["ontology"]["version"], 1)
        self.assertEqual(request["bindings"]["spec"], SPEC)
        self.assertEqual(request["steps"][-1]["exclude"], "chapter_dialog")
        self.assertEqual(request["bindings"]["targets"]["chapter_dialog"], {"id": PACKAGE + ":id/chapter_dialog"})
        self.assertEqual(run["attempts"][-1]["output"]["uncovered"], ["AC-1"])

    def test_reuse_fresh_evidence(self) -> None:
        """无关提交复用旧定义。再次点击失败时，旧报告不能使新验收通过。"""
        self._start_ontology()
        first = self.run_step()
        self.assertEqual(first["status"], "verified", first["error"])
        _git(self.path, "commit", "--allow-empty", "-m", "不改变章节页")
        self.head = _git(self.path, "rev-parse", "HEAD")
        self.sessions.clear()
        self.client.call.side_effect = [
            harness.CLOSED,
            "",
            OPENED,
            OPENED,
            "",
            OPENED,
            OPENED,
        ]
        self.engine.start("task", expected_commits={"app": self.head}, knowledge_versions={"app": 1})
        self.assertEqual(self.run_step()["status"], "running")
        second = self.run_step()
        self.assertEqual(second["status"], "failed", second["error"])
        self.assertEqual(second["attempts"][-1]["result"], "fail", second["error"])
        self.executor.search_source.assert_called_once()
        self.executor.source_digests.assert_called_once()
        entry = next(r for r in second["artifacts"] if r["kind"] == "ontology_snapshot")
        record = json.loads(self.engine.read_artifact("task", entry["id"])["content"])
        self.assertEqual(record["version"], 1)
        self.assertEqual([role for role, _ in self.sessions], ["real_test"])
        report = next(r["detail"] for r in second["artifacts"] if r["kind"] == "vac_report")
        assertion = report["assertions"][0]
        self.assertEqual((assertion["expected"], assertion["observed"], assertion["result"]), (False, True, "fail"))
        self.assertEqual(self.engine.view("task", first["id"])["run"]["status"], "verified")

    def test_no_publication(self) -> None:
        """普通启动不会隐式初始化，即使仓库已有旧页面。"""
        with self.assertRaisesRegex(ValueError, "尚未初始化"):
            self._start_ontology(publish=False)
        self.assertEqual(self.sessions, [])
        self.client.call.assert_not_called()

    def test_no_evidence(self) -> None:
        """跨提交失效时不启动 Tester，不发送设备手势，不发布新版本。"""
        self._start_ontology(start=False)
        (self.path / "Chapters.tsx").write_text(SOURCE + "// changed", encoding="utf8")
        _git(self.path, "add", "Chapters.tsx")
        _git(self.path, "commit", "-m", "更新章节实现")
        self.head = _git(self.path, "rev-parse", "HEAD")
        self.engine.start("task", expected_commits={"app": self.head}, knowledge_versions={"app": 1})
        self.assertEqual(self.run_step()["status"], "running")
        run = self.run_step()
        self.assertEqual(run["status"], "inconclusive", run["error"])
        self.assertEqual([role for role, _ in self.sessions], ["ontology_builder"])
        self.assertIn("来源已变化", run["attempts"][-1]["output"]["summary"])
        self.client.call.assert_not_called()
        with self.store.transaction() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM ontology_versions WHERE kind='project'").fetchone()[0], 1)

    def test_preflight_all(self) -> None:
        """第二项重复提交或试图补救，整批均不得发出手势。"""
        self._start_ontology()
        extra = deepcopy(CHECK)
        extra["request"]["steps"].append({"action": "back", "target": "chapter_dialog"})
        self.rules["checks"].append(extra)
        run = self.run_step()
        self.assertEqual(run["status"], "failed")
        self.assertIn("重复执行", run["error"])
        self.client.call.assert_not_called()
        self.assertNotIn("vac_report", {r["kind"] for r in run["artifacts"]})

    def test_reverse_assertion(self) -> None:
        """Tester 不得把不能关闭修改为预期可见。"""
        self._start_ontology()
        self.rules["checks"][0]["request"]["expect"][0]["expected"] = True
        run = self.run_step()
        self.assertIn("已确认", run["error"])
        self.client.call.assert_not_called()

    def test_invalid_builder(self) -> None:
        """无效来源或未授权仓库不会留下部分发布。"""
        self._start_ontology(start=False, publish=False)
        with self.assertRaisesRegex(ValueError, "无权维护"):
            self.engine.maintain_ontology("task", "other", ["react-native"], None)
        self.proposal["mappings"]["backdrop"]["sources"] = ["S99"]
        with self.assertRaisesRegex(ValueError, "证据"):
            self.engine.maintain_ontology("task", "app", ["react-native"], None)
        with self.store.transaction() as db:
            self.assertIsNone(db.execute("SELECT 1 FROM ontology_versions").fetchone())
        self.client.call.assert_not_called()

    def test_changed_preview(self) -> None:
        """预览后发布了新知识，启动时须要求重新确认。"""
        self._start_ontology(start=False)
        preview = self.engine.preview_commits("task")
        self.assertEqual(preview["knowledgeVersions"], {"app": 1})
        with self.assertRaisesRegex(ValueError, "请先确认"):
            self.engine.start("task", expected_commits=preview["commits"])
        self.proposal["terms"]["chapters"]["definition"] = "更新后的章节页"
        updated = self.engine.maintain_ontology("task", "app", ["react-native"], 1)
        self.assertEqual(updated["version"], 2)
        self.assertEqual(updated["dependencies"], {"react-native": 1})
        with self.assertRaisesRegex(ValueError, "知识版本已变化"):
            self.engine.start(
                "task", expected_commits=preview["commits"], knowledge_versions=preview["knowledgeVersions"]
            )
        self.assertIsNone(self.engine.view("task")["run"])
        self.client.call.assert_not_called()

    def test_pinned_run(self) -> None:
        """模拟别的任务并发更新项目，本次仍按启动时冻结的版本执行。"""
        self._start_ontology()
        with self.store.transaction() as db:
            scope = db.execute("SELECT scope FROM ontology_versions WHERE kind='project'").fetchone()[0]
            snapshot = ontology_dao.load_snapshot(db, scope, 1)
            snapshot.project["mappings"].pop("backdrop")
            ontology_dao.publish_version(db, "project", scope, snapshot.project, 1, self.head)
        run = self.run_step()
        self.assertEqual(run["status"], "verified", run["error"])
        request = next(r["detail"]["data"] for r in run["artifacts"] if r["kind"] == "vac_request")
        self.assertEqual(request["ontology"]["version"], 1)
        self.assertEqual(self.engine.view("task")["knowledge"]["repositories"]["app"]["version"], 2)

    def test_revoked_access(self) -> None:
        """源码搜索期间撤回授权，丢弃返回值并释放 Builder。"""
        self._start_ontology(publish=False, start=False)

        def revoke(*args: object) -> dict:
            """在搜索读取文件后、返回命中前撤销仓库读取授权。"""
            result = self._search_source(*args)
            with self.store.transaction() as db:
                db.execute("UPDATE repository_requests SET granted_access=NULL WHERE task_id='task'")
            return result

        self.executor.search_source.side_effect = revoke
        with self.assertRaisesRegex(ValueError, "无权维护"):
            self.engine.maintain_ontology("task", "app", ["react-native"], None)
        self.assertFalse(self.engine.sessions.active)
        self.executor.stop_task.assert_called()
        with self.store.transaction() as db:
            self.assertIsNone(db.execute("SELECT 1 FROM ontology_versions").fetchone())
        self.client.call.assert_not_called()

    def test_invalid_second_spec(self) -> None:
        """首项有效但第二项改写了预期时，首项也不能发生任何设备交互。"""
        self._start_ontology(start=False)
        items = self.engine.view("task")["criteria"]
        items[0].update(description="另一入口执行相同动作", vac=SPEC)
        self.engine.confirm_criteria("task", items)
        self.engine.start("task", expected_commits={"app": self.head}, knowledge_versions={"app": 1})
        coding = self.run_step()
        self.assertEqual(coding["status"], "running", coding["error"])
        self.assertEqual(coding["attempts"][0]["covered_ac"], [])
        extra = deepcopy(CHECK)
        extra["criterion_id"] = "AC-1"
        extra["request"]["expect"][0]["expected"] = True
        self.rules["checks"].append(extra)
        run = self.run_step()
        self.assertEqual(run["status"], "failed")
        self.assertIn("已确认", run["error"])
        self.client.call.assert_not_called()
        self.assertNotIn("vac_request", {r["kind"] for r in run["artifacts"]})

    def test_damaged_dependency(self) -> None:
        """知识损坏时清单仍可查看，启用该领域的验证启动前失败。"""
        self._start_ontology(start=False)
        with self.store.transaction() as db:
            db.execute("UPDATE ontology_versions SET digest='invalid' WHERE kind='domain'")
        data = self.engine.view("task")
        self.assertIn("摘要不匹配", data["knowledge"]["repositories"]["app"]["error"])
        self.assertEqual(data["criteria"][1]["vac"], SPEC)
        with self.assertRaisesRegex(ValueError, "摘要不匹配"):
            self.engine.start("task", expected_commits={"app": self.head}, knowledge_versions={"app": 1})
        self.assertIsNone(self.engine.view("task")["run"])
        self.client.call.assert_not_called()

    def test_independent_domains(self) -> None:
        """只发布平台领域时不构建项目，后续项目复用同一份受信定义。"""
        self._start_ontology(publish=False, start=False)
        self.executor.search_source.reset_mock()
        selected = ["react-native", "web"]
        initial = dict.fromkeys(selected)
        versions = self.engine.initialize_domains("task", selected, initial)
        self.assertEqual(versions, {"react-native": 1, "web": 1})
        self.assertEqual(self.engine.initialize_domains("task", selected, versions), versions)
        info = self.engine.view("task")["knowledge"]
        self.assertEqual(info["domainVersions"]["web"], 1)
        self.assertIsNone(info["repositories"]["app"]["version"])
        self.assertEqual(self.sessions, [])
        self.executor.search_source.assert_not_called()
        self.client.call.assert_not_called()
        with self.assertRaisesRegex(ValueError, "基线"):
            self.engine.initialize_domains("task", ["web"], {"web": True})
        manifest = self.engine.maintain_ontology("task", "app", ["react-native"], None)
        self.assertEqual(manifest["dependencies"], {"react-native": 1})
        self.assertEqual([role for role, _ in self.sessions], ["ontology_builder"])
