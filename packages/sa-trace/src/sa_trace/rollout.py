"""Optional, version-pinned import of local Codex 0.166.0 rollout diagnostics.

Raw bundles stay private on disk. Only allowlisted request/response projections
enter the bounded, sanitizing SA recorder; no HTTP endpoint reads these paths.
"""

import json
import os
import queue
import re
import stat
import subprocess
import threading
import uuid
from pathlib import Path
from time import monotonic, sleep

SUPPORTED_VERSION = "0.166.0"
MAX_PAYLOAD_BYTES = 2 * 1024 * 1024
MAX_PREVIEW_BYTES = 4 * 1024 * 1024
MAX_LOG_BYTES = 16 * 1024 * 1024
MAX_CAPTURE_BYTES = 32 * 1024 * 1024


def trace_emit_safe(observer, kind: str, **fields) -> None:
    """Keep this optional distribution independent of the SA application package."""
    try:
        observer.emit(kind, **fields)
    except Exception:
        pass


def _ordinary(path: Path) -> bool:
    """Never follow symlinks or Windows junctions when importing payloads."""
    info = path.lstat()
    return not (
        stat.S_ISLNK(info.st_mode)
        or getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    )


def _read_json(path: Path, limit: int) -> dict:
    if not _ordinary(path) or not path.is_file() or path.stat().st_size > limit:
        raise ValueError("unsupported_diagnostic_file")
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError("diagnostic_limit")
    value = json.loads(data)
    if not isinstance(value, dict):
        raise TypeError("invalid_diagnostic_object")
    return value


class TraceRolloutDiagnostics:
    """One bounded background importer; diagnostic errors never reach Worker callers."""

    def __init__(self, root: Path, binary: str, trace, *, forbidden_roots: tuple[Path, ...] = ()):
        candidate = Path(root)
        if not candidate.is_absolute():
            raise ValueError("诊断目录需要绝对路径")
        for parent in (candidate, *candidate.parents):
            if parent.exists() and not _ordinary(parent):
                raise ValueError("诊断目录不能经过符号链接或联接")
        self.root = candidate.resolve()
        for forbidden in forbidden_roots:
            forbidden = forbidden.resolve()
            if self.root.is_relative_to(forbidden) or forbidden.is_relative_to(self.root):
                raise ValueError("诊断目录须与登录目录和 Worker 工作区分离")
        self.binary = binary
        self.trace = trace
        self._version: str | None = None
        self._prepare_reason = "not_started"
        self._checked = False
        self._lock = threading.Lock()
        self._closed = threading.Event()
        self._queue: queue.Queue = queue.Queue(maxsize=32)
        self._thread: threading.Thread | None = None

    def _notice(self, reason: str, scope: dict | None = None, **extra) -> None:
        trace_emit_safe(
            self.trace,
            "diagnostic.status",
            **(scope or {}),
            source="codex_rollout",
            data={"reason": reason, "cliVersion": self._version, **extra},
        )

    def prepare(self, environment: dict[str, str]) -> Path | None:
        """Return a fresh child-process root only for the reviewed CLI version."""
        if self.trace is None or self._closed.is_set():
            return None
        try:
            with self._lock:
                if not self._checked:
                    # This command performs no login or inference. Do not inherit credentials.
                    env = {
                        key: value
                        for key, value in environment.items()
                        if key
                        in (
                            "PATH",
                            "SystemRoot",
                            "WINDIR",
                            "TEMP",
                            "TMP",
                            "TMPDIR",
                            "HOME",
                            "USERPROFILE",
                            "APPDATA",
                            "LOCALAPPDATA",
                            "LANG",
                            "LC_ALL",
                            "CODEX_HOME",
                            "CODEX_SQLITE_HOME",
                        )
                    }
                    self._checked = True
                    result = subprocess.run(
                        [self.binary, "--version"],
                        env=env,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.DEVNULL,
                        timeout=2,
                        check=False,
                        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
                    )
                    value = result.stdout[:256].decode("utf-8", errors="replace").strip()
                    match = re.fullmatch(r"codex-cli (\d+\.\d+\.\d+)", value)
                    self._version = match[1] if result.returncode == 0 and match else None
                if self._version != SUPPORTED_VERSION:
                    self._prepare_reason = "unsupported_cli_version"
                    self._notice("unsupported_cli_version")
                    return None
                self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
                capture = self.root / ("capture-" + uuid.uuid4().hex)
                capture.mkdir(mode=0o700)
                if self._thread is None:
                    self._thread = threading.Thread(target=self._consume, name="codex-rollout-import", daemon=True)
                    self._thread.start()
                self._prepare_reason = "capture_enabled"
                return capture
        except Exception:  # noqa: BLE001 - This is a fully optional diagnostic path.
            self._prepare_reason = "capture_unavailable"
            self._notice("capture_unavailable")
            return None

    def status(self) -> dict:
        return {"reason": self._prepare_reason, "cliVersion": self._version}

    def submit(self, capture: Path, scope: dict) -> None:
        if self._closed.is_set() or not scope.get("task_id"):
            return
        try:
            capture = capture.resolve()
            if capture.parent != self.root or not _ordinary(capture):
                self._notice("invalid_capture_path", scope)
                return
            selected = {
                key: scope[key] for key in ("task_id", "run_id", "component", "session_id", "turn_id") if key in scope
            }
            self._queue.put_nowait((capture, selected))
        except queue.Full:
            self._notice("import_queue_full", scope)
        except Exception:  # noqa: BLE001
            self._notice("import_unavailable", scope)

    def _consume(self) -> None:
        while not self._closed.is_set() or not self._queue.empty():
            try:
                capture, scope = self._queue.get(timeout=0.1)
            except queue.Empty:
                continue
            try:
                self.import_capture(capture, scope)
            except Exception:  # noqa: BLE001 - Do not expose raw parser errors or paths.
                self._notice("import_failed", scope)
            finally:
                self._queue.task_done()

    def _bundles(self, capture: Path):
        pending = [(capture, 0)]
        visited = 0
        while pending and visited < 128:
            directory, depth = pending.pop()
            visited += 1
            if not _ordinary(directory):
                continue
            if (directory / "manifest.json").is_file():
                yield directory
                continue
            if depth < 4:
                with os.scandir(directory) as entries:
                    for index, entry in enumerate(entries):
                        if index >= 128:
                            break
                        if entry.is_dir(follow_symlinks=False) and _ordinary(Path(entry.path)):
                            pending.append((Path(entry.path), depth + 1))

    def import_capture(self, capture: Path, scope: dict) -> int:
        """Read bounded local evidence after the App Server exits, never run a model."""
        capture = capture.resolve()
        if capture.parent != self.root or not _ordinary(capture):
            raise ValueError("invalid_capture_path")
        imported = 0
        budget = [MAX_CAPTURE_BYTES]
        for bundle in self._bundles(capture):
            manifest = _read_json(bundle / "manifest.json", 16 * 1024)
            if (
                manifest.get("schema_version") != 2
                or manifest.get("raw_event_log") != "trace.jsonl"
                or manifest.get("payloads_dir") != "payloads"
            ):
                self._notice("unsupported_bundle_schema", scope)
                continue
            if manifest.get("root_thread_id") != scope.get("session_id"):
                self._notice("foreign_session_ignored", scope)
                continue
            log = bundle / "trace.jsonl"
            if not _ordinary(log) or log.stat().st_size > MAX_LOG_BYTES:
                self._notice("log_limit", scope)
                continue
            expected = 1
            with log.open("rb") as stream:
                for _ in range(10000):
                    line = stream.readline(256 * 1024 + 1)
                    if not line:
                        break
                    budget[0] -= len(line)
                    if len(line) > 256 * 1024 or budget[0] < 0:
                        self._notice("capture_limit", scope)
                        return imported
                    if not line.endswith(b"\n"):
                        self._notice("incomplete_log", scope)
                        break
                    event = json.loads(line)
                    if (
                        not isinstance(event, dict)
                        or event.get("schema_version") != 2
                        or event.get("seq") != expected
                        or event.get("rollout_id") != manifest.get("rollout_id")
                    ):
                        self._notice("inconsistent_log", scope)
                        break
                    expected += 1
                    if event.get("thread_id") != scope.get("session_id"):
                        continue
                    if scope.get("turn_id") and event.get("codex_turn_id") != scope["turn_id"]:
                        continue
                    imported += self._event(bundle, event, scope, budget)
                else:
                    self._notice("event_limit", scope)
        self._notice("import_completed" if imported else "no_request_evidence", scope, imported=imported)
        return imported

    def _payload(self, bundle: Path, reference: dict, expected: str, budget: list[int]) -> tuple[dict, int]:
        """校验诊断引用并扣减当前采集预算。

        Args:
            bundle: 已校验的会话目录。
            reference: 日志中的相对引用。
            expected: 请求或响应类型。
            budget: 本轮剩余字节数，读取后原地扣减。

        Returns:
            诊断内容和文件字节数。

        Raises:
            ValueError: 引用、目录或大小不符合限制。
            OSError: 本地文件不可读。
            TypeError: 内容不是 JSON 对象。
        """
        if (
            not isinstance(reference, dict)
            or reference.get("kind") != {"type": expected}
            or not re.fullmatch(r"payloads/[0-9]+\.json", str(reference.get("path", "")))
        ):
            raise ValueError("invalid_payload_reference")
        directory = bundle / "payloads"
        path = directory / reference["path"].split("/")[-1]
        if not _ordinary(directory) or not path.resolve().is_relative_to(bundle.resolve()):
            raise ValueError("invalid_payload_path")
        size = path.stat().st_size
        if size > budget[0]:
            raise ValueError("capture_limit")
        limit = MAX_PREVIEW_BYTES if expected == "inference_request" else MAX_PAYLOAD_BYTES
        value = _read_json(path, limit)
        budget[0] -= size
        return value, size

    def _event(self, bundle: Path, event: dict, scope: dict, budget: list[int]) -> int:
        payload = event.get("payload", {})
        if not isinstance(payload, dict):
            return 0
        event_type = payload.get("type")
        kinds = {
            "inference_started": "model.request",
            "inference_completed": "model.response",
            "inference_failed": "model.failed",
            "inference_cancelled": "model.cancelled",
        }
        if event_type not in kinds:
            return 0
        data = {
            "inferenceCallId": payload.get("inference_call_id"),
            "rawSequence": event["seq"],
            "observedAt": event.get("wall_time_unix_ms"),
            "scope": "client_request",
            "cliVersion": SUPPORTED_VERSION,
        }
        try:
            if event_type == "inference_started":
                request, size = self._payload(bundle, payload["request_payload"], "inference_request", budget)
                index = getattr(self.trace, "index_request", None)
                if index:
                    index(scope, data, request)
                if size > MAX_PAYLOAD_BYTES:
                    raise ValueError("diagnostic_limit")
                # 只提供模型请求语义字段，不带 headers、认证信息或未知扩展。
                data.update(
                    model=payload.get("model"),
                    provider=payload.get("provider_name"),
                    request={
                        key: request[key]
                        for key in (
                            "model",
                            "instructions",
                            "input",
                            "tools",
                            "tool_choice",
                            "parallel_tool_calls",
                            "reasoning",
                            "text",
                            "previous_response_id",
                            "max_output_tokens",
                            "truncation",
                        )
                        if key in request
                    },
                )
            elif event_type == "inference_completed":
                response, _ = self._payload(bundle, payload["response_payload"], "inference_response", budget)
                data["response"] = {
                    key: response[key] for key in ("response_id", "token_usage", "output_items") if key in response
                }
            else:
                # Raw upstream error/reason may embed provider secrets; retain only terminal category.
                data["status"] = event_type.removeprefix("inference_")
        except (OSError, ValueError, TypeError, KeyError):
            data.update(truncated=True, omissionReason="payload_unavailable_or_over_limit")
        trace_emit_safe(self.trace, kinds[event_type], **scope, source="codex_rollout", data=data)
        return 1

    def flush(self, timeout: float = 1.0) -> bool:
        deadline = monotonic() + timeout
        while self._queue.unfinished_tasks and monotonic() < deadline:
            sleep(0.01)
        return self._queue.unfinished_tasks == 0

    def close(self) -> None:
        self._closed.set()
        if self._thread is not None:
            self._thread.join(timeout=0.5)
