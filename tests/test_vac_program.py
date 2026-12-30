"""在内存中重放 Android 界面树，校验独立规格、基础动作和设备回执。"""

import hashlib
import json
import unittest
from copy import deepcopy
from unittest.mock import Mock, patch

import test_vac_ontology as chapter
import test_verification as harness

from sa.vac.program import READS, compile_program, ensure_acceptance, validate_spec
from sa.vac.program_driver import ProgramDriver
from sa.vac.VaCCompiler import validate_and_bind
from sa.vac.VaCEvidenceManager import VaCEvidenceManager, review_reports
from sa.vac.VaCRuntime import run_check


class ProgramDriverTests(unittest.TestCase):
    """对同一验收项区分手势、实测、前提和最终判定。"""

    def setUp(self) -> None:
        """用脚本化数据替代设备，压缩只读等待时间。"""
        self.enterContext(patch("sa.vac.VaCAndroid.POLL_SECONDS", 0))
        self.enterContext(patch("sa.vac.VaCAndroid.WAIT_SECONDS", 0.02))
        self.rows = []
        self.spec = deepcopy(chapter.SPEC)
        self.request = deepcopy(chapter.CHECK["request"])
        self.call = Mock()
        self.container = None

    def _write(self, kind: str, data: dict, key: str | None) -> str:
        """保留原始请求和全部证据，模拟存储层摘要。"""
        key = key or str(len(self.rows))
        if kind == "vac_request":
            data["data"]["bindings"] = self.config
            data["data"]["ontology"] = {"version": 1}
        content = json.dumps(data).encode()
        self.rows.append({"kind": kind, "id": key, "content": content, "digest": hashlib.sha256(content).hexdigest()})
        return key

    def _run(self, replies: list) -> dict:
        """使用正式的程序编译、预检、驱动、判定和证据复核。"""
        spec = validate_spec(self.spec)
        actions = READS | {"tap", "swipe", "back"}
        self.config = {
            "package": chapter.PACKAGE,
            "actions": sorted(actions),
            "spec": spec,
            "targets": {name: {"id": chapter.PACKAGE + ":id/" + name} for name in chapter.NAMES},
            "screen": "chapters",
            "dynamic": True,
        }
        if self.container:
            self.config["targets"]["chapter_entry"]["container"] = self.container
        self.call.side_effect = replies
        evidence = VaCEvidenceManager("AC-2", self._write)
        driver = ProgramDriver(self.config, self.call, Mock(), evidence)
        plan = validate_and_bind(compile_program(self.request), driver)
        ensure_acceptance(plan, spec)
        result = run_check(plan, driver, evidence)
        self.output = {
            "result": result["result"],
            "evidence": [{"criterion_id": "AC-2", "references": [result["report_id"]]}],
        }
        review_reports(self.rows, self.output, {"AC-2"}, specs={"AC-2": spec}, knowledge_version=1)
        return result

    def test_safe_tap(self) -> None:
        """使用同一帧的差集，点击点落在面板上方，一次触发一次回执。"""
        result = self._run([harness.CLOSED, "", chapter.OPENED, chapter.OPENED, "", harness.CLOSED, harness.CLOSED])
        self.assertEqual(result["result"], "pass")
        gestures = [call.args[1] for call in self.call.call_args_list if call.args[0] == "device_action"]
        self.assertEqual(
            gestures, [{"action": "tap", "coordinates": [60, 35]}, {"action": "tap", "coordinates": [240, 150]}]
        )
        with self.assertRaisesRegex(ValueError, "知识版本"):
            review_reports(self.rows, self.output, {"AC-2"}, specs={"AC-2": self.spec}, knowledge_version=2)
        with self.assertRaisesRegex(ValueError, "独立验收规格"):
            review_reports(self.rows, self.output, {"AC-2"}, specs={"AC-2": {**self.spec, "expected": True}})
        row = next(row for row in self.rows if row["kind"] == "vac_receipt")
        original = row["content"]
        for field, value in [("action", "back"), ("coordinates", [61, 35])]:
            changed = json.loads(original)
            changed["data"]["arguments"][field] = value
            row["content"] = json.dumps(changed).encode()
            row["digest"] = hashlib.sha256(row["content"]).hexdigest()
            with self.assertRaisesRegex(ValueError, "手势"):
                review_reports(self.rows, self.output, {"AC-2"}, specs={"AC-2": self.spec})

    def test_lost_precondition(self) -> None:
        """目标提前消失时不能把未执行的外部点击算作通过。"""
        result = self._run([harness.CLOSED, "", chapter.OPENED, harness.CLOSED])
        self.assertEqual(result["result"], "inconclusive")
        self.assertEqual(sum(call.args[0] == "device_action" for call in self.call.call_args_list), 1)

    def test_blocked_region(self) -> None:
        """点击区域被其他可交互控件遮挡时保持待定。"""
        overlay = '<node package="com.example.reader" clickable="true" bounds="[0,0][480,300]"/>'
        blocked = chapter.OPENED.replace("</hierarchy>", overlay + "</hierarchy>")
        result = self._run([harness.CLOSED, "", chapter.OPENED, blocked])
        self.assertEqual(result["result"], "inconclusive")
        self.assertEqual(sum(call.args[0] == "device_action" for call in self.call.call_args_list), 1)

    def test_unseen_state(self) -> None:
        """从未出现过的动态控件不等于已经关闭。"""
        self.spec.update(prepare=[], trigger=None)
        self.request["steps"] = [{"action": "visible", "target": "chapter_dialog"}]
        result = self._run([harness.CLOSED] * 3)
        self.assertEqual(result["result"], "inconclusive")

    def test_trigger_back(self) -> None:
        """明确要求返回时才允许返回，复核焦点并仅发送一次。"""
        trigger = {"action": "back", "target": "chapter_dialog"}
        self.spec.update(prepare=[], trigger=trigger)
        self.request["steps"] = [{"action": "require", "target": "chapter_dialog"}, trigger]
        result = self._run([chapter.OPENED, chapter.OPENED, True, "", harness.CLOSED, harness.CLOSED])
        self.assertEqual(result["result"], "pass")
        self.call.assert_any_call("vac_back_ready", {"package": chapter.PACKAGE})
        self.call.assert_any_call("device_action", {"action": "back", "coordinates": []})

    def test_trigger_swipe(self) -> None:
        """滑动使用实际控件内的几何位置，原始坐标不由模型传入。"""
        page = chapter.OPENED.replace('id/chapter_dialog"', 'id/chapter_dialog" enabled="true"')
        trigger = {"action": "swipe", "target": "chapter_dialog", "direction": "down"}
        self.spec.update(prepare=[], trigger=trigger)
        self.request["steps"] = [{"action": "wait_until", "target": "chapter_dialog"}, trigger]
        result = self._run([page, page, "", page, page])
        self.assertEqual(result["result"], "fail")
        self.call.assert_any_call("device_action", {"action": "swipe", "coordinates": [240, 550, 240, 799]})

    def test_position_baseline(self) -> None:
        """位置观测必须在触发前，触发后禁止覆盖旧基线。"""
        self.spec.update(prepare=[], property="position_unchanged", expected=True)
        self.request["expect"] = [{"property": "position_unchanged", "target": "chapter_dialog", "expected": True}]
        baseline = {"action": "read_position", "target": "chapter_dialog"}
        self.request["steps"] = [baseline, *self.request["steps"][1:]]
        result = self._run([chapter.OPENED] * 3 + ["", chapter.OPENED, chapter.OPENED])
        self.assertEqual(result["result"], "pass")
        self.request["steps"].append(baseline)
        with self.assertRaisesRegex(ValueError, "位置基线"):
            self._run([])

    def test_missing_container(self) -> None:
        """预设要求的容器缺失时，即使入口同名且可点击也不操作。"""
        self.container = "chapter_dialog"
        result = self._run([harness.CLOSED])
        self.assertEqual(result["result"], "inconclusive")
        self.assertEqual([call.args[0] for call in self.call.call_args_list], ["device_ui_tree"])
