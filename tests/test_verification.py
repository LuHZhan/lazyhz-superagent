"""用临时 Git 任务分支测试真实调度、协议和权限，模型使用可控回复。"""

import hashlib
import json
import os
import tempfile
import time
import unittest
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

from sa.db import verification_dao as records
from sa.db.store import Store
from sa.errors import BackendError
from sa.execution.docker import DockerExecutor
from sa.execution.environments import Environment, EnvironmentCatalog
from sa.repositories.catalog import Repository, RepositoryCatalog
from sa.repositories.git import _git
from sa.tasks.scheduler import Scheduler
from sa.tasks.service import TaskService
from sa.tasks.workspace_tools import WorkspaceTools
from sa.tasks.workspaces import _config_identity
from sa.verification import mumu, vac_replay
from sa.verification.engine import Verification
from sa.verification.protocol import encode, plan, validate
from sa.verification.tools import Device, TestTools
from sa.verification.vac_rules import bind_rules
from sa.verification.workspace import allowed_path
from sa.workers.runtime import WorkerOutput
from sa.workers.worker import Workers

CODE = {"id": "code", "role": "coding_test"}
HUMAN = {"id": "review", "role": "human"}
ITEMS = [{"description": "回归通过"}, {"description": "界面正常"}]
BRANCH = "sa/bug-1-123456789abc"
CHAPTERS = (
    '<hierarchy><node package="com.example.reader" resource-id="com.example.reader:id/chapters" '
    'bounds="[0,0][480,800]"><node package="com.example.reader" resource-id="com.example.reader:id/chapter_entry" '
    'bounds="[10,10][110,60]" clickable="true" enabled="true"/>{}</node></hierarchy>'
)
OPENED = CHAPTERS.format(
    '<node package="com.example.reader" resource-id="com.example.reader:id/backdrop" bounds="[0,0][480,800]"/>'
    '<node package="com.example.reader" resource-id="com.example.reader:id/chapter_dialog" bounds="[0,300][480,800]"/>'
)
CLOSED = CHAPTERS.format("")
CHECK = dict(
    criterion_id="AC-2",
    request=dict(
        steps=[
            dict(action="tap_element", target="chapter_entry"),
            dict(action="wait_until_visible", target="chapter_dialog"),
            dict(action="tap_outside", target="chapter_dialog"),
        ],
        expect=[dict(target="chapter_dialog", property="visible", expected=False)],
    ),
)


def select_device_plan(case, skill, *, write=False):
    """在临时仓库选择带 MuMu 和 Metro 的方案。

    Args:
        case: 已建好任务和临时仓库的测试实例。
        skill: 已安装的 VaC 测试 Skill。
        write: 是否开启编码测试写入。
    """
    case.executor.state_dir = case.root / "state"
    manager = case.root / "nx_main" / "MuMuManager.exe"
    manager.parent.mkdir()
    manager.touch()
    case.enterContext(patch.object(mumu.shutil, "which", return_value="adb"))
    case.file = case.root / "environments.toml"
    case.settings = f"""
[environments.default]
image = "test/expo:1"
[services.metro]
environment = "default"
driver = "expo_metro"
container_port = 8081
publish_host = "127.0.0.1"
allow_outbound = false
[devices.mumu]
type = "android_mumu"
root = '{case.root}'
vm_index = 0
adb_server_port = 5038
"""
    case.file.write_text(case.settings, encoding="utf8")
    case.executor.catalog = EnvironmentCatalog.load(case.file)
    case.executor.image_id.return_value = "sha256:" + "e" * 64
    config = f"""
project = "demo"
repository = "app"
default_plan = "basic"
[plans.basic]
name = "快速验证"
steps = ["code","android"]
[steps.code]
role = "coding_test"
write = {json.dumps(write)}
prompt = "回归"
[steps.android]
role = "real_test"
service = "metro"
device = "mumu"
skill = "{skill}"
prompt = "核对界面"
package = "com.example.reader"
scheme = "exp+reader"
execute = false
"""
    case.engine.plans.save("demo", "app", config, hashlib.sha256(b"").hexdigest())
    revision = case.engine.view("task")["planRevision"]
    case.engine.select_plans("task", [{"repository_id": "app", "plan_id": "basic"}], revision)
    case.client = Device("127.0.0.1:16416", 5038)
    case.client.call = Mock(side_effect=[CLOSED, "", OPENED, OPENED, "", CLOSED, CLOSED])


def simulate_session(case):
    """用当前测试的专用设备模拟已加载受测版本的会话。

    Args:
        case: 已选择设备方案的测试实例。
    """

    @contextmanager
    def session(executor, step, attempt, repo, version, directory, check):
        check()
        case.assertEqual(version, case.head)
        yield case.client, {"commit_id": version}

    case.enterContext(patch.object(mumu, "session", session))


def report(ref, result="pass"):
    return dict(
        result=result,
        description="运行回归",
        summary="回归结果",
        evidence=[dict(criterion_id="AC-1", expected="通过", observed="已执行", references=[ref])],
        artifacts=[ref],
        uncovered=["AC-2"],
        uncertainty=dict(reason="设计有冲突", references=[ref], resume_condition="补充说明")
        if result == "inconclusive"
        else None,
    )


class ProtocolTests(unittest.TestCase):
    def test_white_list(self):
        for path in ["src/a.test.ts", "src/ui/a.test.ts", "tests/test.py"]:
            allowed_path(path, ["src/**/*.test.ts", "tests/**"])
        for path in [
            "tests/../src/app.py",
            "src/a.py",
            "tests//one",
            "tests/.gIt/HEAD",
            "tests\\a",
            "tests/foo:bar",
            "/tests/x",
            "tests/CON",
            "tests/.. /x",
        ]:
            with self.subTest(path=path), self.assertRaises(ValueError):
                allowed_path(path, ["tests/**"])

    def test_role_limits(self):
        for steps in [
            [HUMAN],
            [CODE, CODE],
            [CODE, HUMAN | {"write": True}],
            [CODE, HUMAN | {"execute": False}],
            [CODE, HUMAN | {"name": "编码测试"}],
            [CODE | {"skill": "app"}],
            [CODE, {"id": "extra", "role": "custom"}],
            [CODE, {"id": "extra", "role": "real_test", "skill": "missing"}],
            [],
        ]:
            with self.assertRaises(ValueError):
                plan(steps, {})

    def test_untrusted_result(self):
        for output in [
            report("foreign"),
            report("id") | {"uncovered": []},
            report("id", "inconclusive") | {"uncertainty": None},
            report("id") | {"artifacts": ["bad"]},
            report("id") | {"evidence": []},
        ]:
            with self.assertRaises(ValueError):
                validate(output, {"AC-1", "AC-2"}, {"id": dict(tool="test_exec", success=True)}, "coding_test")
        for role, success in [("real_test", True), ("coding_test", False)]:
            with self.assertRaises(ValueError):
                validate(report("id"), {"AC-1", "AC-2"}, {"id": dict(tool="test_exec", success=success)}, role)


class RuleScopeTests(unittest.TestCase):
    def test_reject_model_permissions(self) -> None:
        """AI 只能指定控件与检查，不能决定应用、权限或结果。"""
        item = {**CHECK, "screen": "page", "targets": {"page": {"id": "home"}}}
        step = {"package": "com.example.reader"}
        for extra in (
            {"package": "com.other"},
            {"result": "pass"},
            {"actions": ["tap"]},
            {"targets": {"page": {"id": "com.other:id/home"}}},
            {"screen": "unknown"},
            {"targets": {"page": {"id": "home", "xpath": "*"}}},
        ):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                bind_rules({"checks": [item | extra]}, step, ["AC-2"])
        with self.assertRaisesRegex(ValueError, "不能改写"):
            bind_rules({"checks": [item]}, {**step, "skill": "old"}, ["AC-2"])


class VerificationTests(unittest.TestCase):
    def setUp(self):
        """模拟升级前已保存的独立任务计划，覆盖原有编辑和执行流程。"""
        VerificationTests.setup_task(self)
        legacy = plan([{"role": "coding_test", "id": "code-test"}, {"role": "real_test", "id": "real-test"}], {})
        with self.store.transaction() as db:
            records.save_plan(db, "task", legacy, 0)

    def setup_task(self):
        """创建已交接、未选择测试方案的任务。"""
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = Path(root.name).resolve()
        self.path = self.root / "workspaces" / "app"
        self.path.mkdir(parents=True)
        _git(self.path, "init", "-b", BRANCH)
        _git(self.path, "config", "user.name", "SA Tests")
        _git(self.path, "config", "user.email", "sa@example.invalid")
        _git(self.path, "config", "commit.gpgSign", "false")
        _git(self.path, "commit", "--allow-empty", "-m", "base")
        self.base = _git(self.path, "rev-parse", "HEAD")
        (self.path / "app.py").write_text("x=42\n")
        _git(self.path, "add", "app.py")
        _git(self.path, "commit", "-m", "candidate")
        self.head = _git(self.path, "rev-parse", "HEAD")
        self.repo = Repository(
            "app", "客户端", "app", self.root / "original", "remote", "main", True, test_paths=("tests/**",)
        )
        self.executor = Mock()
        self.executor.execute.return_value = dict(exitCode=0, status="completed", stdout="ok", truncated=False)
        self.inputs, self.responses = [], []
        self.open()
        with self.store.transaction() as db:
            db.execute("""INSERT INTO tasks(id,source,source_instance,issue,title,instruction,description,stage,status,
                          workspace_kind) VALUES('task','local','local:demo','1','任务','修复','需求','work','completed','clone')""")
            db.execute(
                """INSERT INTO repository_requests(task_id,repo_id,status,config,reason,branch,worktree_path,
                          granted_access,granted_decision,workspace_kind,base_sha)
                          VALUES('task','app','ready',?,'修改',?,?,'write','approve','clone',?)""",
                (_config_identity(self.repo), BRANCH, str(self.path), self.base),
            )
        self.engine.confirm_criteria("task", ITEMS)

    def open(self):
        self.store = Store(self.root / "db")
        self.addCleanup(self.store.close)
        catalog = RepositoryCatalog({"demo": {"app": self.repo}})
        self.service = TaskService(self.store, Mock(), Workers(self.factory), catalog)
        self.service.workspaces.source_projects["local:demo"] = "demo"
        self.service.workspaces.clone_root = self.path.parent
        self.tools = WorkspaceTools(self.service.workspaces, self.executor)
        self.engine = self.service.verification = Verification(self.service, self.root / "skills", self.tools)
        self.addCleanup(self.engine.close)

    def factory(self, identity, tools):
        """为测试构造独立会话，VaC 测试通过正式工具接口交接。

        Args:
            identity: Worker 的任务与尝试身份。
            tools: 本次会话的工具集。

        Returns:
            使用可控回复的 Worker 运行时。
        """

        def turn(task, text, session, record):
            record(session or identity.worker_id, "turn")
            if task.get("vacRole") == "reviewer":
                context = json.loads(text)
                phase = context["phase"]
                if phase == "criteria":
                    self.assertIsNone(session)
                    self.reviewer_definitions = tools.definitions(task)
                    self.assertEqual(set(context), {"phase", "acceptance_criteria"})
                    return WorkerOutput(
                        "result",
                        encode(
                            {"points": {item["id"]: [item["description"]] for item in context["acceptance_criteria"]}}
                        ),
                    )
                self.assertEqual(session, identity.worker_id)
                if phase == "diagnosis":
                    self.assertEqual(tools.definitions(task), self.reviewer_definitions)
                    with self.assertRaisesRegex(ValueError, "诊断只能"):
                        tools.call(task, "device_screenshot", {}, "no-live-image")
                    with self.assertRaisesRegex(ValueError, "诊断只能"):
                        tools.call(task, "artifact_read", {"id": "other", "offset": 0}, "other-check")
                    ref = context["reports"][0]["report_id"]
                    raw = tools.call(task, "artifact_read", {"id": ref, "offset": 0}, "report")
                    self.assertEqual(json.loads(raw["text"])["report_id"], ref)
                    self.diagnosed = [r["result"] for r in context["reports"]]
                    self.assertNotIn("pass", self.diagnosed)
                    if getattr(self, "diagnosis_error", None):
                        raise self.diagnosis_error
                decision = (
                    "inconclusive"
                    if phase == "diagnosis"
                    else ("execute" if context["program"]["checks"] else "inconclusive")
                )
                if getattr(self, "decisions", None):
                    decision = self.decisions.pop(0)
                return WorkerOutput(
                    "result",
                    encode(
                        {
                            "decision": decision,
                            "reason": "核对验收点",
                            "digest": getattr(self, "digest", context["digest"]),
                        }
                    ),
                )
            if not tools:
                return WorkerOutput("result", "保留末尾失败信息" if "END-OF-REPORT" in text else "")
            if session and task.get("vacRole") != "writer":
                return WorkerOutput("result", "bad")
            if "prepare_criteria" in task["verificationPrompt"]:
                self.assertEqual([t["name"] for t in tools.definitions(task)], ["prepare_criteria"])
                self.assertNotIn("vac_index", json.loads(text))
                rows = ["所有页面分割线与 Figma 等粗", "点击空白处关闭弹层"]
                reply = tools.call(task, "prepare_criteria", {"criteria": rows}, "prepare")
                self.assertIn("position_unchanged", reply["vac_index"])
                self.assertIn("线宽", reply["vac_index"])
                return WorkerOutput(
                    "result",
                    encode(
                        [
                            {"index": 2, "methods": ["vac"], "gap": ""},
                            {"index": 1, "methods": ["human"], "gap": "无法测量线宽或比对设计稿"},
                        ]
                    ),
                )
            context = json.loads(text)
            self.inputs.append(context)
            if self.responses:
                value = self.responses.pop(0)
                if value == "invalid":
                    return WorkerOutput("result", "bad")
            else:
                value = "pass"
            if context["role"] == "custom" and any(t["name"] == "device_screenshot" for t in tools.definitions(task)):
                return WorkerOutput("result", encode(self.compare(task, tools)))
            if context["role"] == "real_test":
                expected = {
                    "test_read",
                    "artifact_read",
                    "vac_capability_read",
                    "source_search",
                    "source_lines",
                    "source_files",
                }
                expected.update(
                    set(tools.host.config.get("tools", ["device_screenshot", "device_ui_tree"]))
                    & {"device_screenshot", "device_ui_tree"}
                )
                self.assertEqual({d["name"] for d in tools.definitions(task)}, expected)
                with self.assertRaisesRegex(ValueError, "未授权"):
                    tools.call(task, "device_action", {}, "denied")
                catalog = tools.call(task, "vac_capability_read", {"id": "index"}, "index")["content"]
                self.assertIn("`visible`", catalog)
                detail = tools.call(task, "vac_capability_read", {"id": "visible"}, "visible")["content"]
                self.assertIn("能力边界", detail)
                self.assertFalse(context["repositories"][0]["permissions"]["execute"])
                self.assertEqual(context["package"], "com.example.reader")
                return WorkerOutput("result", encode(getattr(self, "rules", {"checks": [CHECK]})))
            paths = {r["id"]: r["permissions"]["write_paths"] for r in context["repositories"]}
            if paths["app"]:
                with self.assertRaisesRegex(ValueError, "超出 test_paths"):
                    tools.call(
                        task, "test_write_tool", dict(repository_id="app", path="app.py", content="x=0"), "business"
                    )
                tools.call(
                    task,
                    "test_write_tool",
                    dict(repository_id="app", path="tests/test.py", content="assert 42 == 42\n"),
                    "write",
                )
                if "__tests__/**" in paths["app"]:
                    tools.call(
                        task,
                        "test_write_tool",
                        dict(repository_id="app", path="__tests__/ui/test.py", content="assert True\n"),
                        "write-ui",
                    )
            else:
                self.assertNotIn("test_write_tool", [tool["name"] for tool in tools.definitions(task)])
            script = (
                "import os, pathlib; assert not os.path.exists('.git'); "
                "assert pathlib.Path('app.py').read_text().strip()=='x=42'; "
                "assert not os.access('app.py', os.W_OK); print('ok')"
            )
            if len(context["repositories"]) == 2:
                with self.assertRaisesRegex(ValueError, "没有测试文件写入权限"):
                    tools.call(
                        task,
                        "test_write_tool",
                        dict(repository_id="api", path="tests/test.py", content="assert False"),
                        "other",
                    )
                script += (
                    "; assert pathlib.Path('/workspace/api/version').read_text()=='api'; "
                    "assert not os.access('/workspace/api/version', os.W_OK); "
                    "assert not os.access('tests/test.py', os.W_OK); "
                    "exec(pathlib.Path('tests/test.py').read_text())"
                )
            result = tools.call(task, "test_exec", dict(repository_id="app", argv=["python", "-c", script]), "exec")
            return WorkerOutput("result", encode(report(result["id"], value)))

        return Mock(run_turn=turn)

    def run_step(self):
        job = self.engine.claim()
        self.assertIsNotNone(job)
        self.assertIsNone(self.engine.claim())
        self.engine.execute(job)
        return self.engine.view("task")["run"]

    def test_draft_guidance(self) -> None:
        """标注只供用户查看，确认后保留在历史中，执行器仍只收到验收原文。"""
        before = self.engine.view("task")
        draft = self.engine.draft("task")
        self.assertEqual(draft[0]["description"], "所有页面分割线与 Figma 等粗")
        self.assertEqual(draft[0]["guidance"]["methods"], ["human"])
        self.assertEqual(draft[1]["guidance"], {"methods": ["vac"], "gap": ""})
        self.assertEqual(before["criteria"], self.engine.view("task")["criteria"])
        self.engine.save_criteria_draft("task", draft, revision=before["revision"])
        saved = self.engine.view("task")
        self.engine.confirm_criteria("task", saved["criteria"], revision=saved["revision"])
        self.engine.save_plan("task", [CODE, HUMAN])
        self.engine.start("task")
        run = self.engine.view("task")["run"]
        self.assertEqual(run["criteria"][0]["guidance"], draft[0]["guidance"])
        self.assertEqual(
            run["attempts"][0]["input"]["acceptance_criteria"][0],
            {"id": saved["criteria"][0]["id"], "description": draft[0]["description"]},
        )

    def test_commit_error_ends_run(self):
        """测试文件提交失败时，撤销本次写入并停止验证。"""
        self.engine.save_plan("task", [CODE | {"write": True}, HUMAN])
        self.engine.start("task")

        def reject_commit(directory, *args, **kwargs):
            if "commit" in args:
                raise ValueError("Git 提交失败")
            return _git(directory, *args, **kwargs)

        with patch("sa.verification.workspace._git", side_effect=reject_commit):
            run = self.run_step()
        self.assertEqual(run["status"], "failed")
        self.assertIn("Git 提交失败", run["error"])
        self.assertFalse((self.path / "tests/test.py").exists())
        self.executor.execute.assert_not_called()
        self.assertIsNone(self.engine.claim())

    def test_command_timeout_ends_run(self):
        """首个节点超时，不能交给模型重试或转入人工验收。"""
        self.engine.save_plan("task", [CODE, HUMAN])
        self.executor.execute.return_value["status"] = "timed_out"
        self.engine.start("task")
        run = self.run_step()
        self.assertEqual(run["status"], "failed")
        self.assertIn("超时", run["error"])
        self.assertEqual(len(run["attempts"]), 1)
        self.assertIsNone(self.engine.claim())

    def test_cleanup_error_prevents_advance(self):
        """即使模型已报告通过，容器回收失败时也不能推进。"""
        self.engine.save_plan("task", [CODE, HUMAN])
        self.engine.start("task")
        self.executor.stop_task.side_effect = BackendError("容器回收失败")
        run = self.run_step()
        self.executor.stop_task.side_effect = None
        self.assertEqual(run["status"], "failed")
        self.assertIn("容器回收失败", run["error"])
        self.assertEqual(len(run["attempts"]), 1)
        self.assertIsNone(self.engine.claim())

    def test_disabled_commands_in_legacy_plan(self):
        """旧计划明确关闭命令时，读取保留原值，保存和启动均需本人先启用。"""
        with self.store.transaction() as db:
            steps, revision = records.get_plan(db, "task")
            steps[0]["execute"] = False
            records.save_plan(db, "task", steps[:1], revision)
        saved = self.engine.view("task")["steps"]
        self.assertFalse(saved[0]["execute"])
        with self.assertRaisesRegex(ValueError, "编码测试必须开启"):
            self.engine.save_plan("task", saved)
        with self.assertRaisesRegex(ValueError, "编码测试必须开启"):
            self.engine.start("task")
        self.assertIsNone(self.engine.view("task")["run"])
        saved[0]["execute"] = True
        self.engine.save_plan("task", saved)
        self.assertTrue(self.engine.view("task")["steps"][0]["execute"])

    def test_saved_legacy_plan(self):
        """旧计划可以查看和编辑，只有移除VaC 测试或改选仓库方案后才能启动。"""
        draft = self.engine.view("task")
        steps = draft["steps"]
        self.assertEqual([s["role"] for s in steps], ["coding_test", "real_test"])
        self.assertEqual(steps[1]["skill"], "")
        self.assertIn("test_write_tool", draft["prompts"]["code-test"])
        self.assertIn("VaC Writer", draft["prompts"]["real-test"])
        self.assertNotIn("instructions", steps[0])
        steps[0]["prompt"] = "执行回归"
        self.assertEqual(self.engine.view("task")["steps"][0]["prompt"], "")
        self.engine.save_plan("task", steps)
        with self.assertRaisesRegex(ValueError, "VaC 测试.*仓库方案"):
            self.engine.start("task")
        self.assertIsNone(self.engine.view("task")["run"])
        self.engine.device = Mock(serial="test-device")
        skill = self.root / "skills" / "android-dialog"
        skill.mkdir(parents=True)
        source = Path(__file__).resolve().parents[1] / "examples/verification-skills/android-dialog/SKILL.md"
        (skill / "SKILL.md").write_bytes(source.read_bytes())
        steps[1]["skill"] = "android-dialog"
        self.engine.save_plan("task", steps)
        with self.assertRaisesRegex(ValueError, "VaC 测试.*仓库方案"):
            self.engine.start("task")
        self.engine.device.call.assert_not_called()
        self.assertIsNone(self.engine.claim())
        self.engine.save_plan("task", steps[:1])
        self.store.close()
        self.open()
        self.assertEqual(self.engine.view("task")["steps"], steps[:1])
        self.engine.start("task")
        self.assertEqual(self.run_step()["status"], "blocked_uncovered")

    def test_pending_legacy_device_after_restart(self):
        """升级前排队的旧节点不能直连设备，失败后只能从头验证。"""
        self._start_device()
        with self.store.transaction() as db:
            run = records.get_latest_run(db, "task")
            frozen = json.loads(run["plan_snapshot_json"])
            frozen[1].pop("runtime")
            for node in frozen:
                node.pop("repository_id")
            db.execute("UPDATE verification_runs SET plan_snapshot_json=? WHERE id=?", (encode(frozen), run["id"]))
        self.store.close()
        self.open()
        self.engine.device = Mock(serial="test-device")
        result = self.run_step()
        self.assertEqual(result["status"], "failed")
        self.assertIn("仓库方案", result["error"])
        attempt = result["attempts"][-1]
        with self.assertRaisesRegex(ValueError, "不支持节点重试"):
            self.engine.step_action("task", attempt["step_id"], "retry", {"attemptId": attempt["id"]})
        self.assertIsNone(self.engine.claim())
        self.engine.device.call.assert_not_called()
        self.assertFalse(self.engine.view("task")["locked"])
        history = self.engine.view("task", result["id"])["run"]
        self.assertEqual(history["attempts"][0]["result"], "pass")

    def test_prompt_and_test_paths(self):
        """预览区分已有目录与写入规则，历史详情不受后续计划和工作区变化影响。"""
        (self.path / "__tests__").mkdir()
        self.engine.save_plan("task", [CODE | {"prompt": "核对边界"}, HUMAN])
        draft = self.engine.view("task")
        self.assertEqual(
            draft["testPaths"],
            [dict(id="app", patterns=["tests/**"], directories=["__tests__/"], writeDenied=False, writable=False)],
        )
        self.assertIn("核对边界", draft["prompts"]["code"])
        self.assertNotIn("review", draft["prompts"])
        self.assertIsNone(self.engine.claim())
        self.engine.save_plan("task", [CODE | {"write": True, "prompt": "核对边界"}, HUMAN])
        preview = self.engine.view("task")
        self.assertTrue(preview["testPaths"][0]["writable"])
        key = self.engine.start("task")
        self.engine.cancel("task", key)
        (self.path / "tests").mkdir()
        self.engine.save_plan("task", [CODE])
        history = self.engine.view("task", key)["run"]
        self.assertEqual(history["prompts"], preview["prompts"])
        self.assertEqual(history["testPaths"], preview["testPaths"])
        self.assertNotIn("test_paths", history["attempts"][0]["input"])
        with self.store.transaction() as db:
            db.execute("UPDATE repository_requests SET granted_access='read' WHERE task_id='task'")
        self.engine.save_plan("task", [CODE | {"write": True}])
        current = self.engine.view("task")
        self.assertEqual(current["testPaths"][0]["directories"], ["__tests__/", "tests/"])
        self.assertTrue(current["testPaths"][0]["writable"])
        self.assertNotIn("核对边界", current["prompts"]["code"])

    def test_independent_test_writes(self):
        """开发只申请读取时，编码测试可单独提交指定目录内的测试，不升级开发授权。"""
        app = replace(self.repo, auto_repair=False, auto_read=True, test_paths=("__tests__/**", "tests/**"))
        self.service.workspaces.catalog = RepositoryCatalog({"demo": {"app": app}})
        with self.store.transaction() as db:
            db.execute("UPDATE repository_requests SET access='read', granted_access='read', granted_decision=NULL")
        self.engine.save_plan("task", [CODE | {"write": True}, HUMAN])
        self.assertTrue(self.engine.view("task")["testPaths"][0]["writable"])
        self.engine.start("task")
        run = self.run_step()
        self.assertEqual(run["attempts"][-1]["status"], "waiting_human", run["error"])
        self.assertEqual(self.inputs[0]["repositories"][0]["permissions"]["write_paths"], list(app.test_paths))
        self.assertEqual(
            _git(self.path, "diff", "--name-only", self.head, "HEAD").splitlines(),
            ["__tests__/ui/test.py", "tests/test.py"],
        )
        self.assertEqual(run["attempts"][-1]["input"]["repositories"][0]["permissions"]["write_paths"], [])
        with self.store.transaction() as db:
            task = records.get_task_row(db, "task")
            self.assertEqual(self.tools._mounts(db, task, "default")[0].access, "read")
            self.assertEqual(self.service.workspaces.permissions.effects(db, task, app)["write"], "ask")

    def test_write_denial(self):
        """用户禁写优先于节点开关，撤回读取授权后禁止再次启动。"""
        with self.store.transaction() as db:
            self.service.workspaces.permissions.decide(db, records.get_task_row(db, "task"), self.repo, "write", False)
        self.engine.save_plan("task", [CODE | {"write": True}])
        entry = self.engine.view("task")["testPaths"][0]
        self.assertTrue(entry["writeDenied"])
        self.assertFalse(entry["writable"])
        self.engine.start("task")
        run = self.run_step()
        self.assertEqual(run["status"], "blocked_uncovered", run["error"])
        self.assertEqual(self.inputs[0]["repositories"][0]["permissions"]["write_paths"], [])
        self.assertEqual(_git(self.path, "rev-parse", "HEAD"), self.head)
        with self.store.transaction() as db:
            self.service.workspaces.permissions.decide(db, records.get_task_row(db, "task"), self.repo, "read", False)
        with self.assertRaisesRegex(ValueError, "读取权限"):
            self.engine.start("task")

    def _start_device(self) -> Path:
        """启动真实节点并完成编码测试，返回本次安装的 Skill 文件。

        Returns:
            可用于模拟授权变化的配置路径。
        """
        skill = self.root / "skills" / "android-dialog"
        skill.mkdir(parents=True)
        source = Path(__file__).resolve().parents[1] / "examples/verification-skills/android-dialog/SKILL.md"
        (skill / "SKILL.md").write_bytes(source.read_bytes())
        select_device_plan(self, "android-dialog")
        simulate_session(self)
        preview = self.engine.view("task")["prompts"]["app:android"]
        self.assertIn("设备须已进入章节列表", preview)
        self.assertIn("核对界面", preview)
        self.engine.start("task", expected_commits={"app": self.head})
        self.assertEqual(self.run_step()["status"], "running")
        self.client.call.assert_not_called()
        self.assertEqual(self.engine.view("task")["run"]["prompts"]["app:android"], preview)
        return skill / "SKILL.md"

    def _start_builtin(self) -> None:
        """无 Skill 时沿用仓库环境，AI 根据业务控件编写检查。"""
        select_device_plan(self, "")
        simulate_session(self)
        targets = {
            name: {"id": f"com.example.reader:id/{name}"}
            for name in ("chapters", "chapter_entry", "chapter_dialog", "backdrop")
        }
        targets["chapter_dialog"]["outside"] = "backdrop"
        self.rules = {"checks": [{**CHECK, "screen": "chapters", "targets": targets}]}
        self.engine.start("task", expected_commits={"app": self.head})
        self.assertEqual(self.run_step()["status"], "running")

    def test_builtin_vac(self) -> None:
        """独立审查当前程序，只有审查通过才能执行手势。"""
        self._start_builtin()
        calls = iter(self.client.call.side_effect)

        def respond(*args, **kwargs):
            with self.store.transaction() as db:
                review = db.execute(
                    "SELECT content FROM verification_artifacts WHERE kind='review_decision'"
                ).fetchone()
                self.assertEqual(json.loads(review[0])["decision"], "execute")
            return next(calls)

        self.client.call.side_effect = respond
        run = self.run_step()
        self.assertEqual(run["status"], "verified", run["error"])
        self.assertEqual([s["role"] for s in self.inputs], ["coding_test", "real_test"])
        request = next(r["detail"]["data"] for r in run["artifacts"] if r["kind"] == "vac_request")
        self.assertEqual(request["bindings"]["package"], "com.example.reader")
        self.assertEqual(request["bindings"]["targets"], self.rules["checks"][0]["targets"])
        self.assertEqual(run["attempts"][-1]["output"]["uncovered"], ["AC-1"])
        phases = [r["detail"] for r in run["artifacts"] if r["kind"].startswith("review_")]
        self.assertEqual([r["phase"] for r in phases], ["criteria", "draft", "decision"])
        self.assertEqual(len({p["session"] for p in phases}), 2)
        self.assertEqual(phases[0]["session"], phases[-1]["session"])
        self.assertNotEqual(phases[0]["session"], phases[1]["session"])

    def test_review_inherits_worker_binding(self) -> None:
        """自定义 Worker 类型下，编写和审查继承同一配置与尝试，使用独立身份。"""
        with self.store.transaction() as db:
            db.execute(
                "UPDATE tasks SET worker_type_id=?,worker_config_id=? WHERE id=?", ("custom", "test-config", "task")
            )
        self._start_builtin()
        registry = self.engine.sessions.parent
        with patch.object(registry, "factory", wraps=registry.factory) as factory:
            run = self.run_step()
        self.assertEqual(run["status"], "verified", run["error"])
        identities = [call.args[0] for call in factory.call_args_list]
        self.assertEqual(len(identities), 2)
        self.assertEqual(len({item.worker_id for item in identities}), 2)
        self.assertEqual(len({item.assignment_id for item in identities}), 1)
        self.assertEqual({(item.worker_type_id, item.config_id) for item in identities}, {("custom", "test-config")})

    def test_revise_before_execution(self) -> None:
        """退回首稿后复审，只有最终程序可以执行一次。"""
        self._start_builtin()
        self.decisions = ["changes_requested", "execute"]
        run = self.run_step()
        self.assertEqual(run["status"], "verified", run["error"])
        self.assertEqual(self.inputs[-1]["feedback"], "核对验收点")
        self.assertEqual([f["kind"] for f in run["artifacts"]].count("vac_request"), 1)

    def test_review_binding(self) -> None:
        """审查摘要不匹配时不操作设备。"""
        self._start_builtin()
        self.digest = "other"
        run = self.run_step()
        self.assertIn("摘要不一致", run["error"])
        self.client.call.assert_not_called()

    def test_review_execution_match(self) -> None:
        """即使执行请求摘要完整，也不能借用其他控件的审查通过记录。"""
        self._start_builtin()
        run = self.run_step()
        self.assertEqual(run["status"], "verified", run["error"])
        with self.store.transaction() as db:
            completed = records.get_latest_run(db, "task")
            step = records.get_latest_attempt(db, completed["id"])
            output = json.loads(step["output_json"])
            row = db.execute("SELECT id,content FROM verification_artifacts WHERE kind='vac_request'").fetchone()
            other = json.loads(row["content"])
            other["data"]["bindings"]["targets"]["chapter_entry"]["id"] = "unreviewed"
            changed = encode(other).encode()
            db.execute(
                "UPDATE verification_artifacts SET content=?,digest=? WHERE id=?",
                (changed, hashlib.sha256(changed).hexdigest(), row["id"]),
            )
            with self.assertRaisesRegex(ValueError, "执行目标与已审程序不一致"):
                records.check_output(db, completed, step, output)

    def test_review_limit(self) -> None:
        """连续退回时有界结束，不能推断产品失败。"""
        self._start_builtin()
        self.decisions = ["changes_requested"] * 3
        run = self.run_step()
        self.assertEqual(run["status"], "inconclusive", run["error"])
        self.client.call.assert_not_called()

    def test_independent_replay(self) -> None:
        """同一份批准程序能在无 Worker 时重跑，观测改变必须改变结论。"""
        self._start_builtin()
        run = self.run_step()
        self.assertEqual(run["status"], "verified", run["error"])
        digest = next(r["detail"]["digest"] for r in run["artifacts"] if r["kind"] == "review_decision")
        source = vac_replay.ReplayRequest("task", run["attempts"][-1]["id"], digest)
        before = run["attempts"][-1]["output"]
        refs = set(before["artifacts"])
        with patch.object(Workers, "get", side_effect=AssertionError("禁止创建模型会话")):
            for index, (page, verdict) in enumerate(((CLOSED, "pass"), (CLOSED, "pass"), (OPENED, "fail"))):
                folder = self.root / f"replay-{index}"
                self.client.call.side_effect = [CLOSED, "", OPENED, OPENED, "", page, page, b"png"]
                result = vac_replay.replay_vac(self.tools, self.root, source, folder)
                self.assertEqual(result["result"], verdict)
                self.assertFalse(set(result["artifacts"]) & refs)
                refs.update(result["artifacts"])
                self.assertEqual(hashlib.sha256((folder / "program.json").read_bytes()).hexdigest(), digest)
                self.assertEqual(json.loads((folder / "result.json").read_text("utf8"))["output"], result)
        self.assertEqual(self.engine.view("task")["run"]["attempts"][-1]["output"], before)

    def test_replay_guards(self) -> None:
        """不信任外部摘要、过期验收项或丢失的审批。拒绝时设备不能被触碰。"""
        self._start_builtin()
        run = self.run_step()
        self.assertEqual(run["status"], "verified", run["error"])
        decision = next(r for r in run["artifacts"] if r["kind"] == "review_decision")
        digest = decision["detail"]["digest"]
        attempt = run["attempts"][-1]["id"]
        source = vac_replay.ReplayRequest("task", attempt, digest)
        folder = self.root / "forbidden"
        self.client.call.reset_mock()
        with patch.object(mumu, "session") as session:
            with self.assertRaisesRegex(ValueError, "摘要与已审程序不一致"):
                wrong = vac_replay.ReplayRequest("task", attempt, "0" * 64)
                vac_replay.replay_vac(self.tools, self.root, wrong, folder)
            with self.store.transaction() as db:
                db.execute("UPDATE task_acceptance_sets SET revision=revision+1")
            with self.assertRaisesRegex(ValueError, "清单"):
                vac_replay.replay_vac(self.tools, self.root, source, folder)
            with self.store.transaction() as db:
                db.execute("UPDATE task_acceptance_sets SET revision=revision-1")
                db.execute("DELETE FROM verification_artifacts WHERE id=?", (decision["id"],))
            with self.assertRaisesRegex(ValueError, "审查记录"):
                vac_replay.replay_vac(self.tools, self.root, source, folder)
            session.assert_not_called()
        self.client.call.assert_not_called()
        self.assertFalse(folder.exists())

    def test_pass_skips_diagnosis(self) -> None:
        """程序通过后不再调用模型，额外回复不会改变判定。"""
        self._start_builtin()
        self.diagnosis_error = BackendError("不允许调用模型")
        self.decisions = ["execute", "inconclusive"]
        run = self.run_step()
        self.assertEqual(run["status"], "verified", run["error"])
        self.assertEqual(self.decisions, ["inconclusive"])
        self.assertFalse(hasattr(self, "diagnosed"))
        self.assertEqual([f["kind"] for f in run["artifacts"]].count("vac_request"), 1)

    def test_defect_no_replay(self) -> None:
        """测试缺陷只记为诊断，不能改写失败、重写程序或重新发手势。"""
        self._start_builtin()
        self.decisions = ["execute", "test_defect"]
        self.client.call.side_effect = [CLOSED, "", OPENED, OPENED, "", OPENED, OPENED]
        run = self.run_step()
        self.assertEqual(run["status"], "failed", run["error"])
        self.assertEqual(self.diagnosed, ["fail"])
        self.assertEqual(run["attempts"][-1]["result"], "fail")
        self.assertNotIn("Reviewer", run["attempts"][-1]["output"]["summary"])
        kinds = [f["kind"] for f in run["artifacts"]]
        self.assertEqual(kinds.count("vac_request"), 1)
        self.assertEqual(kinds[-1], "review_diagnosis")
        self.assertEqual(run["artifacts"][-1]["detail"]["decision"], "test_defect")
        self.assertEqual(len([i for i in self.inputs if i["role"] == "real_test"]), 1)

    def test_diagnosis_offline(self) -> None:
        """诊断模型离线仍须保存原始设备失败。"""
        self._start_builtin()
        self.diagnosis_error = BackendError("模型不可用")
        self.client.call.side_effect = [CLOSED, "", OPENED, OPENED, "", OPENED, OPENED]
        run = self.run_step()
        self.assertEqual(run["attempts"][-1]["result"], "fail", run["error"])
        self.assertEqual(run["artifacts"][-1]["detail"]["decision"], "unavailable")

    def test_diagnosis_cannot_pass(self) -> None:
        """Reviewer 越权返回通过，无权将缺证提升为成功。"""
        self._start_builtin()
        self.rules["checks"][0]["request"] = {
            "steps": [{"action": "find_element", "target": "chapters"}],
            "expect": CHECK["request"]["expect"],
        }
        self.client.call.side_effect = [CLOSED] * 3
        self.decisions = ["execute", "pass"]
        run = self.run_step()
        self.assertEqual(run["status"], "inconclusive", run["error"])
        self.assertEqual(run["artifacts"][-1]["detail"]["decision"], "unavailable")
        self.assertEqual(self.diagnosed, ["inconclusive"])

    def test_vac_preflight(self) -> None:
        """后续规则越权或伪造判定时，第一条也不能执行。"""
        self._start_builtin()
        rule = self.rules["checks"][0]
        self.rules["checks"].append(
            {**rule, "request": {**CHECK["request"], "steps": [{"action": "tap", "coordinates": [2, 3]}]}}
        )
        run = self.run_step()
        self.assertEqual(run["status"], "failed")
        self.assertIn("行为未授权", run["error"])
        self.client.call.assert_not_called()

    def test_vac_gap(self) -> None:
        """不能从代码确定控件时保留缺口，不虚构测试报告。"""
        self._start_builtin()
        self.rules = {"checks": [], "reason": "缺少控件标识"}
        run = self.run_step()
        self.assertEqual(run["status"], "inconclusive", run["error"])
        self.assertEqual(run["attempts"][-1]["output"]["uncovered"], ["AC-1", "AC-2"])
        self.client.call.assert_not_called()

    def test_unseen_target_is_uncertain(self) -> None:
        """拼错的控件标识不能证明弹层已关闭。"""
        self._start_builtin()
        self.rules["checks"][0]["request"] = {
            "steps": [{"action": "find_element", "target": "chapters"}],
            "expect": CHECK["request"]["expect"],
        }
        self.client.call.side_effect = [CLOSED] * 3
        run = self.run_step()
        self.assertEqual(run["status"], "inconclusive", run["error"])
        self.assertEqual(self.diagnosed, ["inconclusive"])
        self.assertEqual(run["artifacts"][-1]["kind"], "review_diagnosis")

    def test_vac_mixed_reports(self) -> None:
        """同一批的失败项不能被后面的通过项覆盖。"""
        self._start_builtin()
        rule = self.rules["checks"][0]
        self.rules["checks"].append(
            {
                **rule,
                "criterion_id": "AC-1",
                "request": {
                    "steps": [{"action": "find_element", "target": "chapters"}],
                    "expect": [{"target": "chapters", "property": "visible", "expected": True}],
                },
            }
        )
        self.client.call.side_effect = [CLOSED, "", OPENED, OPENED, "", OPENED, OPENED, CLOSED, CLOSED, CLOSED]
        run = self.run_step()
        self.assertEqual(run["status"], "failed", run["error"])
        self.assertEqual(run["attempts"][-1]["result"], "fail")
        self.assertEqual(
            [f["detail"]["result"] for f in run["artifacts"] if f["kind"] == "vac_report"], ["fail", "pass"]
        )
        self.assertEqual(self.diagnosed, ["fail"])

    def test_real_test_handoff(self) -> None:
        """编码测试后由真实节点提交报告，平台复核原始证据再推进。"""
        self.service.trace = Mock()
        skill = self._start_device()
        skill.write_text(skill.read_text(encoding="utf8") + "\n正文更新\n", encoding="utf8")
        run = self.run_step()
        self.assertEqual(run["status"], "verified", run["error"])
        self.assertNotIn("正文更新", run["prompts"]["app:android"])
        self.assertEqual([s["role"] for s in self.inputs], ["coding_test", "real_test"])
        self.assertEqual(self.inputs[1]["repositories"][0]["permissions"]["write_paths"], [])
        self.assertEqual(
            [c.args[1] for c in self.client.call.call_args_list if c.args[0] == "device_action"],
            [dict(action="tap", coordinates=[60, 35]), dict(action="tap", coordinates=[240, 150])],
        )
        ref = run["attempts"][-1]["output"]["evidence"][0]["references"][0]
        data = json.loads(self.engine.read_artifact("task", ref)["content"])
        reports = [
            c.kwargs["data"] for c in self.service.trace.emit.call_args_list if c.args[0] == "verification.vac.report"
        ]
        self.assertEqual([(item["reportId"], item["status"]) for item in reports], [(ref, "pass")])
        self.assertEqual((data["result"], len(data["steps"])), ("pass", 3))
        self.assertFalse(data["assertions"][0]["observed"])
        self.assertTrue(all(self.engine.read_artifact("task", key) for key in data["references"]))

    def test_revoked_device(self) -> None:
        """即使已冻结节点，撤销设备授权后也不得发送命令。"""
        self._start_device().unlink()
        run = self.run_step()
        self.assertEqual(run["status"], "failed")
        self.assertIn("授权已变化", run["error"])
        self.client.call.assert_not_called()

    def test_device_disconnect(self) -> None:
        """设备失联时保留已经执行的动作，不重复点击。"""
        self._start_device()
        self.client.call.side_effect = [CLOSED, "", ValueError("设备断开")]
        run = self.run_step()
        self.assertEqual(run["status"], "failed")
        self.assertEqual(self.client.call.call_count, 3)
        self.assertEqual([a["kind"] for a in run["artifacts"]][-3:], ["vac_receipt", "vac_step", "vac_error"])

    def test_vac_timeout_ends_run(self):
        """VaC 超时后结束本轮，不再驱动设备。"""
        self._start_device()
        with patch("sa.verification.tools.REQUEST_TIMEOUT", 0):
            run = self.run_step()
        self.assertEqual(run["status"], "failed")
        self.assertIn("超时", run["error"])
        self.client.call.assert_not_called()
        self.assertIsNone(self.engine.claim())

    def test_device_evidence_scope(self) -> None:
        """拒绝跨尝试和版本借用报告，提交事务内不得挑选成功记录。"""
        self._start_device()
        job = self.engine.claim()
        config = json.loads(job["plan_snapshot_json"])[job["step_index"]]
        with self.store.transaction() as db:
            run, step = self.engine.bound(db, "task", job["id"], "running")
        repos = self.engine.verify_version("task", run)
        tools = TestTools(self.engine, job, repos, config, str(self.root), self.engine.sessions.guard, self.client)
        self.addCleanup(tools.close)
        with self.assertRaisesRegex(ValueError, "确认清单"):
            tools.run_rules({"checks": [dict(CHECK, criterion_id="AC-99")]})
        self.client.call.assert_not_called()
        passed = tools.run_rules({"checks": [CHECK]})
        output = report(passed["artifacts"][0])
        output["evidence"][0].update(criterion_id="AC-2", expected="界面正常", observed=passed["summary"])
        output["uncovered"] = ["AC-1"]
        with self.store.transaction() as db:
            other_version = dict(run, repo_commits_json=encode({"app": self.base}))
            for changed_run, changed_step in [(other_version, step), (run, dict(step, id="old"))]:
                with self.assertRaisesRegex(ValueError, "引用不存在"):
                    records.accept_step_result(db, changed_run, changed_step, output)
        self.client.call.side_effect = [CLOSED, "", OPENED, OPENED, "", OPENED, OPENED]
        failed = tools.run_rules({"checks": [CHECK]})
        self.assertEqual(failed["result"], "fail")
        with self.store.transaction() as db:
            with self.assertRaisesRegex(ValueError, "全部"):
                records.accept_step_result(db, run, step, output)
            output["result"] = "fail"
            output["evidence"][0].update(observed=failed["summary"], references=[failed["artifacts"][0]])
            records.accept_step_result(db, run, step, output)
            self.assertEqual(records.get_latest_run(db, "task")["status"], "failed")

    def test_human_and_restart(self):
        trace = self.service.trace = Mock()
        self.engine.save_plan("task", [CODE | {"write": True}, HUMAN])
        self.engine.start("task")
        with self.assertRaises(ValueError):
            self.engine.save_plan("task", [CODE])
        with self.assertRaises(ValueError):
            self.engine.save_criteria_draft("task", ITEMS)
        with self.assertRaises(ValueError):
            self.engine.confirm_criteria("task", ITEMS)
        run = self.run_step()
        self.assertEqual(run["attempts"][-1]["status"], "waiting_human", run["error"])
        self.assertNotEqual(run["commits"]["app"], self.head)
        self.assertEqual(_git(self.path, "rev-parse", "HEAD"), run["commits"]["app"])
        self.assertEqual(run["attempts"][-1]["input"]["repositories"][0]["permissions"]["write_paths"], [])
        self.assertEqual(run["attempts"][-1]["input"]["prior_steps"][0]["covered_criteria"], ["AC-1"])
        self.store.close()
        self.open()
        self.service.trace = trace
        self.assertIsNone(self.engine.claim())
        data = dict(attemptId=run["attempts"][-1]["id"], result="pass", evidence="已实测界面", covered=["AC-2"])
        with self.store.transaction() as db:
            self.assertIs(records.is_human_step_submitted(db, "task", data["attemptId"], "review"), False)
        for _ in range(2):
            self.engine.step_action("task", "review", "human-submit", data)
        with self.store.transaction() as db:
            self.assertIs(records.is_human_step_submitted(db, "task", data["attemptId"], "review"), True)
        events = [c for c in trace.emit.call_args_list if c.kwargs["data"].get("role") == "human"]
        self.assertEqual(
            [(c.args[0], c.kwargs["data"]["attemptId"]) for c in events],
            [
                ("verification.step.waiting", data["attemptId"]),
                ("verification.step.finished", data["attemptId"]),
            ],
        )
        self.assertEqual(self.engine.view("task")["run"]["status"], "verified")
        self.assertEqual(self.engine.verified_candidate("task")["repositories"], run["commits"])
        self.assertEqual(self.store.tasks()[0]["status"], "completed")
        self.engine.save_criteria_draft("task", ITEMS)
        new = self.engine.view("task")
        self.assertEqual(new["criteria"][0]["id"], "AC-3")
        self.assertTrue(new["run"]["stale"])
        with self.assertRaises(ValueError):
            self.engine.verified_candidate("task")

    def test_complete_report(self):
        self.executor.execute.return_value["stdout"] = "long" * 4000 + "END-OF-REPORT"
        self.engine.save_plan("task", [CODE])
        self.engine.start("task")
        run = self.run_step()
        report = run["artifacts"][-1]
        self.assertEqual(report["summary"], "保留末尾失败信息")
        self.assertIn(b"END-OF-REPORT", self.engine.read_artifact("task", report["id"])["content"])
        self.assertIsNone(self.engine.read_artifact("other", report["id"]))

    def test_reject_old_version(self):
        self.engine.confirm_criteria("task", [ITEMS[0]])
        self.engine.save_plan("task", [CODE, HUMAN])
        self.engine.start("task")
        job = self.engine.claim()
        with self.store.transaction() as db:
            run = records.get_latest_run(db, "task")
            step = records.get_latest_attempt(db, run["id"])
            ref = records.save_artifact(db, run, job["id"], "report", "ok", tool="test_exec")
            records.accept_step_result(
                db,
                run,
                step,
                report(ref)
                | {
                    "uncovered": [],
                    "evidence": [dict(criterion_id="AC-3", expected="ok", observed="ok", references=[ref])],
                },
            )
        attempt = self.engine.view("task")["run"]["attempts"][-1]["id"]
        _git(self.path, "commit", "--allow-empty", "-m", "new version")
        with self.assertRaisesRegex(ValueError, "commit"):
            self.engine.step_action(
                "task",
                "review",
                "human-submit",
                dict(attemptId=attempt, covered=["AC-3"], evidence="ok", result="pass"),
            )
        self.assertEqual(self.engine.view("task")["run"]["status"], "failed")
        self.assertFalse(self.engine.view("task")["locked"])

    def test_interrupted(self):
        self.engine.save_plan("task", [CODE])
        key = self.engine.start("task")
        job = self.engine.claim()
        self.store.close()
        self.open()
        view = self.engine.view("task")
        self.assertFalse(view["locked"])
        self.assertEqual(view["run"]["status"], "failed")
        self.assertEqual(view["run"]["attempts"][0]["status"], "failed_execution")
        self.assertTrue(view["history"][0]["finished_at"])
        self.assertIsNone(self.engine.claim())
        with self.assertRaisesRegex(ValueError, "不支持节点重试"):
            self.engine.step_action("task", "code", "retry", {"attemptId": job["id"]})
        self.assertNotEqual(self.engine.start("task"), key)
        self.assertEqual(self.run_step()["status"], "blocked_uncovered")
        self.assertEqual(self.engine.view("task")["history"][1]["id"], key)

    def test_legacy_error_releases_lock(self):
        """旧版等待重试的记录完成迁移，旧证据和错误仍可查。"""
        self.engine.save_plan("task", [CODE])
        key = self.engine.start("task")
        self.engine.claim()
        with self.store.transaction() as db:
            db.execute("UPDATE verification_steps SET status='failed_execution', error='旧错误' WHERE run_id=?", (key,))
            db.execute("UPDATE verification_runs SET status='failed_execution', error='旧错误' WHERE id=?", (key,))
        self.store.close()
        self.open()
        view = self.engine.view("task")
        self.assertFalse(view["locked"])
        self.assertEqual(view["run"]["error"], "旧错误")
        self.assertEqual(view["run"]["status"], "failed")
        self.assertTrue(view["history"][0]["finished_at"])
        self.assertNotEqual(self.engine.start("task"), key)

    def test_inconclusive_and_new_run(self):
        self.engine.save_plan("task", [CODE, HUMAN])
        self.responses.extend(["inconclusive", "invalid", "fail"])
        first = self.engine.start("task")
        run = self.run_step()
        self.assertEqual(run["status"], "inconclusive", run["error"])
        self.assertTrue(self.engine.view("task")["locked"])
        with self.assertRaisesRegex(ValueError, "补充说明"):
            self.engine.start("task", clarify_run_id=first)
        second = self.engine.start("task", clarify_run_id=first, clarification="按最新设计")
        run = self.run_step()
        self.assertNotEqual(first, second)
        self.assertEqual(self.inputs[1]["supplements"][-1]["text"], "按最新设计")
        self.assertFalse(run["stale"])
        self.assertEqual(run["status"], "failed")
        self.assertEqual(run["attempts"][0]["status"], "failed_execution")
        self.assertIsNone(run["attempts"][0]["result"])
        self.assertFalse(self.engine.view("task")["locked"])
        self.assertEqual(self.engine.view("task", first)["run"]["status"], "inconclusive")
        self.engine.start("task")
        run = self.run_step()
        self.assertEqual(run["status"], "failed")
        self.assertEqual(run["attempts"][0]["result"], "fail")
        self.assertEqual(len(run["attempts"]), 1)
        self.assertEqual(len(self.engine.view("task")["history"]), 3)
        self.assertIsNone(self.engine.claim())

    def test_cancel_and_changed_commit(self):
        self.engine.save_plan("task", [CODE])
        key = self.engine.start("task")
        job = self.engine.claim()
        self.engine.cancel("task", key)
        self.engine.execute(job)
        self.assertEqual(self.engine.view("task")["run"]["status"], "cancelled")
        self.assertFalse(self.inputs)
        self.engine.start("task")
        _git(self.path, "commit", "--allow-empty", "-m", "external")
        run = self.run_step()
        self.assertEqual(run["status"], "failed")
        self.assertIn("commit", run["error"])

    def test_scheduler_skill(self):
        skill = self.root / "skills" / "ui"
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text("---\nid: ui\nname: UI\nroles: [custom]\n---\nRun tests\n")
        self.engine.save_plan("task", [CODE, {"role": "custom", "skill": "ui", "id": "second"}])
        self.engine.start("task")
        scheduler = Scheduler(self.service)
        self.addCleanup(scheduler.close)
        scheduler.start()
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            run = self.engine.view("task")["run"]
            if run["status"] != "running":
                break
            time.sleep(0.05)
        self.assertEqual(run["status"], "blocked_uncovered", run["error"])
        self.assertIn("Run tests", run["prompts"]["second"])
        self.assertEqual(len(self.inputs), 2)
        self.assertEqual(len(self.inputs[1]["prior_steps"]), 1)
        self.assertEqual(self.inputs[1]["repositories"][0]["permissions"]["write_paths"], [])

    @unittest.skipUnless(os.environ.get("SA_VERIFY_TEST_IMAGE"), "显式指定本机离线测试镜像")
    def test_docker(self):
        api = Repository("api", "接口", "api", self.root / "seed", "remote-api", "main", False, auto_read=True)
        self.service.workspaces.catalog = RepositoryCatalog({"demo": {"app": self.repo, "api": api}})
        path = self.path.parent / "api"
        path.mkdir()
        _git(path, "init", "-b", BRANCH)
        _git(path, "config", "user.name", "SA Tests")
        _git(path, "config", "user.email", "sa@example.invalid")
        _git(path, "config", "commit.gpgSign", "false")
        (path / "version").write_text("api")
        _git(path, "add", "version")
        _git(path, "commit", "-m", "api version")
        with self.store.transaction() as db:
            db.execute(
                """INSERT INTO repository_requests(task_id,repo_id,status,config,reason,branch,worktree_path,
                          granted_access,workspace_kind,base_sha)
                          VALUES('task','api','ready',?,'读取',?,?,'read','clone',?)""",
                (_config_identity(api), BRANCH, str(path), _git(path, "rev-parse", "HEAD")),
            )
        catalog = EnvironmentCatalog({"default": Environment("default", os.environ["SA_VERIFY_TEST_IMAGE"])})
        self.tools.executor = DockerExecutor(self.root / "containers", catalog)
        self.addCleanup(self.tools.executor.close)
        with self.store.transaction() as db:
            db.execute("UPDATE repository_requests SET access='read', granted_access='read' WHERE repo_id='app'")
        self.engine.save_plan("task", [CODE | {"write": True}])
        self.engine.start("task")
        run = self.run_step()
        self.assertEqual(run["status"], "blocked_uncovered", run["error"])
        self.assertTrue(run["artifacts"][-1]["success"])
        self.assertEqual(set(run["commits"]), {"app", "api"})
        self.assertEqual({p["id"]: p["writable"] for p in run["testPaths"]}, {"app": True, "api": False})
        self.assertEqual({p["id"]: p["patterns"] for p in run["testPaths"]}, {"app": ["tests/**"], "api": []})

    def test_tree_paging(self) -> None:
        """动态页面翻页只采一帧，刷新、切换角色或审查阶段后各自重新取证。"""
        self._start_builtin()
        job = self.engine.claim()
        config = json.loads(job["plan_snapshot_json"])[job["step_index"]]
        with self.store.transaction() as db:
            run, _ = self.engine.bound(db, "task", job["id"], "running")
        repos = self.engine.verify_version("task", run)
        tools = TestTools(self.engine, job, repos, config, str(self.root), self.engine.sessions.guard, self.client)
        self.addCleanup(tools.close)
        xml = CHAPTERS.format("".join(f'<node package="com.example.reader" text="row{i}"/>' for i in range(80)))
        self.client.call.side_effect = [xml, CLOSED, xml, CLOSED]
        writer = {"assignmentId": job["id"], "workerId": "writer", "vacPhase": "write"}
        reviewer = {**writer, "workerId": "reviewer", "vacPhase": "review"}
        with self.assertRaisesRegex(ValueError, "独立检查点"):
            tools.call(reviewer | {"vacPhase": "criteria"}, "device_ui_tree", {"offset": 0}, "blind")
        first = tools.call(writer, "device_ui_tree", {"offset": 0}, "initial")
        next_page = tools.call(writer, "device_ui_tree", {"offset": 80}, "page")
        self.assertEqual(first["id"], next_page["id"])
        self.assertEqual([n["text"] for n in next_page["nodes"]], ["row78", "row79"])
        self.assertEqual(self.client.call.call_count, 1)
        refresh = tools.call(writer, "device_ui_tree", {"offset": 0}, "refresh")
        other = tools.call(reviewer, "device_ui_tree", {"offset": 80}, "independent")
        last = tools.call(reviewer | {"vacPhase": "evidence"}, "device_ui_tree", {"offset": 80}, "audit")
        self.assertEqual(len({f["id"] for f in (first, refresh, other, last)}), 4)
        self.assertEqual([f["total"] for f in (first, refresh, other, last)], [82, 2, 82, 2])

    def test_direct_device_actions(self) -> None:
        """两种角色均可按授权观察窗口，均不能提交直接手势。"""
        self._start_device()
        job = self.engine.claim()
        config = json.loads(job["plan_snapshot_json"])[job["step_index"]]
        self.assertIn("device_action", config["tools"])
        task = {"assignmentId": job["id"]}
        custom = dict(role="custom", execute=False, tools=config["tools"])
        self.engine.device = Mock(serial="legacy-device")
        with self.assertRaisesRegex(ValueError, "VaC 测试.*仓库方案"):
            TestTools(self.engine, job, {}, config, str(self.root), self.engine.sessions.guard)
        for node in (config, custom):
            with self.subTest(role=node["role"]):
                tools = TestTools(self.engine, job, {}, node, str(self.root), self.engine.sessions.guard, self.client)
                self.addCleanup(tools.close)
                names = {tool["name"] for tool in tools.definitions(task)}
                self.assertNotIn("device_action", names)
                self.assertIn("device_ui_tree", names)
                self.assertNotIn("vac_device", names)
                with self.assertRaisesRegex(ValueError, "未授权工具"):
                    tools.call(task, "vac_device", CHECK, "direct")
                for action, coords in (("tap", [20, 30]), ("swipe", [20, 30, 20, 80]), ("back", [])):
                    with self.assertRaisesRegex(ValueError, "未授权工具"):
                        tools.call(task, "device_action", dict(action=action, coordinates=coords), action)
        self.client.call.assert_not_called()
