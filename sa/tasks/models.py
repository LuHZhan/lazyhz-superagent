"""记录一次任务领取时固定的运行身份和输入。"""

from __future__ import annotations

from dataclasses import dataclass

from ..db.task_views import TaskView
from ..sources.trigger import Trigger


@dataclass(frozen=True)
class Run:
    """同一尝试的任务视图可随权限解析刷新，运行编号与原始事件保持不变。"""

    id: str
    task: TaskView
    event: Trigger
    text: str
