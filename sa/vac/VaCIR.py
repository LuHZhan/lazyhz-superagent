"""首版 VaCIR 复用请求的数据结构，不引入新的指令格式。"""

from typing import TypedDict


class VaCIR(TypedDict):
    """整体验证后的有序行为与独立断言，运行时仍是普通字典。"""

    steps: list[dict]
    expect: list[dict]
