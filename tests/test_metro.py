"""仓库方案、设备会话和 VaC 联合测试。使用临时 Git 与本机替身，不触碰真实模拟器。"""

import json
import socket
import tempfile
import threading
import unittest
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path
from unittest.mock import Mock, patch

import test_verification as harness
from test_repository_plans import document

from sa.execution.environments import Environment, EnvironmentCatalog
from sa.verification import metro, mumu
from sa.verification.execution import can_share_session
from sa.verification.tools import Device


class MetroTests(unittest.TestCase):
    """沿用验证测试的临时工作区和可控 Worker。"""

    open = harness.VerificationTests.open
    factory = harness.VerificationTests.factory
    run_step = harness.VerificationTests.run_step

    def setUp(self):
        """创建已登记的本地实例、服务、Skill 和真实仓库方案。"""
        harness.VerificationTests.setup_task(self)
        skill = self.root / "skills" / "android-dialog"
        skill.mkdir(parents=True)
        source = Path(__file__).resolve().parents[1] / "examples/verification-skills/android-dialog/SKILL.md"
        (skill / "SKILL.md").write_bytes(source.read_bytes())
        harness.select_device_plan(self, "android-dialog", write=True)

    def _start(self):
        """从开发交接版本运行至编码测试结束。"""
        self.engine.start("task", expected_commits={"app": self.head})
        run = self.run_step()
        self.assertEqual(run["status"], "running", run["error"])
        self.assertNotIn("runtime", run["steps"][1])
        self.assertNotEqual(self.head, run["commits"]["app"])
        return run["commits"]["app"]

    def test_device_handoff(self):
        """补测后的 commit 进入独立设备，回执和 VaC 证据分别持久化。"""
        commit = self._start()
        released = []
        inventory = self.engine.plans.inventory
        data = inventory()
        self.assertEqual(data["busyDevices"], [])
        self.assertEqual(
            data["lockedResources"],
            {
                "devices": {"mumu": ["task"]},
                "services": {"metro": ["task"]},
                "environments": {"default": ["task"]},
                "skills": {"android-dialog": ["task"]},
            },
        )

        @contextmanager
        def session(executor, step, attempt, repo, version, directory, check):
            check()
            self.assertEqual(step["runtime"]["image_id"], self.executor.image_id.return_value)
            self.assertEqual(version, commit)
            self.assertEqual(inventory()["busyDevices"], ["mumu"])
            yield self.client, {"commit_id": version}
            released.append(attempt)

        with patch.object(mumu, "session", session):
            run = self.run_step()
        self.assertEqual(run["status"], "verified", run["error"])
        self.assertEqual(released, [run["attempts"][1]["id"]])
        after = inventory()
        self.assertFalse(any(after["lockedResources"].values()))
        self.assertEqual(after["busyDevices"], [])
        proof = next(f for f in run["artifacts"] if f["kind"] == "device_session")
        self.assertEqual(json.loads(proof["commit_id"]), {"app": commit})
        self.assertTrue(any(f["kind"] == "vac_report" for f in run["artifacts"]))
        self.assertFalse(hasattr(self.engine, "device"))

    def _with_screenshot(self, *, device_first=True, binding=""):
        """把只允许截图的自定义角色接在当前仓库的设备节点之后。"""
        plans = self.engine.plans
        plans.save_resource(
            {
                "kind": "skills",
                "id": "compare",
                "create": True,
                "revision": "",
                "fields": {
                    "roles": ["custom"],
                    "name": "视觉比对",
                    "body": "截取当前页面",
                    "enabled": True,
                    "observations": ["device_screenshot"],
                },
            }
        )
        repo = plans.inventory()["repositories"][0]
        steps = '["code","android","compare"]' if device_first else '["code","compare"]'
        content = (
            repo["toml"].replace('["code","android"]', steps)
            + """
[steps.compare]
name = "视觉比对"
role = "custom"
skill = "compare"
execute = false
"""
            + binding
        )
        plans.save("demo", "app", content, repo["revision"])
        self.engine.select_plans("task", [{"repository_id": "app", "plan_id": "basic"}], 1)

    def test_shared_device(self):
        """相邻节点共享同一现场，仍独立领取、授权、举证和释放。"""
        self._with_screenshot()
        commit = self._start()
        events = []
        png = b"\x89PNG\r\n\x1a\nfixture"

        @contextmanager
        def session(executor, step, attempt, repo, version, directory, check):
            events.append("load")
            self.assertEqual(commit, version)
            self.client.verify = check
            try:
                yield self.client, {"commit_id": version, "app_restarted": True}
                check()
            finally:
                events.append("release")

        def compare(task, tools):
            events.append("capture")
            self.assertIs(tools.host.device, self.client)
            self.assertIsNone(self.engine.claim())
            self.assertEqual(self.engine.plans.inventory()["busyDevices"], ["mumu"])
            self.assertEqual(
                {d["name"] for d in tools.definitions(task)}, {"test_read", "artifact_read", "device_screenshot"}
            )
            with self.assertRaisesRegex(ValueError, "未授权"):
                tools.call(task, "device_ui_tree", {}, "tree")
            self.client.call.side_effect = [png]
            result = tools.call(task, "device_screenshot", {}, "screen")
            self.assertEqual(result["image"], png)
            output = harness.report(result["id"])
            output["evidence"][0].update(criterion_id=None, expected="布局与基准一致", observed="未发现偏移")
            output["uncovered"] = ["AC-1", "AC-2"]
            return output

        self.compare = compare
        with patch.object(mumu, "session", session):
            run = self.run_step()
        self.assertEqual(events, ["load", "capture", "release"])
        self.assertEqual(run["status"], "verified", run["error"])
        self.assertEqual(run["attempts"][-1]["covered_ac"], [])
        self.assertIsNone(run["attempts"][-1]["output"]["evidence"][0]["criterion_id"])
        self.assertIn('"criterion_id": null', run["prompts"]["app:compare"])
        self.assertEqual([s["role"] for s in self.inputs], ["coding_test", "real_test", "custom"])
        self.assertEqual(len({a["id"] for a in run["attempts"]}), 3)
        receipts = [r for r in run["artifacts"] if r["kind"] == "device_session"]
        self.assertEqual([r["detail"]["reused"] for r in receipts], [False, True])
        self.assertEqual(len({r["detail"]["session_id"] for r in receipts}), 1)
        self.assertFalse(receipts[1]["detail"]["app_restarted"])
        self.assertEqual(self.engine.plans.inventory()["busyDevices"], [])
        shot = next(a for a in run["artifacts"] if a["kind"] == "screenshot")
        self.assertEqual(shot["attempt_id"], run["attempts"][-1]["id"])

    def test_independent_failure(self):
        """前序已覆盖全部条件，专项检查失败仍终止本轮。"""
        self._with_screenshot()
        self._start()

        @contextmanager
        def session(executor, step, attempt, repo, version, directory, check):
            yield self.client, {"commit_id": version}

        def compare(task, tools):
            self.client.call.side_effect = [b"\x89PNG\r\n\x1a\nfixture"]
            output = harness.report(tools.call(task, "device_screenshot", {}, "screen")["id"], "fail")
            output["evidence"][0].update(criterion_id=None, expected="标题完整", observed="标题被裁切")
            output["uncovered"] = ["AC-1", "AC-2"]
            return output

        self.compare = compare
        with patch.object(mumu, "session", session):
            run = self.run_step()
        self.assertEqual(run["status"], "failed", run["error"])
        self.assertEqual([a["covered_ac"] for a in run["attempts"]], [["AC-1"], ["AC-2"], []])
        self.assertEqual(run["attempts"][-1]["result"], "fail")
        self.assertIsNone(self.engine.claim())

    def test_device_boundaries(self):
        """只有相同仓库、设备、应用和服务可以共用会话。"""
        config = {
            "repository_id": "app",
            "device": "mumu",
            "package": "com.example.reader",
            "scheme": "exp+reader",
            "service": "metro",
            "runtime": {"image_id": "current"},
        }
        for key in config:
            with self.subTest(field=key):
                self.assertFalse(can_share_session(config, {**config, key: "other"}))
        self.assertFalse(can_share_session(config, {"role": "human"}))

    def test_custom_starts_device(self):
        """独立绑定的自定义节点可新开会话，但没有手势或 VaC 授权。"""
        self._with_screenshot(
            device_first=False,
            binding="""
service = "metro"
device = "mumu"
package = "com.example.reader"
scheme = "exp+reader"
""",
        )
        self._start()

        def compare(task, tools):
            self.assertFalse({"vac_device", "device_action"} & {d["name"] for d in tools.definitions(task)})
            self.client.call.side_effect = [b"\x89PNG\r\n\x1a\nfixture"]
            return harness.report(tools.call(task, "device_screenshot", {}, "capture")["id"])

        self.compare = compare

        @contextmanager
        def session(executor, step, attempt, repo, version, directory, check):
            check()
            yield self.client, {"commit_id": version}

        with patch.object(mumu, "session", session):
            run = self.run_step()
        self.assertEqual(run["attempts"][-1]["result"], "pass", run["error"])
        receipt = next(f for f in run["artifacts"] if f["kind"] == "device_session")
        self.assertFalse(receipt["detail"]["reused"])

    def test_shared_device_error(self):
        """视觉比对截图故障终止本轮，保留前序证据，重新验证从编码测试开始。"""
        self._with_screenshot()
        commit = self._start()

        @contextmanager
        def session(executor, step, attempt, repo, version, directory, check):
            yield self.client, {"commit_id": version}

        def capture(task, tools):
            self.client.call.side_effect = ValueError("设备截图失败")
            return tools.call(task, "device_screenshot", {}, "proof")

        self.compare = capture
        with patch.object(mumu, "session", session):
            run = self.run_step()
        self.assertEqual(run["status"], "failed")
        self.assertIn("设备截图失败", run["error"])
        self.assertEqual(run["attempts"][-1]["status"], "failed_execution")
        self.assertEqual(run["attempts"][1]["result"], "pass")
        self.assertTrue(run["artifacts"])
        self.assertEqual(self.engine.plans.inventory()["busyDevices"], [])
        self.engine.start("task", expected_commits={"app": commit})
        fresh = self.engine.view("task")["run"]
        self.assertNotEqual(fresh["id"], run["id"])
        self.assertEqual([a["kind"] for a in fresh["artifacts"]], ["coding_patch"])
        self.assertNotIn(fresh["artifacts"][0]["id"], [a["id"] for a in run["artifacts"]])
        self.assertEqual(fresh["attempts"][0]["role"], "coding_test")
        self.assertEqual(fresh["attempts"][0]["input"]["prior_steps"], [])
        self.assertEqual(self.engine.view("task", run["id"])["run"]["artifacts"], run["artifacts"])
        self.assertEqual(self.engine.claim()["step_index"], 0)

    def test_shared_device_interrupted(self):
        """自定义节点运行时取消，设备会话随之回收，不能再截图。"""
        self._with_screenshot()
        self._start()
        released = []

        @contextmanager
        def session(executor, step, attempt, repo, version, directory, check):
            try:
                yield self.client, {"commit_id": version}
            finally:
                released.append(attempt)

        def compare(task, tools):
            self.engine.cancel("task", self.engine.view("task")["run"]["id"])
            return tools.call(task, "device_screenshot", {}, "after-cancel")

        self.compare = compare
        with patch.object(mumu, "session", session):
            run = self.run_step()
        self.assertEqual(run["status"], "cancelled")
        self.assertEqual(run["attempts"][1]["result"], "pass")
        self.assertEqual(len(released), 1)
        self.assertEqual(self.engine.plans.inventory()["busyDevices"], [])
        self.assertNotIn("device_screenshot", [call.args[0] for call in self.client.call.call_args_list])

    def test_no_unbound_custom_device(self):
        """没有相邻设备且未显式绑定时，不得直接读取旧设备。"""
        self._with_screenshot(device_first=False)
        with self.assertRaisesRegex(ValueError, "需要设备"):
            self.engine.start("task", expected_commits={"app": self.head})
        self.assertIsNone(self.engine.claim())

    def test_plan_preview_busy_device(self):
        """占用只提示排队，核对版本时重新读取，不启动容器或泄露安装目录。"""
        key = (str(self.root / "nx_main" / "MuMuManager.exe").casefold(), 0)
        gate = self.engine.sessions.instances[key] = threading.Lock()
        with gate:
            option = self.engine.view("task")["choices"][0]["plans"][0]
            self.assertEqual(option["problem"], "")
            self.assertEqual(option["busyDevices"], ["mumu"])
            self.assertEqual(option["vacSteps"], [1])
            self.assertNotIn("MuMuManager", json.dumps(option))
            self.assertEqual(self.engine.preview_commits("task")["busyDevices"], ["mumu"])
        self.assertEqual(self.engine.preview_commits("task")["busyDevices"], [])
        self.executor.image_id.assert_not_called()
        self.executor.stop_task.assert_not_called()
        self.assertIsNone(self.engine.view("task")["run"])

    def test_disabled_resource(self):
        """停用资源保留方案引用，重新启用后才可启动。运行中不能改用另一设备。"""
        plans = self.engine.plans
        data = plans.inventory()
        for kind, key, names in (
            ("devices", "mumu", ["installation", "vm_index", "adb_server_port"]),
            ("services", "metro", ["environment", "container_port"]),
        ):
            item = data["resources"][kind][key]
            request = {
                "kind": kind,
                "id": key,
                "create": False,
                "revision": data["resourceRevision"],
                "fields": {**{name: item[name] for name in names}, "enabled": False},
            }
            data = plans.save_resource(request)
            self.assertFalse(data["resources"][kind][key]["enabled"])
            option = self.engine.view("task")["choices"][0]["plans"][0]
            self.assertIn(key, option["problem"])
            self.assertEqual(option["problemNode"], "android")
            with self.assertRaisesRegex(ValueError, "已停用"):
                self.engine.preview_commits("task")
            with self.assertRaisesRegex(ValueError, "已停用"):
                self.engine.start("task", expected_commits={"app": self.head})
            request["revision"] = data["resourceRevision"]
            request["fields"]["enabled"] = True
            data = plans.save_resource(request)
        self.engine.start("task", expected_commits={"app": self.head})
        with self.assertRaisesRegex(ValueError, "正在使用"):
            plans.save_resource({**request, "revision": data["resourceRevision"]})

    def test_development_environment_read_only(self):
        """仓库隐式引用 default，直接请求也不能修改、停用或同名创建。"""
        plans = self.engine.plans
        request = {
            "kind": "environments",
            "id": "default",
            "create": False,
            "revision": plans.inventory()["resourceRevision"],
            "fields": {"image": "test/changed", "cpus": 2, "memory_mb": 512, "enabled": True},
        }
        for extra in ({}, {"fields": {"enabled": False}}, {"create": True, "copy_from": "default"}):
            with self.subTest(extra=extra), self.assertRaisesRegex(ValueError, "开发环境只读"):
                plans.save_resource(request | extra)
        self.assertEqual(self.file.read_text(encoding="utf8"), self.settings)
        self.assertEqual(self.executor.catalog.get("default").image, "test/expo:1")

    def _test_environment(self):
        """创建测试副本并返回可编辑请求。

        Returns:
            当前资源修订和副本配置。
        """
        plans = self.engine.plans
        request = {
            "kind": "environments",
            "id": "runner",
            "create": False,
            "revision": plans.inventory()["resourceRevision"],
            "fields": {"image": "test/runner", "cpus": 2, "memory_mb": 512, "enabled": True},
        }
        data = plans.save_resource(request | {"create": True, "copy_from": "default"})
        self.assertEqual(data["resources"]["services"]["metro"]["environment"], "default")
        request["revision"] = data["resourceRevision"]
        return request

    def test_environment_via_metro(self):
        """Metro 间接引用测试环境，停用后阻止启动，重新启用后运行期间不能改。"""
        plans = self.engine.plans
        request = self._test_environment()
        service = {
            "kind": "services",
            "id": "metro",
            "create": False,
            "revision": request["revision"],
            "fields": {"environment": "runner", "container_port": 8081, "enabled": True},
        }
        data = plans.save_resource(service)
        request["revision"] = data["resourceRevision"]
        data = plans.save_resource(request | {"fields": {"enabled": False}})
        self.assertEqual(data["resources"]["services"]["metro"]["environment"], "runner")
        with self.assertRaisesRegex(ValueError, "已停用"):
            self.engine.start("task", expected_commits={"app": self.head})
        with self.assertRaisesRegex(ValueError, "已停用"):
            plans.save_resource(service | {"revision": data["resourceRevision"]})
        with self.assertRaisesRegex(ValueError, "已停用"):
            EnvironmentCatalog.load(self.file).get("runner")
        data = plans.save_resource(request | {"revision": data["resourceRevision"]})
        self.engine.start("task", expected_commits={"app": self.head})
        self.executor.image_id.assert_called_with("test/runner")
        with self.assertRaisesRegex(ValueError, "正在使用"):
            plans.save_resource(request | {"revision": data["resourceRevision"]})

    def test_environment_via_coding_test(self):
        """节点显式选择测试副本，运行时只锁定该副本，不影响开发。"""
        plans = self.engine.plans
        request = self._test_environment()
        repo = plans.inventory()["repositories"][0]
        plans.save("demo", "app", document("app") + '\nenvironment = "runner"\n', repo["revision"])
        self.engine.select_plans("task", [{"repository_id": "app", "plan_id": "basic"}], 1)
        data = plans.save_resource(request | {"fields": {"enabled": False}})
        with self.assertRaisesRegex(ValueError, "已停用"):
            self.engine.start("task", expected_commits={"app": self.head})
        data = plans.save_resource(request | {"revision": data["resourceRevision"]})
        self.engine.start("task", expected_commits={"app": self.head})
        with self.assertRaisesRegex(ValueError, "正在使用"):
            plans.save_resource(request | {"revision": data["resourceRevision"], "fields": {"enabled": False}})
        run = self.run_step()
        # 该替身的编码节点只验证 AC-1，切换环境不能让缺少界面证据的 AC-2 通过。
        self.assertEqual((run["status"], run["error"]), ("blocked_uncovered", "未覆盖 AC-2"))
        self.assertEqual(self.executor.execute.call_args.args[1], "runner")
        self.assertEqual(self.executor.catalog.get("default").image, "test/expo:1")

    def test_invalid_config(self):
        """联网、非回环配置都不能创建运行。"""
        for bad in (self.settings.replace("false", "true"), self.settings.replace("127.0.0.1", "0.0.0.0")):
            self.file.write_text(bad, encoding="utf8")
            with self.assertRaisesRegex(ValueError, "禁止出站"):
                self.engine.start("task", expected_commits={"app": self.head})
        self.assertIsNone(self.engine.view("task")["run"])

    def test_revoked_device(self):
        """冻结后撤销设备授权，不运行设备 Worker。"""
        self._start()
        self.file.write_text(self.settings.replace("vm_index = 0", "vm_index = 1"), encoding="utf8")
        run = self.run_step()
        self.assertEqual(run["status"], "failed")
        self.assertIn("配置已变化", run["error"])
        self.assertEqual(len(self.inputs), 1)

    def test_cancel_waiter(self):
        """设备占用时显示等待，取消后无需等前一轮释放。"""
        self._start()
        job = self.engine.claim()
        gate = threading.Lock()
        gate.acquire()
        manager = self.root / "nx_main" / "MuMuManager.exe"
        self.engine.sessions.instances[(str(manager).casefold(), 0)] = gate
        thread = threading.Thread(target=self.engine.execute, args=(job,), daemon=True)
        thread.start()
        try:
            metro.wait_for(lambda: self.engine.view("task")["run"].get("waitingDevice"), Mock(), "未进入设备排队", 4)
            self.engine.cancel("task", job["run_id"])
            thread.join(4)
            self.assertFalse(thread.is_alive())
            self.assertEqual(self.engine.view("task")["run"]["status"], "cancelled")
            self.assertEqual(len(self.inputs), 1)
        finally:
            gate.release()

    def test_preparation_starts_new_run(self):
        """设备准备失败结束验证。重新验证从编码测试开始，并保留外部转发。"""
        (self.path / "app.json").write_text('{"expo":{"android":{"package":"com.example.reader"},"version":"1"}}')
        harness._git(self.path, "add", "app.json")
        harness._git(self.path, "commit", "-m", "app config")
        self.head = harness._git(self.path, "rev-parse", "HEAD")
        commit = self._start()
        folder = self.executor.state_dir / "metro"
        folder.mkdir(parents=True, exist_ok=True)
        stale = {"serial": self.client.serial, "adb_port": 5038, "port": 8081, "local": 9001}
        (folder / "old.json").write_text(json.dumps(stale))
        other = folder / "other.json"
        other.write_text(json.dumps(dict(stale, serial="127.0.0.1:16448")))
        mappings = {8081: 9001, 8181: 9999}
        launches = []

        def adb(device, *args):
            self.assertEqual(device.serial, self.client.serial)
            if args == ("reverse", "--list"):
                return "\n".join(f"UsbFfs tcp:{k} tcp:{v}" for k, v in mappings.items())
            if args == ("reverse", "--remove", "tcp:8081"):
                mappings.pop(8081)
            elif args == ("reverse", "--no-rebind", "tcp:8081", "tcp:9002"):
                self.assertNotIn(8081, mappings)
                mappings[8081] = 9002
            elif args[:3] == ("shell", "am", "start"):
                launches.append(args)
                if len(launches) == 1:
                    return "Error: activity could not be started"
            elif args[0] == "logcat":
                return serve.call_args.args[4]
            else:
                self.fail(f"意外的设备操作 {args}")
            return ""

        with (
            patch.object(mumu, "_verify_native"),
            patch.object(mumu, "_connect", return_value=self.client),
            patch.object(mumu, "_check_client"),
            patch.object(metro, "serve") as serve,
            patch.object(mumu, "_foreground", return_value="41"),
            patch.object(mumu, "_adb", side_effect=adb),
        ):
            serve.return_value.__enter__.return_value = ("container", 9002)
            run = self.run_step()
            self.assertEqual(run["status"], "failed", run["error"])
            self.assertIn("重启目标应用失败", run["error"])
            self.assertEqual(len(self.inputs), 1)
            self.assertFalse(any(f["kind"] in ("device_session", "vac_report") for f in run["artifacts"]))
            self.assertFalse((folder / "old.json").exists())
            self.executor.stop_task.assert_any_call("metro-old")
            self.assertFalse(self.engine.view("task")["locked"])
            self.assertEqual(run["attempts"][-1]["status"], "failed_execution")
            self.assertIsNone(self.engine.claim())
            previous = run["id"]
            self.engine.start("task", expected_commits={"app": commit})
            fresh = self.run_step()
            self.assertNotEqual(fresh["id"], previous)
            self.assertEqual([a["role"] for a in fresh["attempts"]], ["coding_test", "real_test"])
            self.assertEqual(fresh["attempts"][0]["result"], "pass", fresh["error"])
            self.assertEqual(fresh["attempts"][1]["status"], "pending")
            run = self.run_step()
            self.assertIn("重启目标应用失败", self.engine.view("task", previous)["run"]["error"])

        self.assertEqual(run["status"], "verified", run["error"])
        self.assertEqual(len(launches), 2)
        for command in launches:
            self.assertEqual(command[3:7], ("-S", "-W", "--user", "current"))
            self.assertEqual(command[-2:], ("-p", "com.example.reader"))
        self.assertEqual(mappings, {8181: 9999})
        self.assertEqual(list(folder.iterdir()), [other])
        receipt = next(f["detail"] for f in run["artifacts"] if f["kind"] == "device_session")
        self.assertEqual(receipt["commit_id"], commit)
        self.assertTrue(receipt["app_restarted"])
        self.assertEqual(receipt["recovered_sessions"], 0)

    def test_cleanup_failure(self):
        """释放失败时不得提前推进。"""
        self._start()

        @contextmanager
        def session(*args):
            yield self.client, {"commit_id": args[4]}
            raise ValueError("释放失败")

        with patch.object(mumu, "session", session):
            run = self.run_step()
        self.assertEqual(run["status"], "failed")
        self.assertIn("释放失败", run["error"])


class BridgeTests(unittest.TestCase):
    """验证宿主桥接和资源回收的边界。"""

    def test_offline_localhost(self):
        """Expo 的离线参数和本机监听参数互斥，离线设置必须通过容器环境变量传入。"""
        env = Environment("app", "expo:test")
        executor = Mock(catalog=EnvironmentCatalog({"app": env}))
        executor.ready.return_value = {"containerId": "cid"}
        executor._inspect.return_value = {"Image": "image"}
        executor._run.return_value.code = 0
        runtime = {"profile": asdict(env), "image_id": "image", "port": 8081}
        with (
            patch.object(metro, "_ready", return_value=True),
            metro.serve(executor, "test", runtime, Path("app"), "marker", Mock()),
        ):
            command = executor._run.call_args.args[0]
            self.assertEqual(command[command.index("node") + 1], "--dns-result-order=ipv4first")
            self.assertIn("--localhost", command)
            self.assertNotIn("--offline", command)
            index = command.index("EXPO_OFFLINE=1")
            self.assertEqual(command[index - 1], "--env")
            self.assertLess(index, command.index("cid"))

    def test_instance(self):
        """只启动指定实例，使用该实例报告的端口。"""
        initial = json.dumps({"index": "0", "is_process_started": False})
        ready = json.dumps({"index": "0", "is_android_started": True, "adb_port": 16416})
        runtime = {"manager": "manager", "index": 0, "adb_port": 5038}
        with patch.object(mumu, "_run", side_effect=[initial, "", ready, "", "device"]) as command:
            device = mumu._connect(runtime, Mock())
        self.assertEqual(command.call_args_list[1].args[0], ["manager", "control", "-v", "0", "launch"])
        self.assertEqual(device.serial, "127.0.0.1:16416")
        self.assertEqual(command.call_args.args[0], ["adb", "-P", "5038", "-s", device.serial, "get-state"])

    def test_process_marker(self):
        """旧标记和日志片段不算回执，链接限定本机和应用。"""
        step = {"runtime": {"port": 8081}, "package": "com.example.reader", "scheme": "exp+reader"}
        with (
            patch.object(mumu, "_foreground", return_value="421"),
            patch.object(metro.time, "sleep"),
            patch.object(mumu, "_adb", side_effect=["", "old", "other marker", "marker"]) as adb,
        ):
            pid = mumu._load(Mock(), step, "marker", Mock())
        self.assertEqual(pid, "421")
        self.assertEqual(adb.call_count, 4)
        self.assertIn(
            "exp+reader://expo-development-client/?url=http%3A%2F%2F127.0.0.1%3A8081", adb.call_args_list[0].args
        )
        self.assertIn("--pid=421", adb.call_args.args)

    def test_drift(self):
        """同一端口被重用时保留其他任务的转发，恢复仅停止本轮容器。"""
        executor = Mock()
        executor.state_dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        path = executor.state_dir / "metro" / "attempt.json"
        path.parent.mkdir()
        for port in (9301, 9302):
            path.write_text(json.dumps({"serial": "127.0.0.1:16416", "adb_port": 5038, "port": 8081, "local": 9301}))
            with patch.object(mumu, "_adb", return_value=f"UsbFfs tcp:8081 tcp:{port}") as adb:
                mumu.recover(executor)
            self.assertEqual(adb.call_count, 2 if port == 9301 else 1)
            executor.stop_task.assert_called_with("metro-attempt")
            self.assertFalse(path.exists())

    def test_stale_session(self):
        """只回收同一设备和 ADB 服务的残留。失败时保留凭据供下轮重试。"""
        executor = Mock()
        executor.state_dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        path = executor.state_dir / "metro" / "attempt.json"
        path.parent.mkdir()
        device = Device("127.0.0.1:16416", 5038)
        path.write_text(json.dumps({"serial": device.serial, "adb_port": 5038, "port": 8081, "local": 9301}))
        with patch.object(mumu, "_adb", side_effect=ValueError("设备离线")) as adb:
            self.assertEqual(mumu._recover_device(executor, device, {"adb_port": 5039}), 0)
            adb.assert_not_called()
            with self.assertRaisesRegex(ValueError, "清理上轮 MuMu 会话失败"):
                mumu._recover_device(executor, device, {"adb_port": 5038})
        self.assertTrue(path.exists())
        with patch.object(mumu, "_adb", return_value="UsbFfs tcp:8081 tcp:9900") as adb:
            self.assertEqual(mumu._recover_device(executor, device, {"adb_port": 5038}), 1)
            self.assertEqual(adb.call_count, 1)
        self.assertFalse(path.exists())

    def test_cancel_wait(self):
        """取消的尝试不再探测或启动实例。"""
        probe = Mock()
        with self.assertRaisesRegex(ValueError, "中止"):
            metro.wait_for(probe, Mock(side_effect=ValueError("中止")), "超时")
        probe.assert_not_called()

    def test_native_changes(self):
        """涉及原生依赖时阻止沿用旧包，也拒绝错误的 APK 摘要。"""
        with (
            patch.object(mumu, "_git", return_value="android/build.gradle"),
            self.assertRaisesRegex(ValueError, "手工安装"),
        ):
            mumu._verify_native(Mock(), "new", {"native_commit": None})
        with (
            patch.object(mumu, "_adb", side_effect=["versionName=1", "package:/app/base.apk", "old  /app/base.apk"]),
            self.assertRaisesRegex(ValueError, "摘要不符"),
        ):
            mumu._check_client(Mock(), "com.example.reader", "1", {"apk_sha256": "new"})

    def test_busy_port(self):
        """已有转发不覆盖，失败也停止本轮服务。"""
        executor = Mock()
        executor.state_dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        app = executor.state_dir / "metro"
        app.mkdir()
        (app / "app.json").write_text('{"expo":{"android":{"package":"com.example.reader"},"version":"1"}}')
        repo = Mock()
        repo.head.return_value = "v2"
        step = {"package": "com.example.reader", "runtime": {"port": 8081, "adb_port": 5038}}
        with (
            patch.object(mumu, "_verify_native"),
            patch.object(mumu, "_connect", return_value=Device("device")),
            patch.object(mumu, "_check_client"),
            patch.object(metro, "serve") as serve,
            patch.object(mumu, "_adb", return_value="UsbFfs tcp:8081 tcp:4321") as adb,
        ):
            serve.return_value.__enter__.return_value = ("container", 4321)
            with (
                self.assertRaisesRegex(ValueError, "已有转发"),
                mumu.session(executor, step, "attempt", repo, "v2", executor.state_dir, Mock()),
            ):
                self.fail("不应在已有转发上运行")
            self.assertEqual(adb.call_count, 1)
            executor.stop_task.assert_called_once_with("metro-attempt")

    def test_relay(self):
        """用本地 Node TCP 回显验证实际桥接字节和长连接关闭。"""
        with socket.socket() as backend:
            backend.bind(("127.0.0.1", 0))
            backend.listen()
            backend.settimeout(5)
            bridge = metro._Bridge("docker", "cid", backend.getsockname()[1])
            self.assertEqual(bridge.server_address[0], "127.0.0.1")
            bridge.command = bridge.command[4:]
            threading.Thread(target=bridge.serve_forever, daemon=True).start()
            self.addCleanup(bridge.stop)
            with socket.create_connection(bridge.server_address, 5) as client:
                client.sendall(b"bundle")
                with backend.accept()[0] as service:
                    service.settimeout(5)
                    self.assertEqual(service.recv(6), b"bundle")
                    service.sendall(b"reply")
                    self.assertEqual(client.recv(5), b"reply")
