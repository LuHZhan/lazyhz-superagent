"""用受控 Android UI 树验证 VaC 契约，关键断言与复核不依赖模型或设备。"""

import hashlib
import json
import unittest
from copy import deepcopy
from unittest.mock import Mock, patch

from sa.vac.VaCAndroid import AndroidDriver
from sa.vac.VaCBindings import ACTIONS, check_bindings, device_schema
from sa.vac.VaCEvidenceManager import VaCEvidenceManager, review_reports
from sa.vac.VaCOracle import VaCOracle
from sa.vac.VaCRuntime import run_check
from sa.verification.protocol import plan, validate
from sa.verification.tools import Device

CONFIG = dict(
    package="reader",
    screen="list",
    region=[0, 0, 400, 700],
    actions=sorted(ACTIONS),
    targets={
        "list": {"id": "list"},
        "item": {"description": "item", "detail": "details"},
        "details": {"id": "details"},
        "dialog": {"id": "panel", "entry": "item", "outside": "shade", "handle": "bar"},
        "bar": {"id": "bar"},
        "shade": {"id": "shade"},
        "buttons": {"id": "buttons", "container": "dialog"},
    },
)
ITEM = '<node package="reader" content-desc="item" clickable="true" enabled="true" bounds="[0,0][80,60]"/>'
PANEL = (
    '<node package="reader" resource-id="shade" bounds="[0,0][400,700]"/>'
    '<node package="reader" resource-id="panel" bounds="[0,200][400,700]">'
    '<node package="reader" resource-id="bar" bounds="[50,200][350,240]"/></node>'
)
TREE = (
    '<hierarchy rotation="0"><node package="reader" resource-id="list" bounds="[0,0][400,700]">'
    + ITEM
    + "{}</node></hierarchy>UI hierarchy dumped to /dev/tty"
)
CLOSED, OPEN = TREE.format(""), TREE.format(PANEL)
DETAIL = TREE.format('<node package="reader" resource-id="details" bounds="[0,0][400,700]"/>')
RULE = dict(target="dialog", property="visible", expected=False)
STEPS = [
    dict(action="tap_element", target="item"),
    dict(action="wait_until_visible", target="dialog"),
    dict(action="tap_outside", target="dialog"),
]
REQUEST = dict(steps=STEPS, expect=[RULE])


class VaCTests(unittest.TestCase):
    def setUp(self) -> None:
        """每个测试使用独立的设备脚本、调用状态和原始记录。"""
        self.rows = []
        self.call = Mock()
        self.active = Mock()
        self.config = deepcopy(CONFIG)
        self.enterContext(patch("sa.vac.VaCAndroid.POLL_SECONDS", 0))
        self.enterContext(patch("sa.vac.VaCAndroid.WAIT_SECONDS", 0.04))

    def _write(self, kind: str, data: dict, key: str | None) -> str:
        """模拟存储层自动编号并计算摘要。

        Args:
            kind: 记录类型。
            data: 保存的原始内容。
            key: SA 的预分配报告编号。

        Returns:
            记录编号。
        """
        key = key or str(len(self.rows))
        content = json.dumps(data).encode()
        self.rows.append(dict(id=key, kind=kind, content=content, digest=hashlib.sha256(content).hexdigest()))
        return key

    def _run(self, request: dict, replies: list, criterion: str = "AC-2") -> dict:
        """执行一份完整请求。

        Args:
            request: 核验请求。
            replies: 驱动操作按时间顺序得到的回执。
            criterion: 绑定的验收项。

        Returns:
            保存报告后的摘要。
        """
        self.call.side_effect = replies
        evidence = VaCEvidenceManager(criterion, self._write)
        driver = AndroidDriver(self.config, self.call, self.active, evidence)
        return run_check(request, driver, evidence)

    def test_dialog_results(self) -> None:
        """相同的手势回执不能代替实际关闭结果。"""
        for page, verdict in ((CLOSED, "pass"), (OPEN, "fail")):
            with self.subTest(verdict=verdict):
                reply = self._run(REQUEST, [CLOSED, "", OPEN, OPEN, "", page, page])
                self.assertEqual(reply["result"], verdict)
                report = json.loads(self.rows[-1]["content"])
                self.assertEqual([s["action"] for s in report["steps"]], [s["action"] for s in STEPS])
                self.assertEqual(report["assertions"], [dict(RULE, observed=page == OPEN, result=verdict)])
                self.assertNotIn("position", str(report))
                self.assertEqual(reply["report_id"], self.rows[-1]["id"])

    def test_whole_request(self) -> None:
        """拒绝未授权的末步和非法断言，首步也不能触发。"""
        for bad in [
            dict(action="tap", coordinates=[1, 700]),
            dict(action="swipe", coordinates=[1, True, 1, 2]),
            dict(action="unknown"),
            dict(action="tap_outside", target="item"),
            dict(action="press_back", target="foreign"),
            dict(action="back", extra=1),
            dict(action=[]),
            dict(action="find_element", target={}),
        ]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self._run(dict(REQUEST, steps=STEPS + [bad]), [])
        for bad in [
            dict(REQUEST, steps=[]),
            dict(REQUEST, expect=[]),
            dict(REQUEST, steps=STEPS * 12),
            dict(REQUEST, device="id"),
            dict(REQUEST, expect=[dict(RULE, expected=0)]),
            dict(REQUEST, expect=[dict(RULE, observed=False)]),
            dict(REQUEST, expect=[dict(RULE, target=[])]),
            dict(REQUEST, expect=[dict(RULE, property="position_unchanged")]),
        ]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self._run(bad, [])
        self.call.assert_not_called()
        self.assertEqual(self.rows, [])

    def test_missing_preconditions(self) -> None:
        """丢失目标、歧义、缺失授权空白区域时停止后续动作。"""
        for xml in (
            CLOSED,
            TREE.format(PANEL * 2),
            OPEN.replace('id="shade"', 'id="other"'),
            OPEN.replace('id="list"', 'id="other"'),
        ):
            result = self._run(dict(REQUEST, steps=[STEPS[2], STEPS[0]]), [xml])
            self.assertEqual(result["result"], "inconclusive")
        self.assertTrue(all(c.args[0] == "device_ui_tree" for c in self.call.call_args_list))

    def test_page_switch(self) -> None:
        """页面跳转、空树和等待超时不得记为弹层已消失。"""
        with patch("sa.vac.VaCAndroid.WAIT_SECONDS", 0):
            for xml in [CLOSED.replace('id="list"', 'id="other"'), "<hierarchy></hierarchy>"]:
                result = self._run(dict(REQUEST, steps=STEPS[2:]), [OPEN, "", xml])
                self.assertEqual(result["result"], "inconclusive")
            result = self._run(dict(REQUEST, steps=STEPS[1:]), [CLOSED])
            self.assertEqual(result["result"], "inconclusive")
        self.assertEqual(sum(c.args[0] == "device_action" for c in self.call.call_args_list), 2)

    def test_mixed_steps(self) -> None:
        """高级行为可和基础行为混排，位置仅在显式请求时比较。"""
        steps = [
            dict(action="find_element", target="item"),
            dict(action="read_position", target="item"),
            dict(action="open_dialog", target="dialog"),
            dict(action="check_visibility", target="buttons"),
            dict(action="swipe_down", target="dialog"),
        ]
        position = dict(target="item", property="position_unchanged", expected=True)
        request = dict(steps=steps, expect=[RULE, position, RULE])
        result = self._run(request, [CLOSED, CLOSED, CLOSED, "", OPEN, OPEN, OPEN, "", CLOSED, CLOSED])
        self.assertEqual(result["result"], "pass")
        self.assertEqual(self.call.call_args_list[-3].args[1], dict(action="swipe", coordinates=[200, 220, 200, 699]))
        changed = CLOSED.replace("[0,0][80,60]", "[0,30][80,90]")
        result = self._run(request, [CLOSED, CLOSED, CLOSED, "", OPEN, OPEN, OPEN, "", changed, changed])
        self.assertEqual(result["result"], "fail")

    def test_back_and_return(self) -> None:
        """返回前检查前台和键盘，进入详情后才可返回列表。"""
        for action in ["press_back", "back"]:
            step = {"action": action} if action == "back" else dict(action=action, target="dialog")
            request = dict(REQUEST, steps=[step])
            self.assertEqual(self._run(request, [OPEN, False])["result"], "inconclusive")
            self.assertEqual(self._run(request, [OPEN, True, "", CLOSED, CLOSED])["result"], "pass")
        request = dict(REQUEST, steps=[dict(action="open_item_and_return", target="item")])
        result = self._run(request, [CLOSED, "", DETAIL, True, "", CLOSED, CLOSED, CLOSED])
        self.assertEqual(result["result"], "pass")

    def test_raw_gestures(self) -> None:
        """坐标手势只在显式允许的区域内按序执行一次。"""
        steps = [dict(action="tap", coordinates=[0, 0]), dict(action="swipe", coordinates=[1, 1, 10, 50])]
        self.assertEqual(
            self._run(dict(REQUEST, steps=steps), [CLOSED, "", CLOSED, "", CLOSED, CLOSED])["result"], "pass"
        )
        self.assertEqual([c.args[1] for c in self.call.call_args_list if c.args[0] == "device_action"], steps)

    def test_scoped_schema(self) -> None:
        """只读授权无法激活手势，Skill 缺少 VaC 时不能启动真实测试。"""
        with self.assertRaises(ValueError):
            check_bindings(self.config, ["device_ui_tree"])
        self.config["actions"] = ["read_visibility"]
        check_bindings(self.config, ["device_ui_tree"])
        schema = device_schema(self.config)["properties"]
        self.assertEqual(schema["expect"]["items"]["properties"]["property"]["enum"], ["visible"])
        with self.assertRaises(ValueError):
            self._run(REQUEST, [])
        with self.assertRaisesRegex(ValueError, "缺少 VaC"):
            plan(
                [dict(id="code", role="coding_test"), dict(id="ui", role="real_test", skill="demo")],
                {"demo": dict(roles=["real_test"], tools=["device_ui_tree"])},
                freeze=True,
            )
        self.call.assert_not_called()

    def test_oracle_priority(self) -> None:
        """同名属性按目标隔离，失败优先于待定，未知与 false 区分。"""
        rules = [RULE, dict(RULE, target="buttons")]
        for observed, verdict in [(True, "fail"), (False, "inconclusive"), (None, "inconclusive")]:
            result, rows = VaCOracle.compare(rules, {("dialog", "visible"): observed})
            self.assertEqual(result, verdict)
            self.assertIsNone(rows[1]["observed"])
        request = dict(steps=[dict(action="read_visibility", target="dialog")], expect=rules)
        result = self._run(request, [OPEN, CLOSED, CLOSED])
        self.assertEqual(result["result"], "inconclusive")

    def test_storage_review(self) -> None:
        """不能用旧报告、其他验收项、损坏材料或挑选出的成功记录证明通过。"""
        reply = self._run(REQUEST, [CLOSED, "", OPEN, OPEN, "", CLOSED, CLOSED])
        entry = dict(criterion_id="AC-2", references=[reply["report_id"]])
        output = dict(result="pass", evidence=[entry])
        criteria = {"AC-1", "AC-2"}
        review_reports(self.rows, output, criteria)
        for rows in [
            [],
            self.rows[1:],
            self.rows[:-2] + self.rows[-1:],
            [dict(self.rows[0], content=b"{}")] + self.rows[1:],
        ]:
            with self.assertRaises(ValueError):
                review_reports(rows, output, criteria)
        with self.assertRaises(ValueError):
            review_reports(self.rows, dict(output, evidence=[dict(entry, criterion_id="AC-1")]), criteria)
        failed = self._run(REQUEST, [CLOSED, "", OPEN, OPEN, "", OPEN, OPEN], "AC-1")
        with self.assertRaisesRegex(ValueError, "全部"):
            review_reports(self.rows, output, criteria)
        fail_entry = dict(criterion_id="AC-1", references=[failed["report_id"]])
        review_reports(self.rows, dict(result="fail", evidence=[entry, fail_entry]), criteria)

    def test_raw_evidence(self) -> None:
        """普通设备回执单独无法通过真实测试，其他角色不能借用 VaC。"""
        output = dict(
            result="pass",
            description="真实测试",
            artifacts=[],
            summary="关闭",
            uncovered=[],
            uncertainty=None,
            evidence=[dict(criterion_id="AC-2", expected="关闭", observed="关闭", references=["id"])],
        )
        for tool, role in [("device_ui_tree", "real_test"), ("vac_device", "custom"), ("vac_device", "coding_test")]:
            with self.assertRaises(ValueError):
                validate(output, {"AC-2"}, {"id": dict(tool=tool, success=True)}, role)

    def test_cancel_before_tap(self) -> None:
        """读取后收到中止信号，不发送手势或补报通过。"""
        self.active.side_effect = [None, None, None, ValueError("已中止")]
        with self.assertRaisesRegex(ValueError, "已中止"):
            self._run(REQUEST, [CLOSED])
        self.call.assert_called_once_with("device_ui_tree", {})
        self.assertEqual([r["kind"] for r in self.rows], ["vac_request", "vac_source"])

    def test_adb_commands(self) -> None:
        """核对真实 ADB 命令的设备绑定与键盘检查，无需连接设备。"""
        device = Device("dedicated")
        with patch("sa.verification.tools.subprocess.run") as run:
            run.return_value.stdout = b"mCurFocusedWindow=Window{a u0 reader/.Main}\nmInputShown=false"
            self.assertTrue(device.call("vac_back_ready", {"package": "reader"}))
            run.return_value.stdout = b"mCurFocusedWindow=Window{a u0 reader/.Main}\nmInputShown=true"
            self.assertFalse(device.call("vac_back_ready", {"package": "reader"}))
            run.return_value.stdout = b""
            device.call("device_action", dict(action="tap", coordinates=[42, 50]))
            self.assertEqual(run.call_args.args[0], ["adb", "-s", "dedicated", "shell", "input", "tap", "42", "50"])

    def test_other_driver(self) -> None:
        """换用非界面行为和属性，断言读取去重且调用状态不共享。"""
        driver = Mock()
        driver.actions = {"prepare": Mock(side_effect=lambda step, state: state.update(ready=True))}
        driver.readers = {"available": Mock(side_effect=lambda source, target, state: state["ready"])}
        rule = dict(target="service", property="available", expected=True)
        request = dict(steps=[dict(action="prepare")], expect=[rule, rule])
        for _ in range(2):
            reply = run_check(request, driver, VaCEvidenceManager("AC-1", self._write))
            self.assertEqual(reply["result"], "pass")
        self.assertEqual(driver.capture.call_count, 2)
        self.assertEqual(driver.readers["available"].call_count, 2)
        first, second = driver.actions["prepare"].call_args_list
        self.assertIsNot(first.args[1], second.args[1])
        self.assertNotIn("expected", driver.readers["available"].call_args.args[2])

    def test_reject_storage_failure(self) -> None:
        """报告未保存时不得把已执行的检查回报为通过。"""
        self.call.side_effect = [CLOSED, CLOSED, CLOSED]
        evidence = VaCEvidenceManager("AC-1", self._write)
        driver = AndroidDriver(CONFIG, self.call, self.active, evidence)
        evidence.finish = Mock(side_effect=ValueError("保存失败"))
        with self.assertRaisesRegex(ValueError, "保存失败"):
            run_check(dict(REQUEST, steps=[dict(action="read_visibility", target="dialog")]), driver, evidence)
        with self.assertRaisesRegex(ValueError, "未完成"):
            review_reports(self.rows, dict(result="pass"), {"AC-1"})
