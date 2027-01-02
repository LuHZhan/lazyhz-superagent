"""验收原文、能力索引与受限读取的回归。"""

import json
import re
import unittest

from sa.verification.criteria import CriteriaDraft
from sa.verification.protocol import encode
from sa.verification.vac_rules import BUILTIN_ACTIONS, CAPABILITIES, read_capability

CRITERIA = ["全局分割线粗细与 Figma 对应设计一致", "点击外部关闭弹层"]


class CapabilityTests(unittest.TestCase):
    def test_catalog(self) -> None:
        """索引、文件与驱动公开的内置能力逐个对应，示例可解析。"""
        catalog = read_capability("index")
        keys = re.findall(r"^- `(\w+)`", catalog, flags=re.MULTILINE)
        assertions = ["visible", "position_unchanged", "selected", "lower_half", "same_label", "appeared"]
        expected = BUILTIN_ACTIONS + assertions
        self.assertCountEqual(keys, expected)
        for folder, names in [("actions", BUILTIN_ACTIONS), ("assertions", assertions)]:
            self.assertCountEqual([path.stem for path in (CAPABILITIES / folder).glob("*.md")], names)
            for name in names:
                content = read_capability(name)
                self.assertIn("能力边界", content)
                example = json.loads(content.split("```json")[1].split("```")[0])
                self.assertEqual(example.get("action", example.get("property")), name)

    def test_capability_limits(self) -> None:
        """索引和单项读取都服从预设，禁止路径和未知能力。"""
        preset = {"actions": ["find_element", "tap_outside"], "targets": {"dialog": {"id": "x"}}}
        catalog = read_capability("index", preset)
        self.assertIn("find_element", catalog)
        self.assertIn("`visible`", catalog)
        for key in ["position_unchanged", "tap_outside", "tap", "../tools", "index.md", "screenshot"]:
            self.assertNotIn(f"`{key}`", catalog)
            with self.assertRaisesRegex(ValueError, "未授权"):
                read_capability(key, preset)

    def test_immutable_criteria(self) -> None:
        """不向模型透露旧能力索引，初次提交锁定原文。"""
        for rows in ([], CRITERIA[:1], CRITERIA):
            draft = CriteriaDraft()
            with self.assertRaises(ValueError):
                draft.items("{}")
            reply = draft.call({}, "prepare_criteria", {"criteria": rows}, "first")
            self.assertEqual(reply, {"count": len(rows)})
            self.assertEqual(draft.items(encode(reply)), [{"description": t} for t in rows])
            with self.assertRaises(ValueError):
                draft.call({}, "prepare_criteria", {"criteria": ["改范围"]}, "second")
            with self.assertRaises(ValueError):
                draft.items(encode({"count": True}))
        for invalid in (["x", "x"], [""], list("123456")):
            with self.assertRaises(ValueError):
                CriteriaDraft().call({}, "prepare_criteria", {"criteria": invalid}, "bad")
