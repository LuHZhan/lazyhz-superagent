import unittest

from sa.workers.scope import allows_repository, reply_allows_repository


class RepositoryScopeTests(unittest.TestCase):
    def test_authorized_generic_repair(self):
        self.assertTrue(allows_repository(["@SA 请帮我修这张 BUG。"], "api", "backend"))

    def test_repair_instruction_can_describe_a_symptom(self):
        for instruction in [
            "请修复生成按钮一直转圈的问题",
            "帮我修一下编辑器打开页面后报错",
            "修复读档失败",
            "请修复生成接口返回 500 的问题",
            "修复读取记录后无法加载的问题",
        ]:
            with self.subTest(instruction=instruction):
                self.assertTrue(allows_repository([instruction], "api", "backend"))
        scoped = ["请修复生成按钮一直转圈的问题，只改前端"]
        self.assertFalse(allows_repository(scoped, "api", "backend"))
        self.assertTrue(allows_repository(scoped, "web", "frontend"))

    def test_narrow_scope_applies_to_all_later_general_requests(self):
        instructions = ["修这张 BUG，只改前端", "继续修复这个问题"]
        self.assertFalse(allows_repository(instructions, "api", "backend"))
        self.assertTrue(allows_repository(instructions, "web", "frontend"))
        self.assertTrue(allows_repository(["只改前端", "修这张BUG"], "web", "frontend"))
        self.assertTrue(allows_repository(["只改 `editor-web`"], "editor-web", "client"))
        self.assertFalse(allows_repository(["只改 `editor-web`"], "api", "backend"))

    def test_unknown_or_negative_language_does_not_authorize_a_write(self):
        for instruction in [
            "排查读档",
            "先别改",
            "只排查；修复？",
            "同事说：修这张 BUG",
            "修这张BUG。不过先别改后端",
            "请修这个 BUG 吗？",
            "只能改动另一个目录",
            "请修复生成按钮一直转圈的问题并提交",
            "修复只允许尝试一次后报错的问题",
            "修复前端的按钮无响应",
            "如果有测试环境可以修复读档失败",
            "修复读档失败（等我确认再动手）",
            "只排查生成按钮一直转圈的问题",
        ]:
            with self.subTest(instruction=instruction):
                self.assertFalse(allows_repository([instruction], "api", "backend"))
        self.assertFalse(allows_repository([], "api", "backend"))

    def test_factual_replies_leave_existing_scope_intact(self):
        for text in ["第八章", "没有错误日志，前端按钮无响应，后端报错", "只有 Windows 机器能复现"]:
            with self.subTest(text=text):
                self.assertTrue(reply_allows_repository(text, "api", "backend"))

    def test_replies_can_veto_writes_but_are_not_positive_instructions(self):
        text = "第八章，只改前端。"
        self.assertFalse(reply_allows_repository(text, "api", "backend"))
        self.assertTrue(reply_allows_repository(text, "web", "frontend"))
        for text in ["暂时不要动后端", "先排查", "等我确认再执行", "仓库范围还没定"]:
            with self.subTest(text=text):
                self.assertFalse(reply_allows_repository(text, "api", "backend"))
