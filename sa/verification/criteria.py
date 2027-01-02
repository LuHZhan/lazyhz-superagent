"""仅提炼验收目标。测试方法和工具选择留给测试设计阶段。"""

import json

from ..workers.runtime import WorkerInput
from ..workers.tools import ToolDefinition
from .protocol import CriterionDraft, check, nonempty
from .tools import definition

MAX_ITEMS = 5


class CriteriaDraft:
    """以首次提交为准，禁止在同一次会话中偷换要求。"""

    def __init__(self) -> None:
        self.descriptions: tuple[str, ...] | None = None

    def definitions(self, task: WorkerInput) -> list[ToolDefinition]:
        """仅允许提交自然语言验收条件。"""
        return [
            definition(
                "prepare_criteria",
                "提交全部验收要求，取得暂存数量",
                criteria={
                    "type": "array",
                    "maxItems": MAX_ITEMS,
                    "items": {"type": "string", "minLength": 1, "maxLength": 2000},
                },
            )
        ]

    def call(self, task: WorkerInput, name: str, arguments: dict[str, object], call_id: str) -> dict[str, object]:
        """固定原文，草稿可以为空，正式确认仍须有验收项。"""
        check(
            name == "prepare_criteria" and isinstance(arguments, dict) and set(arguments) == {"criteria"},
            "生成草稿只能提交验收条件",
        )
        items = arguments["criteria"]
        check(
            isinstance(items, list) and len(items) <= MAX_ITEMS and all(nonempty(t) and len(t) <= 2000 for t in items),
            "最多提交五条非空验收要求，每条不超过 2000 字",
        )
        texts = tuple(t.strip() for t in items)
        check(len(texts) == len(set(texts)), "验收条件不能重复")
        check(self.descriptions is None or self.descriptions == texts, "不能改写已提交的验收原文")
        self.descriptions = texts
        return {"count": len(texts)}

    def items(self, text: str) -> list[CriterionDraft]:
        """校验回合结束信号，只采纳工具已接收的清单。"""
        check(self.descriptions is not None, "未提交验收条件")
        receipt = json.loads(text)
        check(
            isinstance(receipt, dict)
            and set(receipt) == {"count"}
            and type(receipt["count"]) is int
            and receipt["count"] == len(self.descriptions),
            "验收清单回执不匹配",
        )
        return [{"description": description} for description in self.descriptions]
