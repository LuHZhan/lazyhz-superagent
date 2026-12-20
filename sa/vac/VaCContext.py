"""VaC 单次请求的隐式上下文。"""

from dataclasses import dataclass, field


@dataclass
class VaCContext:
    """单次调用内的临时结果与步骤索引，不跨请求共享。"""

    state: dict = field(default_factory=dict)
    history: list[dict] = field(default_factory=list)
