"""用临时 Git 任务分支测试真实调度、协议和权限，模型使用可控回复。"""

import json
import os
import tempfile
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

from sa.db import verification_dao as records
from sa.db.store import Store
from sa.execution.docker import DockerExecutor
from sa.execution.environments import Environment, EnvironmentCatalog
from sa.repositories.catalog import Repository, RepositoryCatalog
from sa.repositories.git import _git
from sa.tasks.scheduler import Scheduler
from sa.tasks.service import TaskService
from sa.tasks.workspace_tools import WorkspaceTools
from sa.tasks.workspaces import _config_identity
from sa.verification.engine import Verification
from sa.verification.protocol import encode, plan, validate
from sa.verification.workspace import allowed_path
from sa.workers.runtime import WorkerOutput
from sa.workers.worker import Workers

CODE = {"id": "code", "role": "coding_test"}
HUMAN = {"id": "review", "role": "human"}
ITEMS = [{"description": "回归通过"}, {"description": "界面正常"}]
BRANCH = "sa/bug-1-123456789abc"


def report(ref, result="pass"):
    return dict(result=result, description="运行回归", summary="回归结果",
                evidence=[dict(criterion_id="AC-1", expected="通过", observed="已执行", references=[ref])],
                artifacts=[ref], uncovered=["AC-2"],
                uncertainty=dict(reason="设计有冲突", references=[ref], resume_condition="补充说明")
                if result == "inconclusive" else None)


class ProtocolTests(unittest.TestCase):
    def test_white_list(self):
        for path in ["src/a.test.ts", "src/ui/a.test.ts", "tests/test.py"]:
            allowed_path(path, ["src/**/*.test.ts", "tests/**"])
        for path in ["tests/../src/app.py", "src/a.py", "tests//one", "tests/.gIt/HEAD",
                     "tests\\a", "tests/foo:bar", "/tests/x", "tests/CON", "tests/.. /x"]:
            with self.subTest(path=path), self.assertRaises(ValueError):
                allowed_path(path, ["tests/**"])

    def test_role_limits(self):
        for steps in [[HUMAN], [CODE, CODE], [CODE, HUMAN | {"write": True}], [CODE, HUMAN | {"execute": False}],
                      [CODE, HUMAN | {"name": "编码测试"}], [CODE | {"skill": "app"}],
                      [CODE, {"id": "extra", "role": "custom"}],
                      [CODE, {"id": "extra", "role": "real_test", "skill": "missing"}], []]:
            with self.assertRaises(ValueError):
                plan(steps, {})

    def test_untrusted_result(self):
        for output in [report("foreign"), report("id") | {"uncovered": []}, report("id", "inconclusive") | {
                "uncertainty": None}, report("id") | {"artifacts": ["bad"]}, report("id") | {"evidence": []}]:
            with self.assertRaises(ValueError):
                validate(output, {"AC-1", "AC-2"}, {"id": dict(tool="test_exec", success=True)}, "coding_test")
        for role, success in [("real_test", True), ("coding_test", False)]:
            with self.assertRaises(ValueError):
                validate(report("id"), {"AC-1", "AC-2"}, {"id": dict(tool="test_exec", success=success)}, role)


class VerificationTests(unittest.TestCase):
    def setUp(self):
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
        self.repo = Repository("app", "客户端", "app", self.root / "original", "remote", "main", True,
                               test_paths=("tests/**",))
        self.executor = Mock()
        self.executor.execute.return_value = dict(exitCode=0, status="completed", stdout="ok", truncated=False)
        self.inputs, self.responses = [], []
        self.open()
        with self.store.transaction() as db:
            db.execute("""INSERT INTO tasks(id,source,source_instance,issue,title,instruction,description,stage,status,
                          workspace_kind) VALUES('task','local','local:demo','1','任务','修复','需求','work','completed','clone')""")
            db.execute("""INSERT INTO repository_requests(task_id,repo_id,status,config,reason,branch,worktree_path,
                          granted_access,granted_decision,workspace_kind,base_sha)
                          VALUES('task','app','ready',?,'修改',?,?,'write','approve','clone',?)""",
                       (_config_identity(self.repo), BRANCH, str(self.path), self.base))
        self.engine.save_criteria("task", ITEMS, True)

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
        def turn(task, text, session, record):
            record(session or identity.worker_id, "turn")
            if not tools:
                return WorkerOutput("result", "保留末尾失败信息" if "END-OF-REPORT" in text else "")
            if session:
                return WorkerOutput("result", "bad")
            context = json.loads(text)
            self.inputs.append(context)
            if self.responses:
                value = self.responses.pop(0)
                if value == "invalid":
                    return WorkerOutput("result", "bad")
            else:
                value = "pass"
            if context["role"] == "real_test":
                result = tools.call(task, "device_ui_tree", {}, "ui")
                output = report(result["id"], value)
                output["evidence"][0].update(criterion_id="AC-2", expected="界面正常", observed=result["output"])
                output["uncovered"] = ["AC-1"]
                return WorkerOutput("result", encode(output))
            paths = {r["id"]: r["permissions"]["write_paths"] for r in context["repositories"]}
            if paths["app"]:
                with self.assertRaisesRegex(ValueError, "超出 test_paths"):
                    tools.call(task, "test_write_tool", dict(repository_id="app", path="app.py",
                                                             content="x=0"), "business")
                tools.call(task, "test_write_tool", dict(repository_id="app", path="tests/test.py",
                                                         content="assert 42 == 42\n"), "write")
                if "__tests__/**" in paths["app"]:
                    tools.call(task, "test_write_tool", dict(repository_id="app", path="__tests__/ui/test.py",
                                                             content="assert True\n"), "write-ui")
            else:
                self.assertNotIn("test_write_tool", [tool["name"] for tool in tools.definitions(task)])
            script = ("import os, pathlib; assert not os.path.exists('.git'); "
                      "assert pathlib.Path('app.py').read_text().strip()=='x=42'; "
                      "assert not os.access('app.py', os.W_OK); print('ok')")
            if len(context["repositories"]) == 2:
                with self.assertRaisesRegex(ValueError, "没有测试文件写入权限"):
                    tools.call(task, "test_write_tool", dict(repository_id="api", path="tests/test.py",
                                                             content="assert False"), "other")
                script += ("; assert pathlib.Path('/workspace/api/version').read_text()=='api'; "
                           "assert not os.access('/workspace/api/version', os.W_OK); "
                           "assert not os.access('tests/test.py', os.W_OK); "
                           "exec(pathlib.Path('tests/test.py').read_text())")
            result = tools.call(task, "test_exec", dict(repository_id="app", argv=["python", "-c", script]), "exec")
            return WorkerOutput("result", encode(report(result["id"], value)))
        return Mock(run_turn=turn)

    def run_step(self):
        job = self.engine.claim()
        self.assertIsNotNone(job)
        self.assertIsNone(self.engine.claim())
        self.engine.execute(job)
        return self.engine.view("task")["run"]

    def test_default_plan_requires_skill_and_respects_removal(self):
        draft = self.engine.view("task")
        steps = draft["steps"]
        self.assertEqual([s["role"] for s in steps], ["coding_test", "real_test"])
        self.assertEqual(steps[1]["skill"], "")
        self.assertIn("test_write_tool", draft["prompts"]["code-test"])
        self.assertIn("独立场景测试", draft["prompts"]["real-test"])
        self.assertNotIn("instructions", steps[0])
        steps[0]["prompt"] = "执行回归"
        self.assertEqual(self.engine.view("task")["steps"][0]["prompt"], "")
        self.engine.save_plan("task", steps)
        with self.assertRaisesRegex(ValueError, "真实测试.*Skill"):
            self.engine.start("task")
        self.assertIsNone(self.engine.view("task")["run"])
        self.engine.save_plan("task", steps[:1])
        self.store.close()
        self.open()
        self.assertEqual(self.engine.view("task")["steps"], steps[:1])

    def test_prompt_and_test_paths(self):
        """预览区分已有目录与写入规则，历史详情不受后续计划和工作区变化影响。"""
        (self.path / "__tests__").mkdir()
        self.engine.save_plan("task", [CODE | {"prompt": "核对边界"}, HUMAN])
        draft = self.engine.view("task")
        self.assertEqual(draft["testPaths"], [
            dict(id="app", patterns=["tests/**"], directories=["__tests__/"], writeDenied=False, writable=False)])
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
        self.assertEqual(_git(self.path, "diff", "--name-only", self.head, "HEAD").splitlines(),
                         ["__tests__/ui/test.py", "tests/test.py"])
        self.assertEqual(run["attempts"][-1]["input"]["repositories"][0]["permissions"]["write_paths"], [])
        with self.store.transaction() as db:
            task = records.task_row(db, "task")
            self.assertEqual(self.tools._mounts(db, task, "default")[0].access, "read")
            self.assertEqual(self.service.workspaces.permissions.effects(db, task, app)["write"], "ask")

    def test_write_denial(self):
        """用户禁写优先于节点开关，撤回读取授权后禁止再次启动。"""
        with self.store.transaction() as db:
            self.service.workspaces.permissions.decide(db, records.task_row(db, "task"), self.repo, "write", False)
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
            self.service.workspaces.permissions.decide(db, records.task_row(db, "task"), self.repo, "read", False)
        with self.assertRaisesRegex(ValueError, "读取权限"):
            self.engine.start("task")

    def test_default_plan_runs_real_test_after_coding(self):
        skill = self.root / "skills" / "ui"
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text(
            "---\nid: ui\nname: UI\nroles: [real_test]\nrequires_device: true\ndevice_type: android_mumu\n"
            "tools: [device_ui_tree]\n---\nCheck UI\n", encoding="utf8")
        self.engine.device.serial = "test-device"
        self.engine.device.call = Mock(return_value="<hierarchy/>")
        steps = self.engine.view("task")["steps"]
        steps[1]["skill"] = "ui"
        steps[1]["prompt"] = "核对界面"
        self.engine.save_plan("task", steps)
        preview = self.engine.view("task")["prompts"]["real-test"]
        self.assertIn("Check UI", preview)
        self.assertIn("核对界面", preview)
        self.engine.start("task")
        (skill / "SKILL.md").unlink()
        self.assertEqual(self.run_step()["status"], "running")
        self.engine.device.call.assert_not_called()
        run = self.run_step()
        self.assertEqual(run["status"], "verified", run["error"])
        self.assertEqual(run["prompts"]["real-test"], preview)
        self.assertEqual([s["role"] for s in self.inputs], ["coding_test", "real_test"])
        self.assertEqual(self.inputs[1]["repositories"][0]["permissions"]["write_paths"], [])
        self.engine.device.call.assert_called_once_with("device_ui_tree", {})

    def test_human_and_restart(self):
        self.engine.save_plan("task", [CODE | {"write": True}, HUMAN])
        self.engine.start("task")
        with self.assertRaises(ValueError):
            self.engine.save_plan("task", [CODE])
        with self.assertRaises(ValueError):
            self.engine.save_criteria("task", ITEMS)
        run = self.run_step()
        self.assertEqual(run["attempts"][-1]["status"], "waiting_human", run["error"])
        self.assertNotEqual(run["commits"]["app"], self.head)
        self.assertEqual(_git(self.path, "rev-parse", "HEAD"), run["commits"]["app"])
        self.assertEqual(run["attempts"][-1]["input"]["repositories"][0]["permissions"]["write_paths"], [])
        self.assertEqual(run["attempts"][-1]["input"]["prior_steps"][0]["covered_criteria"], ["AC-1"])
        self.store.close()
        self.open()
        self.assertIsNone(self.engine.claim())
        data = dict(attemptId=run["attempts"][-1]["id"], result="pass", evidence="已实测界面", covered=["AC-2"])
        for _ in range(2):
            self.engine.step_action("task", "review", "human-submit", data)
        self.assertEqual(self.engine.view("task")["run"]["status"], "verified")
        self.assertEqual(self.engine.verified_candidate("task")["repositories"], run["commits"])
        self.assertEqual(self.store.tasks()[0]["status"], "completed")
        self.engine.save_criteria("task", ITEMS)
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
        self.engine.save_criteria("task", [ITEMS[0]], True)
        self.engine.save_plan("task", [CODE, HUMAN])
        self.engine.start("task")
        job = self.engine.claim()
        with self.store.transaction() as db:
            run = records.latest(db, "task")
            step = records.current(db, run["id"])
            ref = records.artifact(db, run, job["id"], "report", "ok", tool="test_exec")
            records.accept(db, run, step, report(ref) | {"uncovered": [], "evidence": [
                dict(criterion_id="AC-3", expected="ok", observed="ok", references=[ref])]})
        attempt = self.engine.view("task")["run"]["attempts"][-1]["id"]
        _git(self.path, "commit", "--allow-empty", "-m", "new version")
        with self.assertRaisesRegex(ValueError, "commit"):
            self.engine.step_action("task", "review", "human-submit",
                                    dict(attemptId=attempt, covered=["AC-3"], evidence="ok", result="pass"))

    def test_interrupted(self):
        self.engine.save_plan("task", [CODE])
        key = self.engine.start("task")
        job = self.engine.claim()
        self.store.close()
        self.open()
        self.assertEqual(self.engine.view("task")["run"]["status"], "failed_execution")
        self.engine.step_action("task", "code", "retry", {"attemptId": job["id"]})
        self.assertEqual(self.run_step()["status"], "blocked_uncovered")
        self.assertEqual(self.engine.view("task")["history"][0]["id"], key)

    def test_inconclusive_and_retry(self):
        self.engine.save_plan("task", [CODE, HUMAN])
        self.responses.extend(["inconclusive", "invalid", "fail"])
        self.engine.start("task")
        run = self.run_step()
        self.assertEqual(run["status"], "inconclusive", run["error"])
        data = {"attemptId": run["attempts"][-1]["id"]}
        with self.assertRaises(ValueError):
            self.engine.step_action("task", "code", "retry", data)
        self.engine.step_action("task", "code", "retry", data | {"clarification": "按最新设计"})
        run = self.run_step()
        self.assertEqual(run["status"], "failed_execution")
        self.assertEqual(self.inputs[1]["supplements"][-1]["text"], "按最新设计")
        self.engine.step_action("task", "code", "retry", {"attemptId": run["attempts"][-1]["id"]})
        run = self.run_step()
        self.assertEqual(run["status"], "failed")
        self.assertEqual(len({a["native_session"] for a in run["attempts"]}), 3)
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
        self.assertEqual(run["status"], "failed_execution")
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
        deadline = time.monotonic()+60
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
            db.execute("""INSERT INTO repository_requests(task_id,repo_id,status,config,reason,branch,worktree_path,
                          granted_access,workspace_kind,base_sha)
                          VALUES('task','api','ready',?,'读取',?,?,'read','clone',?)""",
                       (_config_identity(api), BRANCH, str(path), _git(path, "rev-parse", "HEAD")))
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
