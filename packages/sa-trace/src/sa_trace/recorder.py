"""独立 SQLite 记录器：业务线程不等待磁盘，缺口必须可观察。"""

import json
import queue
import sqlite3
import threading
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

from .context import attach_previews, save_preview
from .redact import sanitize

_SCHEMA = """
CREATE TABLE IF NOT EXISTS trace_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT,
    payload TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS trace_task_cursor ON trace_events(task_id, id);
"""


class TraceRecorder:
    """所有统计限当前采集进程；已有历史只表示曾观察到的部分。"""

    def __init__(self, directory: Path, enabled: bool = True, queue_capacity: int = 1024):
        self.directory = Path(directory).resolve()
        self.path = self.directory / "trace.sqlite3"
        self.enabled = bool(enabled)
        self.capture_id = uuid.uuid4().hex if enabled else None
        self._queue: queue.Queue = queue.Queue(maxsize=max(1, min(int(queue_capacity), 16_384)))
        self._lock = threading.Lock()
        self._changed = threading.Condition(self._lock)
        self._stop = threading.Event()
        self._closing = False
        self._ready = False
        self._failed = False
        self._inflight = 0
        self._counts = {name: 0 for name in ("accepted", "persisted", "dropped", "truncated", "redacted")}
        self._last_error = None
        self._thread = None
        if enabled:
            try:
                self._thread = threading.Thread(target=self._write_loop, name="sa-trace-writer", daemon=True)
                self._thread.start()
            except Exception:
                self._failed = True
                self._last_error = "writer_start_failed"
                self._thread = None

    def _error(self, reason: str, *, dropped: int = 0) -> None:
        with self._changed:
            self._last_error = reason
            self._counts["dropped"] += dropped
            self._changed.notify_all()

    def index_request(self, scope: dict, data: dict, request: dict) -> None:
        """在 Rollout 后台导入时建立预览，索引故障不影响原始事件采集。

        Args:
            scope: 归属任务和执行会话。
            data: 推理调用标识及原始序号。
            request: 已校验的本地请求。
        """
        event = {
            "taskId": scope.get("task_id"),
            "runId": scope.get("run_id"),
            "component": scope.get("component"),
            "sessionId": scope.get("session_id"),
            "turnId": scope.get("turn_id"),
            "data": data,
        }
        try:
            save_preview(self.directory, event, request)
        except (OSError, sqlite3.Error, ValueError, RecursionError):
            self._error("input_preview_write_failed")

    def assets_path(self) -> Path:
        from .resources import get_assets

        return get_assets()

    def create_rollout(self, root: Path, binary: str, *, forbidden_roots=()):
        """深入诊断的工厂属于扩展，本体只调用已存在的能力。"""
        if not self.enabled or self._failed:
            return None
        try:
            from .rollout import TraceRolloutDiagnostics

            return TraceRolloutDiagnostics(root, binary, self, forbidden_roots=forbidden_roots)
        except Exception:
            self._error("rollout_unavailable")
            return None

    def emit(
        self,
        kind: str,
        *,
        component: str = "sa",
        task_id: str | None = None,
        run_id: str | None = None,
        session_id: str | None = None,
        turn_id: str | None = None,
        item_id: str | None = None,
        data: dict | None = None,
        source: str = "sa",
    ) -> None:
        """冻结、脱敏后尝试入队；任何观察异常都在此处截断。"""
        if not self.enabled:
            return
        try:
            with self._lock:
                unavailable = self._closing or self._failed
            if unavailable:
                self._error("recorder_unavailable", dropped=1)
                return
            observed = sanitize(
                {
                    "at": datetime.now(UTC).isoformat(),
                    "kind": kind,
                    "component": component,
                    "taskId": task_id,
                    "runId": run_id,
                    "sessionId": session_id,
                    "turnId": turn_id,
                    "itemId": item_id,
                    "source": source,
                    "captureId": self.capture_id,
                    "data": data or {},
                }
            )
            event = observed.value
            event["retention"] = {"truncated": observed.truncated, "redacted": observed.redacted}
            serialized = json.dumps(event, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
            # JSON 转义可能放大内容；保留关联字段但不允许单事件无限增长。
            if len(serialized.encode("utf-8")) > 131_072:
                event["data"] = {"notice": "event_payload_limit"}
                event["retention"]["truncated"] = True
                observed.truncated = True
                serialized = json.dumps(event, ensure_ascii=False, allow_nan=False)
            with self._changed:
                if self._closing or self._failed:
                    self._counts["dropped"] += 1
                    self._last_error = "recorder_unavailable"
                    return
                try:
                    self._queue.put_nowait((event.get("taskId"), serialized))
                except queue.Full:
                    self._counts["dropped"] += 1
                    self._last_error = "queue_full"
                else:
                    self._counts["accepted"] += 1
                    self._counts["truncated"] += int(observed.truncated)
                    self._counts["redacted"] += int(observed.redacted)
                self._changed.notify_all()
        except Exception:
            self._error("event_capture_failed", dropped=1)

    def _open(self) -> sqlite3.Connection:
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        connection = sqlite3.connect(self.path, timeout=0.1)
        try:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.executescript(_SCHEMA)
            return connection
        except Exception:
            connection.close()
            raise

    def _write(self, connection: sqlite3.Connection, task_id: str | None, payload: str) -> None:
        with connection:
            connection.execute("INSERT INTO trace_events(task_id,payload) VALUES (?,?)", (task_id, payload))

    def _discard_pending(self) -> None:
        dropped = 0
        while True:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                break
            self._queue.task_done()
            dropped += 1
        with self._changed:
            self._counts["dropped"] += dropped
            self._changed.notify_all()

    def _write_loop(self) -> None:
        connection = None
        try:
            connection = self._open()
            with self._changed:
                self._ready = True
                self._changed.notify_all()
            while not self._stop.is_set() or not self._queue.empty():
                try:
                    task_id, payload = self._queue.get(timeout=0.05)
                except queue.Empty:
                    continue
                with self._changed:
                    self._inflight += 1
                try:
                    self._write(connection, task_id, payload)
                    with self._changed:
                        self._counts["persisted"] += 1
                except Exception:
                    self._error("storage_write_failed", dropped=1)
                finally:
                    self._queue.task_done()
                    with self._changed:
                        self._inflight -= 1
                        self._changed.notify_all()
        except Exception:
            with self._changed:
                self._failed = True
                self._last_error = "storage_unavailable"
                self._changed.notify_all()
            self._discard_pending()
        finally:
            if connection is not None:
                try:
                    connection.close()
                except Exception:
                    self._error("storage_close_failed")

    def health(self) -> dict:
        with self._lock:
            state = (
                "disabled"
                if not self.enabled
                else "unavailable"
                if self._failed
                else "closed"
                if self._closing
                else "ready"
                if self._ready
                else "starting"
            )
            return {
                "enabled": self.enabled,
                "state": state,
                "captureId": self.capture_id,
                **self._counts,
                "pending": self._queue.qsize() + self._inflight,
                "lastError": self._last_error,
                "coverage": "observed_only",
                "counterScope": "current_process",
            }

    def query(self, task_id: str, after: int = 0, limit: int = 200, related_task_ids: list[str] | None = None) -> dict:
        """固定参数查询，不接收文件路径，不读取业务库或调用执行后端。"""
        after, limit = max(0, int(after)), max(1, min(500, int(limit)))
        result = {"events": [], "cursor": after, "hasMore": False}
        if not self.enabled or not self._ready:
            return {**result, "health": self.health()}
        connection = None
        try:
            connection = sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True, timeout=0.1)
            identities = list(dict.fromkeys([task_id, *(related_task_ids or [])]))
            placeholders = ",".join("?" for _ in identities)
            rows = connection.execute(
                "SELECT id,payload FROM trace_events WHERE task_id IN ("
                + placeholders
                + ") AND id>? ORDER BY id LIMIT ?",
                (*identities, after, limit + 1),
            ).fetchall()
            result["hasMore"] = len(rows) > limit
            events = [{**json.loads(payload), "id": identity} for identity, payload in rows[:limit]]
            result["events"] = events
            try:
                attach_previews(self.directory, events)
            except (OSError, sqlite3.Error, ValueError, RecursionError):
                self._error("input_preview_read_failed")
            if events:
                result["cursor"] = events[-1]["id"]
        except Exception:
            self._error("storage_read_failed")
            result["error"] = "storage_read_failed"
        finally:
            if connection is not None:
                try:
                    connection.close()
                except Exception:
                    self._error("storage_close_failed")
        return {**result, "health": self.health()}

    def flush(self, timeout: float = 1.0) -> bool:
        """仅供关闭/验证等待使用；业务 emit 不调用它。"""
        deadline = time.monotonic() + max(0, timeout)
        with self._changed:
            while self.enabled and not self._failed and (not self._ready or self._queue.unfinished_tasks):
                left = deadline - time.monotonic()
                if left <= 0:
                    return False
                self._changed.wait(left)
            return not self._failed and not self._queue.unfinished_tasks

    def close(self) -> None:
        with self._changed:
            self._closing = True
            self._stop.set()
            self._changed.notify_all()
        if self._thread is not None:
            try:
                self._thread.join(timeout=1.0)
                if self._thread.is_alive():
                    self._error("shutdown_timeout")
                    self._discard_pending()
            except Exception:
                self._error("shutdown_failed")
