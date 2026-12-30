"""验证无项目提示的通用定位、单次触发和独立观测。"""

import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock, patch

from sa.db.store import Store
from sa.execution.source_search import allowed_source, explore_source, snapshot_source
from sa.vac.VaCAndroid import AndroidDriver
from sa.vac.VaCDriver import PreconditionNotMet
from sa.vac.VaCEvidenceManager import VaCEvidenceManager
from sa.vac.VaCPage import Page
from sa.vac.VaCRuntime import run_check
from sa.verification.tools import Device
from sa.verification.vac_review import _decision
from sa.verification.vac_targets import bind_targets

PAGE = (
    '<hierarchy><node package="demo" resource-id="root" bounds="[0,0][400,800]">'
    '<node package="demo" content-desc="入口" bounds="[10,10][100,60]" clickable="true" enabled="true"/>'
    "{}</node></hierarchy>"
)
OPEN = (
    '<node package="demo" content-desc="当前 节点 一" selected="true" bounds="[0,80][120,160]"/>'
    '<node package="demo" resource-id="sheet" bounds="[0,450][400,800]">'
    '<node package="demo" text="一" bounds="[0,470][40,540]"/></node>'
)


class ReviewTests(unittest.TestCase):
    """脚本只给动态定位器与通用工具，不预先指定节点身份。"""

    def test_replay_store(self) -> None:
        """复跑独占只读库，不得建立空库、修改业务数据或触发恢复。"""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            with self.assertRaisesRegex(ValueError, "任务库"):
                Store(path, read_only=True)
            with closing(Store(path)) as writable:
                writable.set_router_thinking(False)
            with patch("sa.db.store.recover_steps") as recover, closing(Store(path, read_only=True)) as source:
                self.assertFalse(source.router_thinking_enabled())
                with self.assertRaises(sqlite3.OperationalError):
                    source.set_router_thinking(True)
                recover.assert_not_called()

    def verify(self, markup: str) -> dict:
        """运行完整预检、采集、断言和报告路径，保留实际操作次数。"""
        targets = {
            "page": {"id": "root"},
            "entry": {"description": "入口"},
            "panel": {"id": "sheet"},
            "current": {"description_prefix": "当前 节点", "compare_to": "panel"},
        }
        config = bind_targets("demo", "page", targets)
        closed, opened = PAGE.format(""), PAGE.format(markup)
        call = Mock(side_effect=[closed, closed, "", opened, opened])
        evidence = VaCEvidenceManager("AC-1", lambda kind, data, key: key or kind)
        driver = AndroidDriver(config, call, lambda: None, evidence)
        program = {
            "steps": [{"target": "panel", "action": "read_visibility"}, {"target": "entry", "action": "tap_element"}],
            "expect": [
                {"target": target, "property": prop, "expected": True}
                for target, prop in (
                    ("current", "selected"),
                    ("panel", "appeared"),
                    ("panel", "lower_half"),
                    ("current", "same_label"),
                )
            ],
        }
        with patch("sa.vac.VaCAndroid.POLL_SECONDS", 0):
            report = run_check(program, driver, evidence)
        self.assertEqual(
            [c.args[1] for c in call.call_args_list if c.args[0] == "device_action"],
            [{"action": "tap", "coordinates": [55, 35]}],
        )
        return report

    def test_observation(self) -> None:
        """下方详情、当前节点、选中态分别取证。"""
        self.assertEqual(self.verify(OPEN)["result"], "pass")
        self.assertEqual(self.verify(OPEN.replace('selected="true"', 'selected="false"'))["result"], "fail")
        self.assertEqual(self.verify(OPEN.replace("[0,450][400,800]", "[0,50][400,300]"))["result"], "fail")
        self.assertEqual(self.verify(OPEN.replace('text="一"', 'text="二"'))["result"], "inconclusive")
        duplicate = OPEN.replace('text="一"', 'text="一" bounds="[0,540][40,600]"/><node package="demo" text="一"')
        self.assertEqual(self.verify(duplicate)["result"], "inconclusive")
        self.assertEqual(self.verify(OPEN + OPEN)["result"], "inconclusive")

    def test_cold_start_wait(self) -> None:
        """慢加载允许等待，超过窗口只保留待定，不能代替用户再次点击。"""
        config = bind_targets("demo", "page", {"page": {"id": "root"}, "panel": {"id": "sheet"}})
        closed, opened = PAGE.format(""), PAGE.format(OPEN)
        call = Mock(side_effect=[closed, closed, opened, closed])
        evidence = VaCEvidenceManager("AC-1", lambda kind, data, key: key or kind)
        driver = AndroidDriver(config, call, lambda: None, evidence)
        wait = driver.actions["wait_until_visible"]
        step = {"action": "wait_until_visible", "target": "panel"}
        with patch("sa.vac.VaCAndroid.time") as clock:
            clock.monotonic.side_effect = [0, 8, 19, 40, 71]
            self.assertEqual(wait(step, {}), {"visible": True})
            with self.assertRaisesRegex(PreconditionNotMet, "未确认 panel 可见"):
                wait(step, {})
        self.assertEqual(call.call_count, 4)
        self.assertTrue(all(item.args[0] == "device_ui_tree" for item in call.call_args_list))

    def test_first_tap_readiness(self) -> None:
        """冷启动先看到启动页时，只等首个目标，不添加程序步骤或重试点击。"""
        config = bind_targets("demo", "page", {"page": {"id": "root"}, "entry": {"description": "入口"}})
        ready = PAGE.format("")
        loading = ready.replace("入口", "loading")
        call = Mock(side_effect=[loading, loading, ready, "", loading])
        evidence = VaCEvidenceManager("AC-1", lambda kind, data, key: key or kind)
        driver = AndroidDriver(config, call, lambda: None, evidence)
        step = {"action": "tap_element", "target": "entry"}
        with patch("sa.vac.VaCAndroid.POLL_SECONDS", 0):
            driver.actions["tap_element"](step, {})
            with self.assertRaisesRegex(PreconditionNotMet, "未找到 entry"):
                driver.actions["tap_element"](step, {})
        self.assertEqual(
            [c.args[0] for c in call.call_args_list],
            [
                "device_ui_tree",
                "device_ui_tree",
                "device_ui_tree",
                "device_action",
                "device_ui_tree",
            ],
        )

    def test_initial_target_timeout(self) -> None:
        """首个控件缺失时不能点击，超时后保留待定。"""
        config = bind_targets("demo", "page", {"page": {"id": "root"}, "entry": {"description": "缺失"}})
        call = Mock(return_value=PAGE.format(""))
        evidence = VaCEvidenceManager("AC-1", lambda kind, data, key: key or kind)
        driver = AndroidDriver(config, call, lambda: None, evidence)
        program = {
            "steps": [{"action": "tap_element", "target": "entry"}],
            "expect": [{"target": "entry", "property": "visible", "expected": True}],
        }
        with patch("sa.vac.VaCAndroid.VISIBLE_WAIT_SECONDS", 0):
            self.assertEqual(run_check(program, driver, evidence)["result"], "inconclusive")
        call.assert_called_once_with("device_ui_tree", {})

    def test_navigation_baseline(self) -> None:
        """正式触发前须在当前场景重新观察，不能把导航造成的变化算作产品响应。"""
        targets = {"page": {"id": "root"}, "entry": {"description": "入口"}, "panel": {"id": "sheet"}}
        config = bind_targets("demo", "page", targets)
        read = {"action": "read_visibility", "target": "panel"}
        tap = {"action": "tap_element", "target": "entry"}
        rule = {"target": "panel", "property": "appeared", "expected": True}
        closed, opened = PAGE.format(""), PAGE.format(OPEN)
        for baseline, verdict in ((closed, "pass"), (opened, "fail")):
            call = Mock(side_effect=[closed, closed, "", baseline, baseline, "", opened, opened])
            evidence = VaCEvidenceManager("AC-1", lambda kind, data, key: key or kind)
            driver = AndroidDriver(config, call, lambda: None, evidence)
            for sequence in ([read, tap, tap], [tap, tap, read], [tap]):
                with self.assertRaisesRegex(ValueError, "一次触发"):
                    driver.require_rule(rule, sequence)
            call.assert_not_called()
            with patch("sa.vac.VaCAndroid.POLL_SECONDS", 0):
                report = run_check({"steps": [read, tap, read, tap], "expect": [rule]}, driver, evidence)
            self.assertEqual(report["result"], verdict)

    def test_tree_scope(self) -> None:
        """层级观察能区分平行布局和真实祖先，隐藏密码和跨包控件。"""
        body = (
            '<node package="demo" resource-id="background" bounds="[0,0][400,800]"/>'
            '<node package="demo"><node package="demo" text="正文"/></node>'
            '<node package="demo" password="true" text="不要显示"/>'
            '<node package="system" text="系统控件"/>'
        )
        config = bind_targets(
            "demo",
            "page",
            {"page": {"id": "root"}, "layer": {"id": "background"}, "item": {"text": "正文", "container": "layer"}},
        )
        view = Page(PAGE.format(body), config)
        self.assertEqual(
            view.describe_nodes(3), {"total": 4, "nodes": [{"index": 3, "parent_index": 0, "text": "正文"}]}
        )
        self.assertFalse(view.visible("item"))

    def test_nested_labels(self) -> None:
        """只接受包含同名后代的唯一容器，排除自身、跨包和多处命中。"""
        targets = {
            "page": {"id": "root"},
            "panel": {"description": "项目", "has": "tab"},
            "tab": {"description": "项目"},
        }
        config = bind_targets("demo", "page", targets)
        tab = '<node package="demo" content-desc="项目" bounds="[0,400][70,460]"/>'
        panel = '<node package="demo" content-desc="项目" bounds="[0,400][400,800]">' + tab + "</node>"
        self.assertEqual(Page(PAGE.format(panel), config).find("panel").get("bounds"), "[0,400][400,800]")
        self.assertFalse(Page(PAGE.format(tab), config).visible("panel"))
        self.assertFalse(Page(PAGE.format(panel.replace(tab, tab.replace("demo", "other"))), config).visible("panel"))
        self.assertIsNone(Page(PAGE.format(panel + panel), config).visible("panel"))
        with self.assertRaises(ValueError):
            bind_targets("demo", "page", targets | {"tab": {"description": "项目", "has": "panel"}})

    def test_review_contract(self) -> None:
        """拒绝修改代码或采用上一版摘要的审查消息。"""
        decision = {"digest": "a", "decision": "execute", "reason": "逐项覆盖"}
        for invalid in [decision | {"digest": "b"}, decision | {"program": {}}, decision | {"decision": "pass"}]:
            with self.assertRaises(ValueError):
                _decision(invalid, "a", ("execute",))

    def test_source_scope(self) -> None:
        """目录探索、全文查找与直接读取均限定在授权普通源码内。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "Node.tsx").write_text("first\nsecond", encoding="utf8")
            (root / ".env").write_text("hidden", encoding="utf8")
            self.assertEqual(explore_source(root, "node", 0, "")["files"], ["Node.tsx"])
            self.assertEqual(explore_source(root, "", 1, "Node.tsx")["lines"], ["2 second"])
            for path in (".env", "../test.tsx", ".git/x.md", "keys/credentials.json", "C:/test.ts", "foo\\a.ts"):
                self.assertFalse(allowed_source(path))

    def test_idle_fallback(self) -> None:
        """仅在已核验的动态窗口等待失败时切换采集方式，不重放点击。"""
        device = Device("emulator")
        device.verify = Mock()
        with (
            patch("sa.verification.tools.subprocess.run") as run,
            patch("sa.verification.tools.capture_hierarchy", return_value=PAGE.format("").encode()) as capture,
        ):
            run.return_value.stdout = b"ERROR: could not get idle state."
            for _ in range(2):
                self.assertEqual(device.call("device_ui_tree", {}), PAGE.format(""))
            self.assertEqual(run.call_count, 1)
            self.assertEqual(capture.call_count, 2)

    def test_read_only_snapshot(self) -> None:
        """分离每个受测版本的临时盘副本，隐藏凭据与未授权目录。"""
        with tempfile.TemporaryDirectory() as tmp, patch("tempfile.gettempdir", return_value=tmp):
            root = Path(tmp) / "source"
            root.mkdir()
            (root / ".env").write_text("hidden", encoding="utf8")
            source = root / "app.tsx"
            source.write_text("versionOne", encoding="utf8")
            frozen = snapshot_source(root, "first")
            self.assertFalse((frozen / ".env").exists())
            source.write_text("versionTwo", encoding="utf8")
            self.assertEqual((snapshot_source(root, "first") / "app.tsx").read_text(), "versionOne")
            self.assertEqual((snapshot_source(root, "next") / "app.tsx").read_text(), "versionTwo")
