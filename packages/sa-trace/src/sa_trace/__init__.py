"""可选的本地执行轨迹；业务状态仍由任务模块负责。"""

from .recorder import TraceRecorder
from .resources import get_assets

__all__ = ["TraceRecorder", "get_assets"]
