"""业务只依赖这些可关闭的观察接口，Trace 实现缺失也不影响任务。"""

from pathlib import Path
from typing import Any


def safe_emit(observer: Any, kind: str, **fields: Any) -> None:
    """观察者是旁路；注入的实现出错也不能改变调用方的业务结果。"""
    try:
        if observer is not None:
            observer.emit(kind, **fields)
    except Exception:
        pass


class NoTrace:
    """不读取历史、不创建目录；向页面明确报告关闭或不可用。"""

    def __init__(self, *, unavailable: bool = False):
        self.enabled = False
        self.unavailable = unavailable

    def emit(self, kind: str, **fields: Any) -> None:
        pass

    def health(self) -> dict:
        return {
            "enabled": False, "state": "unavailable" if self.unavailable else "disabled",
            "captureId": None, "accepted": 0, "persisted": 0, "dropped": 0,
            "truncated": 0, "redacted": 0, "pending": 0,
            "lastError": "trace_unavailable" if self.unavailable else None,
            "coverage": "observed_only", "counterScope": "current_process",
        }

    def query(self, task_id: str, after: int = 0, limit: int = 200,
              related_task_ids: list[str] | None = None) -> dict:
        return {"events": [], "cursor": after, "hasMore": False, "health": self.health()}

    def flush(self, timeout: float = 1.0) -> bool:
        return True

    def close(self) -> None:
        pass

    def assets_path(self) -> Path | None:
        return None


def create_trace(directory: Path, enabled: bool = True, **options: Any):
    """运行时才载入独立模块；关闭采集时连实现模块都不需要存在。"""
    if not enabled:
        return NoTrace()
    try:
        from sa_trace import TraceRecorder
        return TraceRecorder(directory, enabled=True, **options)
    except Exception:
        return NoTrace(unavailable=True)
