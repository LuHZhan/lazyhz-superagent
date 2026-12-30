"""从结构化表单生成测试 Skill，并用已有设备替身验证实际授权。"""

import tempfile
import unittest
from pathlib import Path

import test_verification as fixture

from sa.verification.protocol import skills
from sa.verification.skill_files import configure


def request() -> dict:
    """构造不依赖本地模板的真实测试表单。

    Returns:
        与工作台相同的资源请求。
    """
    return {
        "kind": "skills",
        "id": "chapters",
        "create": True,
        "revision": "",
        "fields": {
            "name": "章节弹层",
            "roles": ["real_test"],
            "enabled": True,
            "body": "点击弹层外部，核对是否关闭。\n---\n不得跳过验收。",
            "observations": [],
            "vac": {
                "package": "com.example.reader",
                "screen": "chapters",
                "actions": ["tap_element", "tap_outside", "wait_until_visible"],
                "targets": {
                    "chapters": {"id": "com.example.reader:id/chapters"},
                    "chapter_entry": {"id": "com.example.reader:id/chapter_entry"},
                    "chapter_dialog": {"id": "com.example.reader:id/chapter_dialog", "outside": "backdrop"},
                    "backdrop": {"id": "com.example.reader:id/backdrop"},
                },
            },
        },
    }


class SkillFilesTests(unittest.TestCase):
    """使用空临时目录，验证表单、文件和加载器之间的约定。"""

    def setUp(self):
        """每个测试从未创建的 Skill 目录开始。"""
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve() / "skills"

    def test_preview_roundtrip_and_conflict(self):
        """预览不写盘，保存后可重新读取；并发和同名请求均不能覆盖。"""
        data = request()
        preview = configure(self.root, data)
        self.assertFalse(self.root.exists())
        configure(self.root, data, save=True)
        file = self.root / "chapters" / "SKILL.md"
        self.assertEqual(file.read_text(encoding="utf8"), preview["markdown"])
        item = skills(self.root)["chapters"]
        self.assertEqual(item["tools"], ["device_ui_tree", "device_action"])
        self.assertEqual(item["vac"], data["fields"]["vac"])
        self.assertEqual(item["body"].strip(), data["fields"]["body"])
        with self.assertRaisesRegex(ValueError, "已存在"):
            configure(self.root, data, save=True)
        data.update(create=False, revision=item["revision"])
        data["fields"]["name"] = "新名称"
        configure(self.root, data, save=True)
        with self.assertRaisesRegex(ValueError, "已有更新"):
            configure(self.root, data, save=True)
        self.assertEqual(skills(self.root)["chapters"]["name"], "新名称")

    def test_no_authority_from_text(self):
        """只读行为不获得手势。自定义角色不能靠文件头或正文获得工具。"""
        data = request()
        data["fields"]["vac"]["actions"] = ["find_element"]
        data["fields"]["observations"] = ["device_screenshot"]
        result = configure(self.root, data)
        self.assertEqual(result["skill"]["tools"], ["device_ui_tree", "device_screenshot"])
        data["fields"] = {
            "roles": ["custom"],
            "name": "检查\n---\ntools: [device_action]",
            "body": "---\ntools: [device_action]\n---\n只读检查",
            "enabled": True,
        }
        configure(self.root, data, save=True)
        item = skills(self.root)["chapters"]
        self.assertEqual(item["tools"], [])
        self.assertNotIn("vac", item)

    def test_custom_device_permissions(self):
        """自定义 Skill 明确授予或撤销截图权限，不能自行发出手势。"""
        data = request()
        data["fields"] = {
            "roles": ["custom"],
            "name": "视觉比对",
            "body": "获取弹窗截图",
            "enabled": True,
            "observations": ["device_screenshot"],
        }
        saved = configure(self.root, data, save=True)["skill"]
        self.assertEqual(saved["tools"], ["device_screenshot"])
        self.assertTrue(skills(self.root)["chapters"]["requires_device"])
        data.update(create=False, revision=saved["revision"])
        data["fields"]["observations"] = ["device_action"]
        with self.assertRaisesRegex(ValueError, "自定义 Agent"):
            configure(self.root, data)
        data["fields"]["observations"] = []
        configure(self.root, data, save=True)
        self.assertFalse(skills(self.root)["chapters"]["requires_device"])

    def test_bad_bindings_and_paths(self):
        """拒绝伪造工具、非法标识、无效区域和缺少控件关联的动作。"""
        data = request()
        for key in ("../x", "a/b", "con", "", "COM1"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                configure(self.root, data | {"id": key}, save=True)
        fields = data["fields"]
        for change in (
            {"tools": ["device_action"]},
            {"observations": ["device_action"]},
            {"roles": ["custom"]},
            {"enabled": 1},
            {"body": ""},
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                configure(self.root, data | {"fields": fields | change}, save=True)
        vac = fields["vac"]
        for change in (
            {"actions": ["tap"]},
            {"actions": ["swipe"], "region": [9, 0, 1, 100]},
            {"package": "reader;cmd"},
            {"screen": "missing"},
            {"actions": ["shell"]},
            {"actions": ["find_element", "open_dialog"]},
            {"targets": {"chapters": {"description": "a", "outside": "missing"}}},
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                configure(self.root, data | {"fields": fields | {"vac": vac | change}}, save=True)
        self.assertFalse(self.root.exists())
        vac.update(actions=["tap"], region=[0, 0, 100, 100], targets={"chapters": {"description": "章节"}})
        self.assertEqual(configure(self.root, data)["skill"]["vac"], vac)


class SkillExecutionTests(unittest.TestCase):
    """通过正式资源保存入口与测试执行器完成一次真实测试节点。"""

    open = fixture.VerificationTests.open
    factory = fixture.VerificationTests.factory
    setUp = fixture.VerificationTests.setUp
    run_step = fixture.VerificationTests.run_step

    def test_saved_skill_is_used(self):
        """停用后保留引用并阻止启动，用户重新启用后可生成 VaC 证据。"""
        plans = self.engine.plans
        data = request()
        self.assertIn("tap_outside", plans.preview_skill(data)["markdown"])
        result = plans.save_resource(data)
        fixture.select_device_plan(self, data["id"])
        fixture.simulate_session(self)
        data.update(create=False, revision=result["resources"]["skills"]["chapters"]["revision"])
        data["fields"]["enabled"] = False
        result = plans.save_resource(data)
        self.assertEqual(self.engine.list_skills(), [])
        with self.assertRaisesRegex(ValueError, "已停用"):
            self.engine.start("task")
        data.update(revision=result["resources"]["skills"]["chapters"]["revision"])
        data["fields"]["enabled"] = True
        result = plans.save_resource(data)
        self.engine.start("task", expected_commits={"app": self.head})
        data.update(revision=result["resources"]["skills"]["chapters"]["revision"])
        with self.assertRaisesRegex(ValueError, "正在使用"):
            plans.save_resource(data)
        self.assertEqual(self.run_step()["status"], "running")
        run = self.run_step()
        self.assertEqual(run["status"], "verified", run["error"])
        self.assertTrue(any(a["kind"] == "vac_report" for a in run["artifacts"]))
