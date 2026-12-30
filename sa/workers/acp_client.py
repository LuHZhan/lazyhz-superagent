"""单回合独占的 ACP v1 stdio 连接，支持串行请求及 Agent 反向调用。"""

from __future__ import annotations

import asyncio
import json
import os
import signal
import subprocess
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Literal

from ..errors import BackendError
from .acp_process import agent_command
from .catalog import WorkerType

# session/load 会按内容块重放消息，需要容纳 8 MiB 图片的 Base64 和 JSON 封装。
_FRAME_LIMIT = 12 * 1024 * 1024


@dataclass(frozen=True)
class AgentCapabilities:
    """本次连接协商出的恢复方法和可选输入。"""

    restore: Literal["session/load", "session/resume"]
    image: bool


def _environment(worker_type: WorkerType, workspace: Path) -> dict[str, str]:
    """只向独立进程提供必要的系统配置和该类型声明的变量。"""
    home = worker_type.home or workspace / "home"
    temporary = workspace / "tmp"
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary.mkdir(mode=0o700, parents=True, exist_ok=True)
    keys = ("PATH", "SystemRoot", "WINDIR", "PATHEXT", "LANG", "LC_ALL", *worker_type.env)
    env = {key: os.environ[key] for key in keys if key in os.environ}
    if any(not env.get(key) for key in worker_type.env):
        raise BackendError("ACP Agent 缺少已声明的凭据环境变量")
    env.update(
        HOME=str(home),
        USERPROFILE=str(home),
        APPDATA=str(home / "AppData" / "Roaming"),
        LOCALAPPDATA=str(home / "AppData" / "Local"),
        XDG_CONFIG_HOME=str(home / ".config"),
        XDG_DATA_HOME=str(home / ".local" / "share"),
        XDG_STATE_HOME=str(home / ".local" / "state"),
        XDG_CACHE_HOME=str(home / ".cache"),
        TEMP=str(temporary),
        TMP=str(temporary),
        TMPDIR=str(temporary),
    )
    return env


@asynccontextmanager
async def connect(worker_type: WorkerType, workspace: Path, *, permission: bool = False) -> AsyncIterator[ACPClient]:
    """为一次调用启动 Agent，确保停止时关闭输入并回收进程。

    Args:
        worker_type: 本机可信配置解析出的启动参数。
        workspace: 当前 Worker 独立的数据目录，不指向宿主仓库。
        permission: 权限解析采用单独的工作目录。

    Yields:
        未初始化的 ACP 客户端。
    """
    command = worker_type.command
    if worker_type.runtime != "acp" or not worker_type.enabled or command is None:
        raise BackendError("当前 Worker 类型未启用 ACP")
    if not command.is_absolute() or (os.name == "nt" and command.suffix.lower() != ".exe"):
        raise BackendError("ACP 需要可直接启动的绝对路径，Windows 请指定 exe 程序")
    with agent_command((str(command), *worker_type.args)) as argv:
        try:
            root = workspace.resolve()
            cwd = root / ("permissions" if permission else "work")
            cwd.mkdir(mode=0o700, parents=True, exist_ok=True)
            loop = asyncio.get_running_loop()
            transport, protocol = await loop.subprocess_exec(
                partial(asyncio.subprocess.SubprocessStreamProtocol, limit=_FRAME_LIMIT, loop=loop),
                *argv,
                cwd=cwd,
                env=_environment(worker_type, root),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
                start_new_session=os.name == "posix",
            )
            process = asyncio.subprocess.Process(transport, protocol, loop)
        except (OSError, ValueError) as error:
            raise BackendError("无法启动 ACP Agent，请检查本机程序及独立目录") from error
        try:
            yield ACPClient(process, cwd)
        finally:
            await _stop(process, transport)


async def _stop(process: asyncio.subprocess.Process, transport: asyncio.SubprocessTransport) -> None:
    """先发 EOF，宽限期结束后关闭本轮的进程和管道，不沿 PID 查找无关进程。"""
    try:
        with suppress(TimeoutError, OSError):
            process.stdin.close()
            # 关闭时仍需排空 stdout，避免管道写满阻塞退出。
            async with asyncio.timeout(1):
                while await process.stdout.read(64 * 1024):
                    pass
                await process.wait()
    finally:
        if os.name == "posix":
            # start_new_session 使 Agent 的 PID 成为新组的 PGID，SA 及其他 Worker 均不在组内。
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
        transport.close()
        if process.returncode is None:
            with suppress(TimeoutError):
                await asyncio.wait_for(process.wait(), 1)


def _parse_response(message: dict[str, object], request_id: int) -> dict[str, object]:
    """核对当前请求，只向业务层返回已分类的错误，不回传 Agent 的日志或参数。"""
    if type(message.get("id")) is not int or message["id"] != request_id:
        raise BackendError("ACP 响应与当前请求不匹配")
    if "error" in message:
        error = message["error"]
        code = error.get("code") if isinstance(error, dict) else None
        if code == -32000:
            raise BackendError("ACP Agent 需要认证，请核对该类型的独立登录配置")
        if code == -32002:
            raise BackendError("ACP Agent 找不到指定资源或原会话，不能自动创建替代会话")
        raise BackendError("ACP Agent 拒绝了请求，请核对协议能力和本机配置")
    result = message.get("result")
    if not isinstance(result, dict):
        raise BackendError("ACP 响应缺少有效的 result")
    return result


class ACPClient:
    """一个连接同时最多等待一个请求，取消通过通知发送。"""

    def __init__(self, process: asyncio.subprocess.Process, cwd: Path) -> None:
        self._process = process
        self._cwd = cwd
        self._request_id = 0

    async def _send(self, message: dict[str, object]) -> None:
        payload = json.dumps({"jsonrpc": "2.0", **message}, ensure_ascii=False, allow_nan=False)
        self._process.stdin.write((payload + "\n").encode("utf-8"))
        await self._process.stdin.drain()

    async def _receive(self) -> dict[str, object]:
        try:
            line = await self._process.stdout.readline()
            if not line:
                raise BackendError("ACP Agent 已断开连接")
            message = json.loads(line.decode("utf-8"))
        except (ValueError, RecursionError) as error:
            raise BackendError("ACP 消息不是有效的 UTF-8 JSON 或超出长度限制") from error
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            raise BackendError("ACP 消息不符合 JSON-RPC 2.0")
        return message

    async def _reject(self, message: dict[str, object]) -> None:
        """拒绝原生操作和未声明的文件、终端等能力。"""
        if message["method"] == "session/request_permission":
            await self._send({"id": message["id"], "result": {"outcome": {"outcome": "cancelled"}}})
        else:
            await self._send({"id": message["id"], "error": {"code": -32601, "message": "Method not found"}})

    async def _request(self, method: str, params: dict[str, object]) -> dict[str, object]:
        self._request_id += 1
        request_id = self._request_id
        await self._send({"id": request_id, "method": method, "params": params})
        while True:
            message = await self._receive()
            if "method" not in message:
                return _parse_response(message, request_id)
            if "id" in message:
                await self._reject(message)
            # 历史重放、模型输出、工具更新均为通知，不能触发工具或当成业务结果。

    async def initialize(self) -> AgentCapabilities:
        """只接受 v1，确认后续调用有办法重新连接原生会话。"""
        result = await self._request(
            "initialize",
            {
                "protocolVersion": 1,
                "clientCapabilities": {},
                "clientInfo": {"name": "lazyhz-superagent", "version": "0.2.0"},
            },
        )
        if type(result.get("protocolVersion")) is not int or result["protocolVersion"] != 1:
            raise BackendError("ACP 协议版本不匹配，需要 v1")
        capabilities = result.get("agentCapabilities")
        if not isinstance(capabilities, dict):
            raise BackendError("ACP 初始化缺少 Agent 能力声明")
        prompt = capabilities.get("promptCapabilities")
        image = isinstance(prompt, dict) and prompt.get("image") is True
        sessions = capabilities.get("sessionCapabilities")
        if isinstance(sessions, dict) and isinstance(sessions.get("resume"), dict):
            return AgentCapabilities("session/resume", image)
        if capabilities.get("loadSession") is True:
            return AgentCapabilities("session/load", image)
        raise BackendError("ACP Agent 未声明 session/load 或 session/resume，不能保证任务续办")

    async def open_session(
        self, session_id: str | None, capabilities: AgentCapabilities, server: Mapping[str, object]
    ) -> str:
        """每次连接重新提供本轮 MCP 接入，仅首次新建会话。"""
        params: dict[str, object] = {"cwd": str(self._cwd), "mcpServers": [server]}
        method = "session/new"
        if session_id is not None:
            if not isinstance(session_id, str) or not session_id.strip():
                raise BackendError("指定的 ACP 会话标识无效")
            method = capabilities.restore
            params["sessionId"] = session_id
        response = await self._request(method, params)
        # v1 的 load、resume 成功时允许不再返回 sessionId。
        actual = response.get("sessionId", session_id)
        if not isinstance(actual, str) or not actual.strip() or len(actual) > 2048:
            raise BackendError("ACP Agent 缺少有效会话标识")
        if session_id is not None and actual != session_id:
            raise BackendError("ACP Agent 返回了与原任务不符的会话")
        return actual

    async def prompt(self, session_id: str, blocks: list[dict[str, str]]) -> dict[str, object]:
        """发起唯一的一次投递，不重试请求。"""
        response = await self._request("session/prompt", {"sessionId": session_id, "prompt": blocks})
        if response.get("sessionId", session_id) != session_id:
            raise BackendError("ACP 返回了其他会话的回合结果")
        return response

    async def cancel(self, session_id: str) -> None:
        """请求停止当前提示，终态仍由原 prompt 请求返回。"""
        await self._send({"method": "session/cancel", "params": {"sessionId": session_id}})
