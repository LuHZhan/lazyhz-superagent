"""业务只依赖这些可关闭的观察接口，Trace 实现缺失也不影响任务。"""

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, TypedDict, Unpack

if TYPE_CHECKING:
    from sa_trace import TraceRecorder


class _TraceFields(TypedDict, total=False):
    component: str
    task_id: str | None
    run_id: str | None
    session_id: str | None
    turn_id: str | None
    item_id: str | None
    data: dict[str, object] | None
    source: str


class TraceSink(Protocol):
    """只负责接收事件。任务和后端无需依赖具体记录器。"""

    def emit(self, kind: str, **fields: Unpack[_TraceFields]) -> None:
        """接收一条观察事件。

        Args:
            kind: 事件类型。
            fields: 当前任务、会话及业务数据等关联字段。
        """
        ...


@contextmanager
def trace_isolate(operation: str) -> Iterator[None]:
    """隔离可选观察器故障，日志只记录操作名与异常类型，避免泄露事件正文。

    Args:
        operation: 固定的诊断操作名，不包含任务输入。

    Yields:
        仅用于读取和记录观察数据的范围，不得包含业务写入。
    """
    try:
        yield
    except Exception as error:
        # 第三方实现的异常类型不受 SA 控制，记录失败不得影响任务、工具或回合。
        logging.getLogger(__name__).debug("Trace 操作 %s 失败，异常类型 %s", operation, type(error).__name__)


def trace_emit_safe(observer: TraceSink | None, kind: str, **fields: Unpack[_TraceFields]) -> None:
    """向可选观察器发送事件，失败时保留业务结果。

    Args:
        observer: 已装配的观察器，未配置时跳过。
        kind: 事件类型。
        fields: 当前任务、会话及业务数据等关联字段。
    """
    if observer is None:
        return
    with trace_isolate("emit"):
        observer.emit(kind, **fields)


class TraceDisabled:
    """不读取历史、不创建目录；向页面明确报告关闭或不可用。"""

    def __init__(self, *, unavailable: bool = False) -> None:
        self.enabled = False
        self.unavailable = unavailable

    def emit(self, kind: str, **fields: Unpack[_TraceFields]) -> None:
        pass

    def health(self) -> dict[str, object]:
        return {
            "enabled": False,
            "state": "unavailable" if self.unavailable else "disabled",
            "captureId": None,
            "accepted": 0,
            "persisted": 0,
            "dropped": 0,
            "truncated": 0,
            "redacted": 0,
            "pending": 0,
            "lastError": "trace_unavailable" if self.unavailable else None,
            "coverage": "observed_only",
            "counterScope": "current_process",
        }

    def query(
        self, task_id: str, after: int = 0, limit: int = 200, related_task_ids: list[str] | None = None
    ) -> dict[str, object]:
        return {"events": [], "cursor": after, "hasMore": False, "health": self.health()}

    def flush(self, timeout: float = 1.0) -> bool:
        return True

    def close(self) -> None:
        pass

    def assets_path(self) -> Path | None:
        return None


def trace_create(directory: Path, enabled: bool = True, **options: object) -> "TraceRecorder | TraceDisabled":
    """在启用采集时才加载独立的 Trace 实现。

    Args:
        directory: 观察记录的存储目录。
        enabled: 是否允许加载和初始化记录器。
        options: 传给记录器的采集选项。

    Returns:
        可用的记录器，主动关闭或初始化失败时返回可区分两种状态的空实现。
    """
    if not enabled:
        return TraceDisabled()
    with trace_isolate("create"):
        from sa_trace import TraceRecorder

        return TraceRecorder(directory, enabled=True, **options)
    return TraceDisabled(unavailable=True)
