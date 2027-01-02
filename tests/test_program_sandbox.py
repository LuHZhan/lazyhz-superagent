"""Python 设备验证的权限、审批、执行和复跑回归测试。"""

import hashlib
import json
import unittest
from dataclasses import asdict, replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import test_verification as harness

from sa.db import verification_dao as records
from sa.devices.gateway import DeviceGateway
from sa.execution.environments import Environment
from sa.execution.sandbox import freeze_sdk, load_sdk
from sa.verification import vac_replay
from sa.verification.programs.evidence import result_for, verify_receipts
from sa.verification.programs.runner import run_program
from sa.verification.protocol import encode, plan, validate
from sa.verification.tools import Device
from sa.workers.runtime import WorkerOutput
from sa.workers.worker import Workers

SANDBOX = {
    "id": "phone",
    "role": "real_test",
    "sandbox": True,
    "environment": "default",
    "device_actions": ["ui_tree", "tap"],
}


class PermissionTests(unittest.TestCase):
    """不依赖提示词或脚本诚实，宿主强制约束设备请求。"""

    def test_frozen_sdk(self):
        """复跑只接受相同内容的 SDK，当前安装版本不能替换旧快照。"""
        with TemporaryDirectory() as directory:
            state = Path(directory)
            digest = freeze_sdk(state)
            baseline = load_sdk(state, digest)
            with patch("sa.execution.sandbox._sdk", side_effect=AssertionError("不能替换旧版本")):
                self.assertEqual(load_sdk(state, digest), baseline)
                (state / "sdk" / (digest + ".snapshot")).write_bytes(b"{}")
                with self.assertRaisesRegex(ValueError, "SDK"):
                    load_sdk(state, digest)
            with self.assertRaisesRegex(ValueError, "SDK"):
                load_sdk(state, "../sdk")

    def test_limited_plan(self):
        self.assertEqual(plan([harness.CODE, SANDBOX], {}, freeze=True)[1]["execute"], False)
        for change in (
            {"ontology": True},
            {"skill": "project"},
            {"sandbox": False},
            {"device_actions": []},
            {"device_actions": ["tap"]},
            {"device_actions": ["screenshot", "type_text"]},
            {"device_actions": ["ui_tree", "shell"]},
            {"device_actions": ["ui_tree", "ui_tree"]},
            {"environment": "../app"},
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                plan([harness.CODE, SANDBOX | change], {}, freeze=True)

    def test_code_only_regression(self):
        """编码回归通过不能占用尚未验收的视觉条件。"""
        report = harness.report("ok")
        report["evidence"][0]["criterion_id"] = None
        report["uncovered"] = ["AC-1", "AC-2"]
        records = {"ok": {"tool": "test_exec", "success": True}}
        self.assertEqual(validate(report, set(report["uncovered"]), records, "regression"), [])
        with self.assertRaises(ValueError):
            validate(report, set(report["uncovered"]), records, "coding_test")
        with self.assertRaises(ValueError):
            validate(report, {"AC-1", "AC-2"}, records | {"ok": {"tool": "test_exec", "success": False}}, "regression")

    def test_gateway(self):
        client, authorize = Mock(), Mock()
        gateway = DeviceGateway(client, "app", frozenset({"tap", "ui_tree"}), authorize, Mock())
        for name, args in [
            ("shell", ["id"]),
            ("tap", [True, 1]),
            ("tap", [1, -1]),
            ("screenshot", []),
            ("ui_tree", ["other"]),
            ("tap", [1, 2, "other"]),
        ]:
            with self.subTest(name=name), self.assertRaises(ValueError):
                gateway.dispatch(name, args)
        client.call.assert_not_called()
        client.call.return_value = "<hierarchy/>"
        self.assertEqual(gateway.dispatch("ui_tree", []), "<hierarchy/>")
        authorize.side_effect = ValueError("撤权")
        with self.assertRaisesRegex(ValueError, "撤权"):
            gateway.dispatch("tap", [1, 2])
        client.call.assert_called_once_with("device_ui_tree", {})

    def test_type_text(self):
        """拒绝未授权输入、错误焦点、密码框、控制字符和命令分隔符。"""
        client = Mock()
        gate = DeviceGateway(client, "app", frozenset({"type_text", "ui_tree"}), Mock(), Mock())
        with self.assertRaises(ValueError):
            DeviceGateway(client, "app", frozenset({"ui_tree"}), Mock(), Mock()).dispatch("type_text", ["story"])
        for value in ("abc;def", "a%sb", "one\ntwo", "a" * 65, " story", 123):
            with self.subTest(value=value), self.assertRaises(ValueError):
                gate.dispatch("type_text", [value])
        client.call.assert_not_called()
        xml = '<hierarchy><node package="app" class="android.widget.EditText" enabled="true" focused="true" password="false"/></hierarchy>'
        for invalid in (
            xml.replace('package="app"', 'package="another"'),
            xml.replace('password="false"', 'password="true"'),
            xml.replace('focused="true"', 'focused="false"'),
        ):
            client.call.return_value = invalid
            with self.assertRaisesRegex(ValueError, "输入框"):
                gate.dispatch("type_text", ["story"])
        self.assertTrue(all(c.args[0] == "device_ui_tree" for c in client.call_args_list))
        client.call.side_effect = [xml, ""]
        gate.dispatch("type_text", ["Story 2"])
        client.call.assert_called_with("device_type_text", {"text": "Story 2"})
        self.assertEqual([e["action"] for e in gate.events[-2:]], ["ui_tree", "type_text"])
        with patch("sa.verification.tools.subprocess.run") as run:
            run.return_value.stdout = b""
            device = Device("test")
            device.call("device_type_text", {"text": "Story 2"})
            self.assertEqual(run.call_args.args[0], ["adb", "-s", "test", "shell", "input", "text", "Story%s2"])
            with self.assertRaises(ValueError):
                device.call("device_type_text", {"text": "cat /"})
            run.assert_called_once()

    def test_mumu_dump_output(self):
        """MuMu 的导出提示和进程退出信息不能混入 SDK 的 XML。"""
        client, save = Mock(), Mock()
        gate = DeviceGateway(client, "app", frozenset({"ui_tree"}), Mock(), save)
        xml = "<hierarchy><node/></hierarchy>"
        client.call.return_value = (
            '<?xml version="1.0"?>' + xml + "UI hierchary dumped to: /dev/tty\nSegmentation fault"
        )
        self.assertEqual(gate.dispatch("ui_tree", []), xml)
        save.assert_called_once_with("ui_tree", xml.encode(), "application/xml")
        for broken in ("unexpected", "<hierarchy><node>", "<hierarchy></hierarchy></hierarchy>"):
            client.call.return_value = broken
            with self.assertRaisesRegex(ValueError, "界面树"):
                gate.dispatch("ui_tree", [])
        self.assertEqual(len(gate.events), 1)

    def test_changed_execution_profile(self):
        original = Environment("default", "tester")
        config = SANDBOX | {"package": "app", "sandbox_profile": asdict(original)}
        executor, device = Mock(), Mock()
        executor.catalog.get.return_value = replace(original, timeout_seconds=60)
        with self.assertRaisesRegex(ValueError, "沙箱执行环境已变化"):
            run_program(executor, config, {"AC-1": "check"}, "script", device, Mock(), Mock())
        device.call.assert_not_called()
        executor.ready.assert_not_called()

    def test_incomplete_and_forged(self):
        client = Mock()
        client.call.return_value = "<hierarchy/>"
        config = SANDBOX | {"package": "app", "image_id": "test", "sdk_id": "sdk"}
        criteria = {"AC-1": "test"}
        good = ["check", "AC-1", True, "ok"]
        for events in (
            [good],
            [["ui_tree"], good, good],
            [["ui_tree"], ["check", "AC-1", 1, "bad"]],
            [["ui_tree"], ["tap", 1, 2], good],
            [["ui_tree"]],
            [["shell", "id"]],
        ):

            def fake(*args, events=events):
                for event in events:
                    args[-1](event)
                return ""

            with self.subTest(events=events), patch("sa.verification.programs.runner.execute_python", fake):
                receipt = run_program(Mock(), config, criteria, "x", client, Mock(), Mock(return_value="r"))
                self.assertEqual(
                    result_for("r", {"receipt": receipt, "digest": "test"}, criteria)["result"], "inconclusive"
                )
        with self.assertRaises(ValueError):
            verify_receipts(
                {"events": [{"action": "ui_tree", "ref": "x", "args": []}]},
                {"x": ("ui_tree", b"<hierarchy/>", "changed")},
                ["ui_tree"],
            )


class ProgramTests(unittest.TestCase):
    """使用真实任务库与调度器，以可控的 Worker 和设备检查角色隔离。"""

    open = harness.VerificationTests.open
    run_step = harness.VerificationTests.run_step

    def setUp(self):
        harness.VerificationTests.setup_task(self)
        harness.select_device_plan(self, "")
        harness.simulate_session(self)
        path = self.root / "verification-plans" / "app.toml"
        raw = path.read_bytes()
        text = raw.decode().replace(
            "[steps.android]", '[steps.android]\nsandbox=true\nenvironment="default"\ndevice_actions=["ui_tree","tap"]'
        )
        self.engine.plans.save("demo", "app", text, hashlib.sha256(raw).hexdigest())
        self.engine.select_plans(
            "task", [{"repository_id": "app", "plan_id": "basic"}], self.engine.view("task")["planRevision"]
        )
        self.engine.start("task", expected_commits={"app": self.head})
        self.assertEqual(self.run_step()["status"], "running")
        self.client.call.side_effect = None
        self.client.call.return_value = "<hierarchy/>"
        self.results = [True, True, False]
        self.decisions = ["execute"]
        self.phases = []
        self.enterContext(patch("sa.verification.programs.runner.execute_python", self.execute_python))

    def execute_python(self, *args):
        self.assertEqual(args[-2], "script")
        handle = args[-1]
        handle(["ui_tree"])
        for key in ("AC-1", "AC-2"):
            handle(["check", key, self.results[0], "测量"])
        self.results.pop(0)
        return ""

    def factory(self, identity, tools):
        legacy = harness.VerificationTests.factory(self, identity, tools)

        def turn(task, text, session, record):
            phase = task.get("vacPhase")
            if not phase:
                return legacy.run_turn(task, text, session, record)
            self.phases.append(phase)
            record(session or identity.worker_id, "turn")
            context = json.loads(text)
            names = {t["name"] for t in tools.definitions(task)}
            if phase == "write":
                self.assertNotIn("vac_capability_read", names)
                self.assertIn("sandbox_run", names)
                probe = tools.call(task, "sandbox_run", {"source": "script"}, "1")
                reply = {"probe_id": probe["probe_id"], "design": "read", "start": "home"}
            else:
                self.assertEqual(names, {"artifact_read"})
                with self.assertRaises(ValueError):
                    tools.call(task, "sandbox_run", {"source": "script"}, "2")
                if phase == "criteria":
                    self.assertEqual(set(context), {"phase", "acceptance_criteria"})
                    reply = {"points": {"AC-1": ["a"], "AC-2": ["b"]}}
                else:
                    reply = {"digest": context["digest"], "decision": self.decisions.pop(0), "reason": "ok"}
            return WorkerOutput("result", encode(reply))

        return Mock(run_turn=turn)

    def test_approval_and_replay(self):
        run = self.run_step()
        self.assertEqual(run["status"], "verified", run["error"])
        self.assertEqual(self.phases, ["criteria", "write", "review"])
        digest = next(r["detail"]["digest"] for r in run["artifacts"] if r["kind"] == "review_decision")
        source = vac_replay.ReplayRequest("task", run["attempts"][-1]["id"], digest)
        with patch.object(Workers, "get", side_effect=AssertionError("禁止创建模型会话")):
            result = vac_replay.replay_vac(self.tools, self.root, source, self.root / "replay")
            self.assertEqual(result["result"], "fail")
            self.assertEqual(self.engine.view("task")["run"]["status"], "verified")
            with self.store.transaction() as db:
                db.execute("UPDATE verification_artifacts SET content=x'00' WHERE kind='program_probe'")
            with self.assertRaisesRegex(ValueError, "试跑"):
                vac_replay.replay_vac(self.tools, self.root, source, self.root / "tamper")
        self.assertEqual(self.client.call.call_count, 3)

    def test_diagnosis_never_changes_result(self):
        self.results = [True, False]
        self.decisions = ["execute", "execute"]
        run = self.run_step()
        self.assertEqual(self.phases, ["criteria", "write", "review", "diagnosis"])
        self.assertEqual(run["attempts"][-1]["output"]["result"], "fail")
        with self.store.transaction() as db:
            original = records.get_latest_run(db, "task")
            step = records.get_latest_attempt(db, original["id"])
            output = json.loads(step["output_json"])
            with self.assertRaisesRegex(ValueError, "机器报告"):
                records.check_output(db, original, step, output | {"result": "pass"})
            db.execute("UPDATE verification_artifacts SET content=x'00' WHERE kind='program_device'")
            with self.assertRaisesRegex(ValueError, "证据摘要"):
                records.check_output(db, original, step, output)

    def test_revoked_plan_prevents_replay(self):
        """本地方案变化后，旧的审批不能向真机发送首条命令。"""
        run = self.run_step()
        digest = next(r["detail"]["digest"] for r in run["artifacts"] if r["kind"] == "review_decision")
        source = vac_replay.ReplayRequest("task", run["attempts"][-1]["id"], digest)
        path = self.root / "verification-plans" / "app.toml"
        path.write_bytes(path.read_bytes().replace(b'"ui_tree","tap"', b'"ui_tree"'))
        with self.assertRaisesRegex(ValueError, "方案已变化"):
            vac_replay.replay_vac(self.tools, self.root, source, self.root / "revoked")
        self.assertEqual(self.client.call.call_count, 2)

    def test_revise_and_recheck(self):
        self.decisions = ["changes_requested", "execute"]
        self.results = [True, True, True]
        run = self.run_step()
        self.assertEqual(run["status"], "verified", run["error"])
        self.assertEqual(self.client.call.call_count, 3)
        self.assertEqual(self.phases, ["criteria", "write", "review", "write", "review"])

    def test_rejected(self):
        self.decisions = ["inconclusive"]
        run = self.run_step()
        self.assertEqual(run["status"], "inconclusive", run["error"])
        self.assertEqual(self.client.call.call_count, 1)
        self.assertFalse(any(r["kind"] == "program_request" for r in run["artifacts"]))
