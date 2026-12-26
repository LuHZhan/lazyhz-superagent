"""VaC 单次请求的隐式上下文。"""

from dataclasses import dataclass, field
from typing import Any

from .VaCIR import ExecutedStep

# 驱动决定中间值的类型，例如 Android 按控件名保存位置基准。
DriverState = dict[str, Any]


@dataclass
class VaCContext:
    """仅在本次检查内共享驱动状态，按完成顺序记录步骤及其证据引用。"""

    state: DriverState = field(default_factory=dict)
    history: list[ExecutedStep] = field(default_factory=list)
