"""仓库方案选择、并发保存与分组执行的集成测试。"""

import hashlib
import json
import shutil
import unittest
from dataclasses import replace
from unittest.mock import Mock

import test_verification as harness

from sa.repositories.catalog import RepositoryCatalog
from sa.tasks.workspaces import _config_identity
from sa.workers.runtime import WorkerOutput

EMPTY = hashlib.sha256(b"").hexdigest()


def document(repo):
    """生成两个仓库可共用节点 ID 的方案。"""
    return f'''project = "demo"
repository = "{repo}"
default_plan = "basic"
[plans.basic]
name = "快速验证"
steps = ["code"]
[steps.code]
role = "coding_test"
write = true
prompt = "回归"
'''


class RepositoryPlanTests(unittest.TestCase):
    """复用标准验证环境，模型、容器均使用测试替身。"""

    setUp = harness.VerificationTests.setup_task
    open = harness.VerificationTests.open
    run_step = harness.VerificationTests.run_step

    def factory(self, identity, tools):
        """每次只接收和修改本组仓库，尝试读取另一组时应被拒绝。"""

        def turn(task, text, session, record):
            record(identity.worker_id, "turn")
            context = json.loads(text)
            self.inputs.append(context)
            key = context["repository_id"]
            self.assertEqual([r["id"] for r in context["repositories"]], [key])
            self.assertEqual(context["prior_steps"], [])
            self.assertEqual(len(context["coding_handoff"]["artifacts"]), 1)
            other = "app" if key == "api" else "api"
            with self.assertRaisesRegex(ValueError, "仓库不可用"):
                tools.call(task, "test_exec", {"repository_id": other, "argv": ["pytest"]}, "exec")
            if len(self.inputs) > 1:
                ref = self.inputs[0]["coding_handoff"]["artifacts"][0]
                with self.assertRaisesRegex(ValueError, "未授权"):
                    tools.call(task, "artifact_read", {"id": ref, "offset": 0}, "read")
            tools.call(
                task,
                "test_write_tool",
                {"repository_id": key, "path": "tests/test.py", "content": "assert True\n"},
                "write",
            )
            result = tools.call(task, "test_exec", {"repository_id": key, "argv": ["pytest"]}, "exec")
            self.assertEqual([mount.repository_id for mount in self.executor.execute.call_args.args[2]], [key])
            output = harness.report(result["id"])
            if key == "app":
                output["evidence"][0]["criterion_id"] = "AC-2"
                output["uncovered"] = ["AC-1"]
            return WorkerOutput("result", json.dumps(output))

        return Mock(run_turn=turn)

    def _select_pair(self):
        """选择先验证 API、后验证 App 的两个仓库方案。"""
        repo = replace(self.repo, id="api", clone_path=self.root / "api", remote_url="remote-api")
        path = self.path.parent / "api"
        shutil.copytree(self.path, path)
        self.service.workspaces.catalog = RepositoryCatalog({"demo": {"app": self.repo, "api": repo}})
        with self.store.transaction() as db:
            db.execute(
                """INSERT INTO repository_requests(task_id,repo_id,status,config,reason,branch,worktree_path,
                          granted_access,granted_decision,workspace_kind,base_sha)
                          VALUES('task','api','ready',?,'修改',?,?,'write','approve','clone',?)""",
                (_config_identity(repo), harness.BRANCH, str(path), self.base),
            )
        groups = []
        for key in ("api", "app"):
            self.engine.plans.save("demo", key, document(key), EMPTY)
            groups.append({"repository_id": key, "plan_id": "basic", "supplement": f"只测 {key}"})
        self.engine.select_plans("task", groups, 0)
        return groups

    def test_human_review_requires_item_and_observation(self):
        """通过和未通过都必须有实测项与依据。无效提交不推进仓库方案或遗留记录。"""
        content = document("app").replace('steps = ["code"]', 'steps = ["code", "review"]')
        self.engine.plans.save("demo", "app", content + '[steps.review]\nrole = "human"\n', EMPTY)
        self.engine.select_plans("task", [{"repository_id": "app", "plan_id": "basic"}], 0)
        self.engine.start("task", expected_commits={"app": self.head})
        run = self.run_step()
        step = run["attempts"][-1]
        data = {"attemptId": step["id"], "evidence": "界面正常", "covered": ["AC-1"]}
        for result in ("pass", "fail"):
            for fields, message in (
                ({"covered": []}, "请选择实测项"),
                ({"evidence": " "}, "需要人工结论和实际验收依据"),
            ):
                with self.assertRaisesRegex(ValueError, message):
                    self.engine.step_action("task", step["step_id"], "human-submit", data | {"result": result} | fields)
        waiting = self.engine.view("task")["run"]
        self.assertEqual(waiting["attempts"][-1]["status"], "waiting_human")
        self.assertFalse(any(f["kind"] == "human_record" for f in waiting["artifacts"]))
        self.engine.step_action("task", step["step_id"], "human-submit", data | {"result": "pass"})
        final = self.engine.view("task")["run"]
        self.assertEqual(final["status"], "verified")
        self.assertEqual(final["attempts"][-1]["covered_ac"], ["AC-1"])

    def test_grouped_restart(self):
        """后一个仓库执行异常，重新验证仍从首个仓库的编码测试开始。"""
        self.service.trace = Mock()
        self._select_pair()
        self.engine.start("task", expected_commits=self.engine.preview_commits("task")["commits"])
        self.run_step()
        self.executor.execute.return_value["status"] = "timed_out"
        failed = self.run_step()
        self.assertEqual(failed["status"], "failed")
        self.assertEqual(failed["attempts"][0]["result"], "pass")
        self.assertEqual(failed["attempts"][1]["status"], "failed_execution")
        progress = self.service.list_tasks()[0]["verification"]
        self.assertEqual(progress["status"], "failed")
        self.assertEqual(progress["commits"], failed["commits"])
        self.assertEqual([s["status"] for s in progress["steps"]], ["pass", "failed_execution"])
        self.assertIsNone(self.engine.claim())

        self.executor.execute.return_value["status"] = "completed"
        self.engine.start("task", expected_commits=failed["commits"])
        self.run_step()
        verified = self.run_step()
        self.assertEqual(verified["status"], "verified", verified["error"])
        self.assertNotEqual(verified["id"], failed["id"])
        self.assertEqual(self.service.list_tasks()[0]["verification"]["status"], "verified")
        self.assertEqual([i["repository_id"] for i in self.inputs], ["api", "app", "api", "app"])
        self.assertEqual(self.engine.view("task", failed["id"])["run"]["status"], "failed")
        events = self.service.trace.emit.call_args_list
        finished = [c.kwargs["data"] for c in events if c.args[0] == "verification.step.finished"]
        self.assertEqual(
            [(e["repositoryId"], e["status"]) for e in finished],
            [("api", "pass"), ("app", "failed_execution"), ("api", "pass"), ("app", "pass")],
        )
        self.assertEqual(
            [c.kwargs["data"]["status"] for c in events if c.args[0] == "verification.run.finished"],
            ["failed", "verified"],
        )

    def test_grouped_execution(self):
        """两次补测分别推进各自版本，最终合并固定验收项覆盖。"""
        groups = self._select_pair()
        with self.store.transaction() as db:
            self.store.add_message(db, "task", "assistant", "已提交修改")
            reply = self.store.add_message(db, "task", "assistant", "已提交修改")
        view = self.engine.view("task")
        self.assertEqual(view["selections"], groups)
        self.assertNotIn("只测 app", view["prompts"]["api:code"])
        commits = self.engine.preview_commits("task")["commits"]
        with self.assertRaisesRegex(ValueError, "请先核对"):
            self.engine.start("task")
        with self.assertRaisesRegex(ValueError, "受测版本已变化"):
            self.engine.start("task", expected_commits={"api": self.head})
        self.engine.start("task", expected_commits=commits)
        (task,) = self.service.list_tasks()
        self.assertEqual(task["projectId"], "demo")
        self.assertTrue(task["verificationActive"])
        self.assertEqual(
            self.engine.plans.inventory()["lockedResources"]["environments"], {self.repo.environment: ["task"]}
        )
        with self.assertRaisesRegex(ValueError, "锁定"):
            self.engine.select_plans("task", [], 1)
        first = self.run_step()
        self.assertEqual(first["status"], "running", first["error"])
        self.assertNotEqual(first["commits"]["api"], self.head)
        self.assertEqual(first["commits"]["app"], self.head)
        final = self.run_step()
        self.assertEqual(final["status"], "verified", final["error"])
        self.assertEqual(self.engine.plans.inventory()["lockedResources"]["environments"], {})
        self.assertEqual(first["commits"]["api"], final["commits"]["api"])
        self.assertNotEqual(final["commits"]["app"], self.head)
        messages = self.service.list_tasks()[0]["messages"]
        self.assertNotIn("handoff", messages[-2])
        self.assertEqual(messages[-1]["id"], reply)
        self.assertEqual(messages[-1]["handoff"], {"runId": final["id"], "commits": commits})
        for data in self.inputs:
            self.assertEqual(data["acceptance_criteria"], view["criteria"])
            self.assertNotIn("chat_handoff", data)
            self.assertEqual(data["coding_handoff"]["summary"], "已提交修改")
        self.assertEqual([a["step_id"] for a in final["attempts"]], ["api:code", "app:code"])
        for item in final["artifacts"]:
            self.assertEqual(len(json.loads(item["commit_id"])), 1)
        self.assertEqual(self.engine.verified_candidate("task")["repositories"], final["commits"])
        self.engine.select_plans("task", groups[1:], 1)
        self.assertEqual(self.service.list_tasks()[0]["verification"]["status"], "planned")
        with self.store.transaction() as db:
            db.execute("UPDATE repository_requests SET worktree_path='missing' WHERE repo_id='api'")
        preview = self.engine.preview_commits("task")
        self.assertEqual(preview["commits"], {"app": final["commits"]["app"]})
        self.assertEqual(preview["skipped"], ["api"])
        self.engine.start("task", expected_commits=preview["commits"])
        partial = self.engine.view("task")["run"]
        self.assertEqual(partial["skipped"], ["api"])
        self.assertEqual(list(partial["commits"]), ["app"])
        self.engine.cancel("task", partial["id"])
        self.assertEqual(self.engine.view("task", final["id"])["run"]["commits"], final["commits"])

    def test_shared_criteria_with_skipped_repository(self):
        """仅选择 App 也要核对任务的完整清单。描述中的仓库名不决定举证资格。"""
        _, app = self._select_pair()
        self.engine.select_plans("task", [app], 1)
        criteria = [
            {"id": "AC-1", "description": "API 返回最新字段"},
            {"id": "AC-2", "description": "API 更新后，App 能显示最新状态"},
        ]
        self.engine.confirm_criteria("task", criteria)
        self.engine.start("task", expected_commits={"app": self.head})
        run = self.run_step()
        self.assertEqual(self.inputs[0]["acceptance_criteria"], criteria)
        self.assertEqual(run["attempts"][0]["covered_ac"], ["AC-2"])
        self.assertEqual(run["skipped"], ["api"])
        self.assertEqual(run["status"], "blocked_uncovered")
        self.assertEqual(run["error"], "未覆盖 AC-1")

    def test_empty_plan(self):
        """新任务只从仓库选方案，不读取测试工作区或自动启动默认节点。"""
        group = {"repository_id": "app", "plan_id": "basic"}
        view = self.engine.view("task")
        self.assertEqual(view["choices"][0]["plans"], [])
        self.assertEqual((view["steps"], view["planRevision"], view["prompts"]), ([], 0, {}))
        with self.assertRaisesRegex(ValueError, "请通过仓库方案"):
            self.engine.save_plan("task", [harness.CODE], 0)
        with self.assertRaisesRegex(ValueError, "未选择测试方案"):
            self.engine.start("task")
        self.engine.plans.save("demo", "app", document("app"), EMPTY)
        view = self.engine.view("task")
        self.assertEqual(view["choices"][0]["default_plan"], "basic")
        self.assertEqual(view["steps"], [])
        self.engine.select_plans("task", [group], 0)
        self.assertEqual(self.engine.view("task")["steps"][0]["repository_id"], "app")
        self.engine.select_plans("task", [], 1)
        skipped = self.engine.view("task")
        self.assertEqual((skipped["steps"], skipped["planRevision"]), ([], 2))
        self.assertIsNone(skipped["run"])
        with self.assertRaisesRegex(ValueError, "请通过仓库方案"):
            self.engine.save_plan("task", [harness.CODE], 2)

    def test_coding_test_requires_commands(self):
        """编码测试必须能取到运行回执，禁用写入不影响执行已有测试。"""
        plans = self.engine.plans
        content = document("app").replace("write = true", "write = false")
        with self.assertRaisesRegex(ValueError, "编码测试必须开启"):
            plans.save("demo", "app", content + "execute = false\n", EMPTY)
        plans.save("demo", "app", content, EMPTY)
        self.engine.select_plans("task", [{"repository_id": "app", "plan_id": "basic"}], 0)
        step = self.engine.view("task")["steps"][0]
        self.assertTrue(step["execute"])
        self.assertFalse(step["write"])

    def test_readonly_repository_settings(self):
        """仓库设置只供查看，节点环境只影响测试，方案和任务不能改写权限。"""
        plans = self.engine.plans
        content = document("app") + 'environment = "testing"\n'
        saved = plans.save("demo", "app", content, EMPTY)
        for field in ('base_branch = "dev"', 'environment = "testing"', 'test_paths = ["src/**"]'):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "未知字段"):
                plans.save("demo", "app", field + "\n" + content, saved["revision"])
        with self.assertRaisesRegex(ValueError, "不允许的配置"):
            plans.save("demo", "app", content + 'test_paths = "src/**"', saved["revision"])
        group = {"repository_id": "app", "plan_id": "basic", "test_paths": ["src/**"]}
        with self.assertRaisesRegex(ValueError, "选择只接受"):
            self.engine.select_plans("task", [group], 0)
        inventory = plans.inventory()
        (repo,) = inventory["repositories"]
        self.assertEqual(set(inventory["rolePrompts"]), {"coding_test", "custom", "real_test"})
        self.assertIn("test_write_tool", inventory["rolePrompts"]["coding_test"])
        self.assertIn("编写 VaC 规则", inventory["rolePrompts"]["real_test"])
        self.assertIn("独立 VaC Reviewer", inventory["reviewPrompt"])
        self.assertEqual((repo["branch"], repo["environment"], repo["test_paths"]), ("main", "default", ("tests/**",)))
        self.assertEqual(repo["toml"], content)

    def test_real_test_can_save_without_skill(self):
        """未选或清空 Skill 时保留设备配置，启动前指出具体缺项。"""
        plans = self.engine.plans
        config = plans.save("demo", "app", document("app"), EMPTY)
        doc = config["config"]
        doc["plans"]["device"] = {"name": "设备验证", "steps": ["code", "android"]}
        node = {
            "name": "真机验证",
            "role": "real_test",
            "service": "metro",
            "device": "mumu",
            "scheme": "reader",
            "package": "com.example.reader",
            "prompt": "验证弹层",
        }
        doc["steps"]["android"] = node
        for skill in (None, "dialog", ""):
            if skill is not None:
                node["skill"] = skill
            config = plans.save_form(
                {"project": "demo", "repository": "app", "revision": config["revision"], "config": doc}
            )
            self.assertEqual(config["config"]["steps"]["android"], node)

        self.engine.select_plans("task", [{"repository_id": "app", "plan_id": "device"}], 0)
        view = self.engine.view("task")
        options = {p["id"]: p for p in view["choices"][0]["plans"]}
        self.assertEqual(options["basic"]["problem"], "")
        self.assertEqual(options["device"]["problemNode"], "android")
        self.assertNotIn("Skill", options["device"]["problem"])
        with self.assertRaisesRegex(ValueError, "Metro|MuMu|设备"):
            self.engine.preview_commits("task")
        self.assertFalse(self.engine.claim())

        doc["steps"]["android"] = {"role": "custom", "skill": ""}
        with self.assertRaisesRegex(ValueError, "Skill"):
            plans.save_form({"project": "demo", "repository": "app", "revision": config["revision"], "config": doc})

    def test_missing_skill_only_blocks_affected_plan_at_start(self):
        """缺少 Skill 时保留可修正的方案，禁止带着无效引用执行。"""
        plans = self.engine.plans
        saved = plans.save(
            "demo",
            "app",
            document("app")
            + """
[plans.visual]
name = "视觉验证"
steps = ["code", "compare"]
[steps.compare]
name = "截图对比"
role = "custom"
skill = "diff"
""",
            EMPTY,
        )
        self.assertEqual(saved["config"]["steps"]["compare"]["skill"], "diff")
        group = {"repository_id": "app", "plan_id": "visual"}
        self.engine.select_plans("task", [group], 0)
        view = self.engine.view("task")
        options = {p["id"]: p for p in view["choices"][0]["plans"]}
        self.assertEqual(options["basic"]["problem"], "")
        self.assertEqual(options["visual"]["steps"], ["编码测试", "截图对比"])
        self.assertRegex(options["visual"]["problem"], "截图对比.*diff")
        self.assertEqual(options["visual"]["problemNode"], "compare")
        self.assertEqual(view["selections"][0]["plan_id"], "visual")
        with self.assertRaisesRegex(ValueError, "截图对比.*diff"):
            self.engine.preview_commits("task")
        with self.assertRaisesRegex(ValueError, "截图对比.*diff"):
            self.engine.start("task", expected_commits={"app": self.head})
        self.assertIsNone(self.engine.view("task")["run"])
        self.engine.select_plans("task", [group | {"plan_id": "basic"}], 1)
        self.engine.start("task", expected_commits=self.engine.preview_commits("task")["commits"])
        self.assertIsNotNone(self.engine.view("task")["run"])

    def test_selection_rules(self):
        """空选择不运行，重复选择、未授权和并发覆盖均拒绝。"""
        plans = self.engine.plans
        saved = plans.save("demo", "app", document("app"), EMPTY)
        with self.assertRaisesRegex(ValueError, "已有更新"):
            plans.save("demo", "app", document("app"), EMPTY)
        group = {"repository_id": "app", "plan_id": "basic"}
        for bad in ([group, group], [group | {"repository_id": "api"}], [group | {"write": True}]):
            with self.assertRaises(ValueError):
                self.engine.select_plans("task", bad, 0)
        self.engine.select_plans("task", [], 0)
        with self.assertRaisesRegex(ValueError, "未选择"):
            self.engine.start("task")
        self.assertIsNone(self.engine.view("task")["run"])
        self.engine.select_plans("task", [group], 1)
        plans.save("demo", "app", document("app").replace("回归", "增加检查"), saved["revision"])
        with self.assertRaisesRegex(ValueError, "方案已变化"):
            self.engine.preview_commits("task")
        with self.assertRaisesRegex(ValueError, "方案已变化"):
            self.engine.start("task")
