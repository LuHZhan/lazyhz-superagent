"""在同一轮 Codex 会话中先保留需求原文，再按编号标注可用的验证方式。"""

import json

from ..workers.runtime import WorkerInput
from ..workers.tools import ToolDefinition
from .protocol import CriterionDraft, check, nonempty, validate_guidance
from .tools import definition
from .vac_rules import read_capability


class CriteriaDraft:
    """每次生成使用独立实例，原文仅在本次请求中暂存，用户保存后才写入任务。"""

    def __init__(self) -> None:
        self.descriptions: tuple[str, ...] = ()

    def definitions(self, task: WorkerInput) -> list[ToolDefinition]:
        """仅开放暂存验收原文和读取平台索引的入口。

        Args:
            task: 绑定该次验收建议的独立输入。

        Returns:
            供模型提交完整验收清单的单个工具定义。
        """
        return [
            definition(
                "prepare_criteria",
                "一次提交全部验收条件，取得序号和 VaC 能力索引",
                criteria={
                    "type": "array",
                    "minItems": 2,
                    "maxItems": 5,
                    "items": {"type": "string", "minLength": 1, "maxLength": 2000},
                },
            )
        ]

    def call(self, task: WorkerInput, name: str, arguments: dict[str, object], call_id: str) -> dict[str, object]:
        """首次调用固定原文，重复读取须保持相同内容与顺序。

        Args:
            task: 已由 Worker 核对身份的任务。
            name: 工具名。
            arguments: 仅允许传入按需求提炼的验收条件。
            call_id: 当前工具调用编号。

        Returns:
            本轮临时序号、验收原文和内置能力索引。

        Raises:
            ValueError: 工具参数无效或尝试改写原文。
        """
        check(
            name == "prepare_criteria" and isinstance(arguments, dict) and set(arguments) == {"criteria"},
            "生成草稿只能提交验收条件",
        )
        items = arguments["criteria"]
        check(
            isinstance(items, list)
            and 2 <= len(items) <= 5
            and all(nonempty(text) and len(text) <= 2000 for text in items),
            "请提交 2–5 条有效验收条件",
        )
        descriptions = tuple(text.strip() for text in items)
        check(len(set(descriptions)) == len(descriptions), "验收条件不能重复")
        check(not self.descriptions or self.descriptions == descriptions, "标注阶段不能修改验收原文")
        self.descriptions = descriptions
        return {
            "criteria": [{"index": i, "description": text} for i, text in enumerate(descriptions, 1)],
            "vac_index": read_capability("index"),
        }

    def annotated_items(self, text: str) -> list[CriterionDraft]:
        """按临时序号合并标注，原文和顺序只取自读取索引前的提交。

        Args:
            text: Codex 最终返回的标注数组。

        Returns:
            供用户编辑与确认的验收草稿。

        Raises:
            ValueError: 未读取索引、漏项、重复、包含原文或标注格式不正确。
        """
        check(self.descriptions, "未提交验收原文或读取 VaC 能力索引")
        try:
            items = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValueError("验收标注不是有效的 JSON 数组") from exc
        check(isinstance(items, list) and len(items) == len(self.descriptions), "请逐项标注全部验收条件")
        guidance = {}
        for item in items:
            check(isinstance(item, dict) and set(item) == {"index", "methods", "gap"}, "只接受序号、验证方式和能力缺口")
            index = item["index"]
            check(type(index) is int and 1 <= index <= len(items) and index not in guidance, "验收标注序号无效或重复")
            guidance[index] = validate_guidance({"methods": item["methods"], "gap": item["gap"]})
        return [
            {"description": description, "guidance": guidance[i]} for i, description in enumerate(self.descriptions, 1)
        ]
