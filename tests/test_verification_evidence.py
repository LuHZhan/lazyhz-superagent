"""验证节点的举证规则与工作台回看，使用临时 Git、SQLite 和设备替身。"""

import hashlib
import json
import unittest

import test_verification as harness

from sa.db import verification_dao as dbs
from sa.vac.VaCEvidenceManager import review_reports
from sa.verification.protocol import validate
from sa.verification.tools import TestTools


class EvidenceProtocolTests(unittest.TestCase):
    """区分自定义 Agent 的专项证据与按验收项提交的证据。"""

    def test_incomplete_vac_request_with_valid_digest(self) -> None:
        """原始请求缺少断言时，即使存储摘要匹配也无法证明核验通过。"""
        request = {"report_id": "report", "criterion_id": "AC-1", "data": {"steps": [{"action": "tap"}]}}
        report = {
            "report_id": "report",
            "criterion_id": "AC-1",
            "references": ["request"],
            "result": "inconclusive",
            "steps": [],
            "assertions": [],
            "summary": "未完成",
        }
        rows = []
        for key, kind, record in (("request", "vac_request", request), ("report", "vac_report", report)):
            content = json.dumps(record).encode()
            rows.append({"id": key, "kind": kind, "content": content, "digest": hashlib.sha256(content).hexdigest()})
        with self.assertRaisesRegex(ValueError, "原始请求"):
            review_reports(rows, {"result": "inconclusive", "evidence": []}, {"AC-1"})

    def test_independent_evidence(self):
        criteria = {"AC-1", "AC-2"}
        records = {"shot": {"tool": "device_screenshot", "success": True}}
        output = harness.report("shot")
        output["evidence"][0]["criterion_id"] = None
        output["uncovered"] = sorted(criteria)
        self.assertEqual(validate(output, criteria, records, "custom"), [])
        for role, tool in [("coding_test", "test_exec"), ("real_test", "vac_device"), ("human", "human")]:
            with self.subTest(role=role), self.assertRaises(ValueError):
                validate(output, criteria, {"shot": {"tool": tool, "success": True}}, role)
        for invalid in [
            output | {"uncovered": []},
            output | {"evidence": []},
            output | {"evidence": [output["evidence"][0] | {"criterion_id": "AC-3"}]},
        ]:
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                validate(invalid, criteria, records, "custom")
        for invalid in [
            {},
            {"shot": {"tool": "device_screenshot", "success": False}},
            {"shot": {"tool": "device_status", "success": True}},
        ]:
            with self.subTest(records=invalid), self.assertRaises(ValueError):
                validate(output, criteria, invalid, "custom")

        mixed = harness.report("shot")
        mixed["evidence"].extend(output["evidence"])
        self.assertEqual(validate(mixed, criteria, records, "custom"), ["AC-1"])


class VerificationEvidenceTests(unittest.TestCase):
    """将 Worker 的证据提交到与正式执行器相同的验收事务。"""

    setUp = harness.VerificationTests.setUp
    open = harness.VerificationTests.open
    run_step = harness.VerificationTests.run_step
    factory = harness.VerificationTests.factory
    _start_device = harness.VerificationTests._start_device

    def _claim(self):
        """运行首步并领取真实测试，固定测试工具的尝试与版本。"""
        self._start_device()
        job = self.engine.claim()
        self.task = {"assignmentId": job["id"]}
        config = json.loads(job["plan_snapshot_json"])[job["step_index"]]
        with self.store.transaction() as db:
            self.run, self.stage = self.engine.bound(db, "task", job["id"], "running")
        repos = self.engine.verify_version("task", self.run)
        self.bound_tools = TestTools(
            self.engine, job, repos, config, str(self.root), self.engine.sessions.guard, self.client
        )
        self.addCleanup(self.bound_tools.close)

    def _check(self, output):
        """提交证据并返回本次运行的工作台视图。

        Args:
            output: 模拟 Tester 的节点输出。

        Returns:
            包含本次业务判定和材料索引的运行。
        """
        with self.store.transaction() as db:
            dbs.accept_step_result(db, self.run, self.stage, output)
        return self.engine.view("task")["run"]

    def _saved_observation(self):
        """构造历史记录，当前规则生成会话不再接受设备工具调用。"""
        with self.store.transaction() as db:
            return dbs.save_artifact(db, self.run, self.stage["id"], "tool_call", "现场记录", tool="device_ui_tree")

    def test_observation_failure(self):
        """本版本现场记录可以证明失败，但不能证明通过，也不能跨尝试复用。"""
        self._claim()
        raw = self._saved_observation()
        output = harness.report(raw, "fail")
        output["evidence"][0].update(expected="无底部按钮", observed="仍显示底部按钮")
        with self.assertRaisesRegex(ValueError, "实际执行"):
            self._check({**output, "result": "pass"})
        with self.store.transaction() as db:
            with self.assertRaisesRegex(ValueError, "引用不存在"):
                dbs.check_output(db, self.run, {**self.stage, "id": "other"}, output)
            for tool in ("device_screenshot", "device_logs"):
                key = dbs.save_artifact(db, self.run, self.stage["id"], "tool_call", "现场记录", tool=tool)
                self.assertEqual(dbs.check_output(db, self.run, self.stage, harness.report(key, "fail")), ["AC-1"])
        view = self._check(output)
        self.assertEqual(view["status"], "failed")
        self.assertEqual(view["attempts"][-1]["output"], output)
        self.assertFalse(any(f["kind"] == "vac_report" for f in view["artifacts"]))
        self.assertNotIn("detail", next(f for f in view["artifacts"] if f["id"] == raw))

    def test_report_failure(self):
        """不能只选通过报告或借其他验收项的现场记录漏报实际失败。"""
        self._claim()
        passed = self.bound_tools.run_rules({"checks": [harness.CHECK]})
        output = harness.report(passed["artifacts"][0], "fail")
        output["evidence"][0]["criterion_id"] = "AC-2"
        output["uncovered"] = ["AC-1"]
        with self.assertRaisesRegex(ValueError, "逐项"):
            self._check(output)
        self.client.call.side_effect = [
            harness.CLOSED,
            "",
            harness.OPENED,
            harness.OPENED,
            "",
            harness.OPENED,
            harness.OPENED,
            harness.OPENED,
        ]
        failed = self.bound_tools.run_rules({"checks": [harness.CHECK]})
        self.assertEqual(failed["result"], "fail")
        raw = self._saved_observation()
        with self.assertRaisesRegex(ValueError, "逐项"):
            self._check(harness.report(raw, "fail"))
        output["evidence"][0].update(references=[failed["artifacts"][0]], observed=failed["summary"])
        view = self._check(output)
        self.assertEqual(view["status"], "failed")
        reports = [f["detail"] for f in view["artifacts"] if f["kind"] == "vac_report"]
        self.assertEqual([r["result"] for r in reports], ["pass", "fail"])
        self.assertTrue(reports[1]["assertions"][0]["observed"])
        self.assertTrue(all("detail" not in f for f in view["artifacts"] if f["kind"] == "vac_source"))

    def test_failed_collection(self):
        """设备异常只显示已执行的步骤及异常，不产生判定报告。"""
        self._start_device()
        self.client.call.side_effect = [harness.CLOSED, "", ValueError("设备断开")]
        view = self.run_step()
        self.assertEqual(view["status"], "failed")
        self.assertEqual(view["attempts"][-1]["status"], "failed_execution")
        records = {r["kind"]: r for r in view["artifacts"]}
        self.assertNotIn("vac_report", records)
        self.assertEqual(records["vac_error"]["detail"]["data"]["reason"], "设备断开")
        self.assertEqual(records["vac_step"]["detail"]["data"]["step"]["action"], "tap_element")
        self.assertEqual(records["vac_request"]["detail"]["criterion_id"], "AC-2")
