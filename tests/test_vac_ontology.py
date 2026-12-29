"""以 #4729 的弹层交互为例。源码、会话回复和设备树均为测试夹具。"""

import json
import unittest
from collections.abc import Callable
from copy import deepcopy
from unittest.mock import Mock

import test_verification as harness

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
LINK = {"screen": "chapters", "target": "chapter_dialog", "trigger": "tap_outside"}
GAP = {"AC-1": "回归命令需要交给编码测试执行"}
PAGE = {
    "screen": "chapters",
    "classes": {
        "Widget": {"slots": {"visible": "bool"}},
        "Button": {"parent": "Widget", "actions": ["tap_element"]},
        "Dialog": {
            "parent": "Widget", "slots": {"outside": "Widget"},
            "actions": ["wait_until_visible", "tap_outside", "press_back"],
        },
    },
    "instances": {
        "chapters": {"class": "Widget", "id": PACKAGE + ":id/chapters", "sources": ["S1"]},
        "chapter_entry": {"class": "Button", "id": PACKAGE + ":id/chapter_entry", "sources": ["S2"]},
        "backdrop": {"class": "Widget", "id": PACKAGE + ":id/backdrop", "sources": ["S3"]},
        "chapter_dialog": {
            "class": "Dialog", "label": "章节详情", "id": PACKAGE + ":id/chapter_dialog",
            "slots": {"outside": "backdrop"}, "sources": ["S4", "S3"],
        },
    },
}
PROPOSAL = {"pages": [PAGE], "coverage": {"AC-2": LINK}, "gaps": GAP}


class OntologyFlowTests(unittest.TestCase):
    """用正式调度、只读 Git 导出和 SQLite 测试建模、生成规则与执行的交接。"""

    setUp = harness.VerificationTests.setUp
    open = harness.VerificationTests.open
    run_step = harness.VerificationTests.run_step

    def _start_ontology(self) -> None:
        """在临时任务分支加入章节页，启用建模并运行首个编码节点。"""
        (self.path / "Chapters.tsx").write_text(SOURCE, encoding="utf8")
        _git(self.path, "add", "Chapters.tsx")
        _git(self.path, "commit", "-m", "章节详情页")
        self.head = _git(self.path, "rev-parse", "HEAD")
        self.engine.confirm_criteria("task", [
            {"id": "AC-1", "description": "回归通过"},
            {"id": "AC-2", "description": "点击章节详情弹层外空白处，弹层关闭"},
        ])
        harness.select_device_plan(self, "")
        inventory = self.engine.plans.inventory()
        self.assertEqual(set(inventory["ontologyPrompts"]), {"builder", "tester"})
        repo = inventory["repositories"][0]
        repo["config"]["steps"]["android"]["ontology"] = True
        self.engine.plans.save_form({
            "project": "demo", "repository": "app", "revision": repo["revision"], "config": repo["config"],
        })
        revision = self.engine.view("task")["planRevision"]
        self.engine.select_plans("task", [{"repository_id": "app", "plan_id": "basic"}], revision)
        self.assertIn("build-ontology", self.engine.view("task")["builderPrompts"]["app:android"])
        harness.simulate_session(self)
        self.executor.search_source.side_effect = self._search_source
        self.executor.source_digests.side_effect = lambda _id, _env, mounts, _repo, paths: source_digests(
            mounts[0].path, paths,
        )
        self.client.call.side_effect = [harness.CLOSED, *self.client.call.side_effect]
        self.proposal = deepcopy(PROPOSAL)
        self.rules = {"checks": [deepcopy(harness.CHECK)]}
        self.sessions = []
        self.engine.start("task", expected_commits={"app": self.head})
        run = self.run_step()
        self.assertEqual(run["status"], "running", run["error"])

    def _search_source(
        self, attempt: str, environment: str, mounts: list[WorkspaceMount], repo: str, query: str, path_filter: str,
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
            if not tools or session or json.loads(text)["role"] == "coding_test":
                return default.run_turn(task, text, session, record)
            context = json.loads(text)
            self.assertIsNone(session)
            self.sessions.append((context["role"], identity.worker_id))
            record(identity.worker_id, "turn")
            names = {tool["name"] for tool in tools.definitions(task)}
            reads = {"test_read", "artifact_read", "vac_capability_read", "vac_ontology_read"}
            if context["role"] == "ontology_builder":
                self.assertIn("build-ontology", task["verificationPrompt"])
                self.assertEqual(names, reads | {"vac_source_search"})
                self.assertEqual(context["node_notes"], "核对界面")
                with self.assertRaisesRegex(ValueError, "未授权"):
                    tools.call(task, "device_action", {}, "denied")
                if context["versions"]:
                    result = tools.call(task, "vac_ontology_read", {"screen": "chapters"}, "history")
                    self.assertTrue(result["reusable"])
                    self.assertEqual(result["version"], 0)
                elif self.proposal["pages"]:
                    hits = tools.call(task, "vac_source_search", {"query": PACKAGE + ":id/", "path_filter": ""}, "find")
                    self.assertEqual([hit["ref"] for hit in hits["matches"]], ["S1", "S2", "S3", "S4"])
                return WorkerOutput("result", encode(self.proposal))
            self.assertEqual(names, reads)
            self.assertIn("vac_ontology_read", task["verificationPrompt"])
            self.assertEqual(context["ontology"]["coverage"], {"AC-2": LINK})
            self.assertEqual(context["ontology"]["gaps"], GAP)
            page = tools.call(task, "vac_ontology_read", {"screen": "chapters"}, "read")
            self.assertEqual(page["version"], 0)
            self.assertIs(page["observed"]["chapter_entry"], True)
            self.assertNotIn("excerpt", encode(page))
            with self.assertRaisesRegex(ValueError, "未授权"):
                tools.call(task, "vac_source_search", {"query": "x", "path_filter": ""}, "denied")
            return WorkerOutput("result", encode(self.rules))

        return Mock(run_turn=turn)

    def test_first_build(self) -> None:
        """证据文件指向受测提交。只在两个会话都退出后才发送手势。"""
        self._start_ontology()
        replies = iter(self.client.call.side_effect)

        def respond(name: str, arguments: dict, *, timeout: float = 20) -> str:
            """建模观测和执行时均无活动 Worker。

            Args:
                name: SA 驱动请求的观察或手势。
                arguments: 当前动作参数。
                timeout: 当前操作可用时限，单位为秒。

            Returns:
                夹具中的下一份界面树或动作回执。
            """
            self.assertFalse(self.engine.sessions.active)
            self.assertIn(name, {"device_ui_tree", "device_action"})
            self.assertIsInstance(arguments, dict)
            self.assertGreater(timeout, 0)
            return next(replies)

        self.client.call.side_effect = respond
        run = self.run_step()
        self.assertEqual(run["status"], "verified", run["error"])
        self.assertIn("build-ontology", run["builderPrompts"]["app:android"])
        self.assertNotIn("ontology_scope", run["steps"][-1])
        self.assertEqual([role for role, _ in self.sessions], ["ontology_builder", "real_test"])
        self.assertEqual(len({worker for _, worker in self.sessions}), 2)
        build = next(r for r in run["artifacts"] if r["kind"] == "ontology_build")
        data = json.loads(self.engine.read_artifact("task", build["id"])["content"])
        self.assertEqual(data["versions"], {"chapters": 0})
        self.assertEqual(data["reused"], [])
        definition = data["pages"]["chapters"]
        self.assertNotIn("AC-2", encode(definition))
        source = definition["instances"]["chapter_dialog"]["sources"][-1]
        self.assertEqual((source["path"], source["line"]), ("Chapters.tsx", 4))
        self.assertEqual(len(source["sha256"]), 64)
        request = next(r["detail"]["data"] for r in run["artifacts"] if r["kind"] == "vac_request")
        self.assertEqual(request["ontology"], {**LINK, "version": 0})
        self.assertEqual(request["bindings"]["targets"]["chapter_dialog"]["outside"], "backdrop")
        self.assertEqual(run["attempts"][-1]["output"]["uncovered"], ["AC-1"])

    def test_reuse_fresh_evidence(self) -> None:
        """无关提交复用旧定义。再次点击失败时，旧报告不能使新验收通过。"""
        self._start_ontology()
        first = self.run_step()
        self.assertEqual(first["status"], "verified", first["error"])
        _git(self.path, "commit", "--allow-empty", "-m", "不改变章节页")
        self.head = _git(self.path, "rev-parse", "HEAD")
        self.proposal["pages"] = [{"screen": "chapters", "version": 0}]
        self.client.call.side_effect = [
            harness.CLOSED, harness.CLOSED, "", harness.OPENED, harness.OPENED, "", harness.OPENED, harness.OPENED,
        ]
        self.engine.start("task", expected_commits={"app": self.head})
        self.assertEqual(self.run_step()["status"], "running")
        second = self.run_step()
        self.assertEqual(second["status"], "failed", second["error"])
        self.assertEqual(second["attempts"][-1]["result"], "fail", second["error"])
        self.executor.search_source.assert_called_once()
        self.executor.source_digests.assert_called_once()
        entry = next(r for r in second["artifacts"] if r["kind"] == "ontology_build")
        record = json.loads(self.engine.read_artifact("task", entry["id"])["content"])
        self.assertEqual(record["reused"], ["chapters"])
        report = next(r["detail"] for r in second["artifacts"] if r["kind"] == "vac_report")
        assertion = report["assertions"][0]
        self.assertEqual((assertion["expected"], assertion["observed"], assertion["result"]), (False, True, "fail"))
        self.assertEqual(self.engine.view("task", first["id"])["run"]["status"], "verified")

    def test_no_evidence(self) -> None:
        """全是缺口时不启动 Tester，不读取设备，不发布页面。"""
        self._start_ontology()
        self.proposal = {"pages": [], "coverage": {}, "gaps": {**GAP, "AC-2": "缺少弹层定位"}}
        run = self.run_step()
        self.assertEqual(run["status"], "inconclusive", run["error"])
        self.assertEqual([role for role, _ in self.sessions], ["ontology_builder"])
        self.assertIn("缺少弹层定位", run["attempts"][-1]["output"]["summary"])
        self.client.call.assert_not_called()
        with self.store.transaction() as db:
            self.assertIsNone(db.execute("SELECT 1 FROM verification_ontology_versions").fetchone())

    def test_preflight_all(self) -> None:
        """第二项试图用返回键补救，整批在取证前拦截，只有建模时的一次只读观测。"""
        self._start_ontology()
        extra = deepcopy(harness.CHECK)
        extra["request"]["steps"].append({"action": "press_back", "target": "chapter_dialog"})
        self.rules["checks"].append(extra)
        run = self.run_step()
        self.assertEqual(run["status"], "failed")
        self.assertIn("指定触发动作", run["error"])
        self.client.call.assert_called_once_with("device_ui_tree", {})
        self.assertNotIn("vac_report", {r["kind"] for r in run["artifacts"]})
