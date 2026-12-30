"""验收原文、能力索引与受限读取的回归。"""

import json
import re
import unittest

from sa.verification.criteria import CriteriaDraft
from sa.verification.protocol import encode
from sa.verification.vac_rules import BUILTIN_ACTIONS, CAPABILITIES, read_capability

CRITERIA = ["全局分割线粗细与 Figma 对应设计一致", "点击外部关闭弹层"]
NOTES = [
    {"index": 1, "methods": ["human"], "gap": "无法测量线宽"},
    {"index": 2, "methods": ["vac"], "gap": ""},
]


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
        """不能绕过能力索引或在知道能力边界后放宽验收。"""
        draft = CriteriaDraft()
        with self.assertRaisesRegex(ValueError, "索引"):
            draft.annotated_items(encode(NOTES))
        draft.call({}, "prepare_criteria", {"criteria": CRITERIA}, "first")
        with self.assertRaisesRegex(ValueError, "改写|修改"):
            draft.call({}, "prepare_criteria", {"criteria": ["分割线可见", CRITERIA[1]]}, "second")
        with self.assertRaisesRegex(ValueError, "只能提交"):
            draft.call({}, "device_screenshot", {}, "third")
        for replacement in [
            {"index": 2},
            {"description": "分割线可见"},
            {"methods": ["pixel"]},
            {"methods": ["vac"]},
            {"gap": ""},
            {"methods": []},
            {"index": True},
        ]:
            with self.subTest(replacement=replacement), self.assertRaises(ValueError):
                draft.annotated_items(encode([NOTES[0] | replacement, NOTES[1]]))
        with self.assertRaisesRegex(ValueError, "逐项"):
            draft.annotated_items(encode(NOTES[1:]))
        annotated = draft.annotated_items(encode(NOTES[::-1]))
        self.assertEqual([row["description"] for row in annotated], CRITERIA)
        self.assertEqual(annotated[0]["guidance"]["gap"], "无法测量线宽")
