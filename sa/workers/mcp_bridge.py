"""只为当前 ACP 回合开放绑定的 SA 工具，终态采纳由 Runtime 和 TaskService 决定。"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import secrets
import socketserver
import sys
import threading
from collections.abc import Callable
from copy import deepcopy
from pathlib import Path
from types import TracebackType
from typing import NotRequired, Self, TypedDict

from ..errors import BackendError, FatalToolError
from .mcp_stdio import MAX_REQUEST
from .permissions import permission_schema, validate_interpretation
from .runtime import WorkerOutput, WorkerToolDeferred
from .tools import BoundWorkerTools, WorkerIdentity, WorkerTools

Proposal = WorkerOutput | dict[str, object]
SUBMIT = "sa_submit"
# 限制单回合请求数量及结果缓存，截图等大响应耗尽预算后仅保留去重凭据。
MAX_CALLS = 1024
MAX_CACHE_CHARS = 16 * 1024 * 1024


class _Environment(TypedDict):
    name: str
    value: str


class StdioServer(TypedDict):
    name: str
    command: str
    args: list[str]
    env: list[_Environment]


class _Tool(TypedDict):
    name: str
    description: str
    inputSchema: dict[str, object]


class _Content(TypedDict):
    type: str
    text: NotRequired[str]
    data: NotRequired[str]
    mimeType: NotRequired[str]


class _Result(TypedDict):
    content: list[_Content]
    isError: bool


def _result(value: dict[str, object], *, image: bytes | None = None) -> _Result:
    text = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    content: list[_Content] = [{"type": "text", "text": text}]
    if image is not None:
        content.append({"type": "image", "data": base64.b64encode(image).decode("ascii"), "mimeType": "image/png"})
    return {"content": content, "isError": False}


def _error(message: str) -> _Result:
    return {"content": [{"type": "text", "text": message}], "isError": True}


def _output_schema(verification: bool) -> dict[str, object]:
    kinds = ["result"] if verification else ["question", "result", "repository_request"]
    properties = {
        "kind": {"type": "string", "enum": kinds},
        "text": {"type": "string", "minLength": 1, "maxLength": 40000},
    }
    if not verification:
        properties.update(
            {
                "repository_id": {"type": "string", "minLength": 1, "maxLength": 128},
                "access": {"type": "string", "enum": ["read", "write"]},
            }
        )
    return {"type": "object", "additionalProperties": False, "properties": properties, "required": ["kind", "text"]}


def _parse_output(arguments: dict[str, object], verification: bool) -> WorkerOutput:
    """按 Worker 输出契约校验，验证步骤只能交回结果。"""
    kind, text = arguments.get("kind"), arguments.get("text")
    if not isinstance(text, str) or not text.strip() or len(text) > 40000:
        raise ValueError("提交正文需要 1 到 40000 个有效字符")
    if kind == "repository_request" and not verification:
        repo, access = arguments.get("repository_id"), arguments.get("access", "read")
        if (
            arguments.keys() - {"kind", "text", "repository_id", "access"}
            or not isinstance(repo, str)
            or not repo.strip()
            or len(repo) > 128
            or access not in ("read", "write")
            or len(text) > 4000
        ):
            raise ValueError("仓库申请需要有效的 repository_id、访问权限与申请原因")
        return WorkerOutput("repository_request", text.strip(), repo, access)
    if kind not in ("question", "result") or (verification and kind != "result") or set(arguments) != {"kind", "text"}:
        raise ValueError("提交类型或字段无效")
    return WorkerOutput(kind, text.strip())


class _Callback(socketserver.StreamRequestHandler):
    """仅接受本机 stdio 代理携带本轮令牌的一次请求。"""

    server: _Server
    timeout = 5

    def handle(self) -> None:
        try:
            token = self.rfile.readline(len(self.server.token) + 1)
            if not secrets.compare_digest(token, self.server.token):
                return
            line = self.rfile.readline(MAX_REQUEST + 1)
            if len(line) > MAX_REQUEST or not line.endswith(b"\n"):
                return
            message = json.loads(line.decode("utf-8"))
            if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
                return
            reply = self.server.bridge.dispatch(message)
            self.wfile.write(json.dumps(reply, allow_nan=False).encode("ascii") + b"\n")
        except (OSError, ValueError, RecursionError):
            # 对端断开或传入非法帧，不能在这里自动重放已进入的工具。
            return


class _Server(socketserver.ThreadingTCPServer):
    daemon_threads = True

    def __init__(self, bridge: TurnTools) -> None:
        self.bridge = bridge
        self.token = (secrets.token_hex(32) + "\n").encode("ascii")
        super().__init__(("127.0.0.1", 0), _Callback)


class TurnTools:
    """管理一次投递的 MCP 服务，身份、工具和权限上下文不从客户端读取。"""

    def __init__(
        self,
        task: dict[str, object],
        tools: WorkerTools | None,
        permission_context: dict[str, object] | None = None,
        *,
        on_submit: Callable[[Proposal], None] | None = None,
    ) -> None:
        """固定本次投递的宿主上下文，尚不允许执行工具。

        Args:
            task: 经 Worker 校验的任务快照，工作和验证步骤需包含执行标识。
            tools: 只属于当前委派的宿主工具。
            permission_context: 权限解析的输入，提供时禁止开放宿主工具。
            on_submit: 结构校验后登记唯一提议的回调，保存失败则终止回合。
        """
        WorkerIdentity.from_task(task)
        self._task = deepcopy(task)
        self._verification = bool(task.get("verificationPrompt"))
        self._permissions = deepcopy(permission_context)
        self._tools = tools if permission_context is None else None
        self._on_submit = on_submit
        self._definitions = self._build_definitions()
        self._seen: dict[str, tuple[bytes, _Result]] = {}
        self._cache_chars = 0
        self._calls = threading.Lock()
        self._closed = threading.Event()
        self._active = False
        self.connected = False
        self.deferred = False
        self.output: Proposal | None = None
        self.failure: FatalToolError | None = None

    def _build_definitions(self) -> dict[str, _Tool]:
        """权限会话没有任何工作区工具，仅接受绑定的权限结论。"""
        definitions: dict[str, _Tool] = {}
        if self._permissions is not None:
            schema = permission_schema(self._permissions)
            self.instructions = "仅调用 SA 的 sa_submit 提交一次完整的 decisions 对象，不要调用其他工具。"
        else:
            run_id = self._task.get("runId")
            if not isinstance(run_id, str) or not run_id.strip():
                raise BackendError("MCP 工具缺少当前执行回合标识")
            schema = _output_schema(self._verification)
            self.instructions = "请仅使用 SA 提供的工具。完成后调用一次 sa_submit 提交 kind 和 text，随后结束回合。"
            if self._verification:
                self.instructions += "验证仅允许 kind=result。"
            else:
                self.instructions += (
                    "提问用 question，结论用 result，仓库申请用 repository_request 并提供 repository_id 和 access。"
                )
        if self._tools is not None:
            for entry in self._tools.definitions(self._task):
                name, parameters = entry.get("name"), entry.get("inputSchema")
                if (
                    not isinstance(name, str)
                    or not re.fullmatch(r"[a-zA-Z0-9_.-]{1,128}", name)
                    or name in definitions
                    or name == SUBMIT
                    or not isinstance(parameters, dict)
                    or parameters.get("type") != "object"
                ):
                    raise BackendError("重复或无效的 MCP 工具定义")
                definitions[name] = {
                    "name": name,
                    "description": entry.get("description", ""),
                    "inputSchema": parameters,
                }
        definitions[SUBMIT] = {"name": SUBMIT, "description": self.instructions, "inputSchema": schema}
        return definitions

    def __enter__(self) -> Self:
        self._listener = _Server(self)
        self._thread = threading.Thread(target=self._listener.serve_forever, args=(0.05,), daemon=True)
        try:
            self._thread.start()
        except RuntimeError:
            self._listener.server_close()
            raise
        return self

    @property
    def server(self) -> StdioServer:
        """仅供 ACP 会话建立使用，不将令牌置于命令行或持久化记录。"""
        return {
            "name": "sa",
            "command": sys.executable,
            "args": ["-I", "-S", "-B", str(Path(__file__).resolve().with_name("mcp_stdio.py"))],
            "env": [
                {"name": "SA_MCP_PORT", "value": str(self._listener.server_address[1])},
                {"name": "SA_MCP_TOKEN", "value": self._listener.token.decode("ascii").rstrip()},
            ],
        }

    def activate(self, session_id: str) -> None:
        """会话保存后才允许调用，先前的初始化与历史重放仅可读取工具目录。"""
        if (
            self._active
            or self._closed.is_set()
            or not isinstance(session_id, str)
            or not session_id.strip()
            or self._task.get("threadId") not in (None, session_id)
        ):
            raise BackendError("MCP 回合已关闭或会话标识不匹配")
        self._task["threadId"] = session_id
        self._active = True

    def deactivate(self) -> None:
        """取消和回合终态立即阻止新调用，不等待正在执行的容器命令。"""
        self._closed.set()

    def __exit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, traceback: TracebackType | None
    ) -> None:
        self.deactivate()
        self._listener.shutdown()
        self._listener.server_close()
        self._thread.join()
        finish = getattr(self._tools, "finish_turn", None)
        if self._active and finish is not None:
            finish(self._task)

    def dispatch(self, message: dict[str, object]) -> dict[str, object]:
        """分派经本轮令牌认证的请求，客户端不能覆盖宿主身份。"""
        method = message.get("method")
        if method == "initialize":
            self.connected = True
            return {"result": {}}
        if method == "tools/list":
            return {"result": {"tools": list(self._definitions.values())}}
        params, request_id = message.get("params"), message.get("id")
        if (
            method != "tools/call"
            or type(request_id) not in (str, int)
            or not isinstance(params, dict)
            or params.keys() - {"name", "arguments", "_meta"}
            or not isinstance(params.get("name"), str)
            or not isinstance(params.get("arguments", {}), dict)
        ):
            return {"error": {"code": -32602, "message": "无效的 MCP 工具请求"}}
        if params["name"] not in self._definitions:
            return {"error": {"code": -32602, "message": "本轮未注册此工具"}}
        call_id = json.dumps(request_id)
        if len(call_id) > 256 or request_id == "":
            return {"error": {"code": -32602, "message": "工具请求 ID 无效"}}
        result = self._call(call_id, params["name"], params.get("arguments", {}))
        return {"result": result}

    def _call(self, call_id: str, name: str, arguments: dict[str, object]) -> _Result:
        """按请求 ID 串行去重，重复调用仅能取回完全相同的请求结果。"""
        if not self.connected or not self._active or self._closed.is_set():
            return _error("此回合尚未开始或已经结束")
        raw = json.dumps([name, arguments], sort_keys=True, allow_nan=False).encode("ascii")
        signature = hashlib.sha256(raw).digest()
        with self._calls:
            if self._closed.is_set():
                return _error("此回合已结束")
            previous = self._seen.get(call_id)
            if previous is not None:
                if previous[0] != signature:
                    return _error("同一工具请求 ID 的参数发生变化")
                return self._replay(previous[1])
            if self.output is not None:
                return _error("本轮已经提交结果，不能再调用工具")
            if len(self._seen) >= MAX_CALLS:
                return _error("本轮工具调用次数达到上限")
            try:
                result = self._execute(call_id, name, arguments)
            except FatalToolError as exc:
                self.failure = exc
                self.deactivate()
                return _error("工具执行失败，回合已停止")
            except (ValueError, BackendError) as exc:
                result = _error(str(exc))
            except Exception:  # noqa: BLE001 - 终止本轮，避免暴露宿主异常或再次执行有副作用的操作。
                self.failure = FatalToolError("SA 工具执行异常，无法确认操作结果")
                self.deactivate()
                return _error(str(self.failure))
            if self._closed.is_set():
                return _error("此回合已结束")
            size = sum(len(item.get("text", "")) + len(item.get("data", "")) for item in result["content"])
            if self._cache_chars + size > MAX_CACHE_CHARS:
                self._seen[call_id] = (signature, _error("此操作已执行，结果过大，拒绝重复执行"))
            else:
                self._cache_chars += size
                self._seen[call_id] = (signature, result)
            return result

    def _replay(self, result: _Result) -> _Result:
        """仅复核委派和类型，不重新查询宿主工具或触发权限申请。"""
        if isinstance(self._tools, BoundWorkerTools):
            try:
                self._tools.identity.check(self._task)
                if self._tools.ensure_active is not None:
                    self._tools.ensure_active(self._tools.identity)
            except BackendError as exc:
                return _error(str(exc))
        return _error("此回合已结束") if self._closed.is_set() else result

    def _execute(self, call_id: str, name: str, arguments: dict[str, object]) -> _Result:
        if name == SUBMIT:
            if self._permissions is not None:
                value = validate_interpretation(self._permissions, arguments)
            else:
                value = _parse_output(arguments, self._verification)
            self._submit(value)
            return _result({"status": "submitted"})
        if self._tools is None:
            raise ValueError("本轮不允许调用工作区工具")
        try:
            result = self._tools.call(self._task, name, arguments, call_id)
        except WorkerToolDeferred as request:
            self._submit(request.output)
            self.deferred = True
            return _result({"status": "waiting"})
        if not isinstance(result, dict):
            raise FatalToolError("工具必须返回 JSON 对象")
        if (
            self._verification
            and name in ("device_screenshot", "artifact_read")
            and isinstance(result.get("image"), bytes)
        ):
            return _result({key: value for key, value in result.items() if key != "image"}, image=result["image"])
        return _result(result)

    def _submit(self, proposal: Proposal) -> None:
        """只登记拟提交内容，执行终态由 Runtime 单独核对。"""
        if self._closed.is_set():
            raise ValueError("此回合已结束")
        if self._on_submit is not None:
            try:
                self._on_submit(proposal)
            except (BackendError, ValueError) as exc:
                raise FatalToolError("无法保存本轮拟提交结果") from exc
        if self._closed.is_set():
            raise ValueError("登记结果期间回合已结束")
        self.output = proposal
