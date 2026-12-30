"""管理 Codex 子进程的启动、授权监听、诊断采集与关闭。"""

import asyncio
import hashlib
import json
import logging
import os
import subprocess
import threading
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import TYPE_CHECKING

from ..errors import BackendError
from ..observability import TraceSink, trace_emit_safe
from .codex_protocol import AccessBlocked
from .codex_session import StdioSession
from .tools import WorkerTools

if TYPE_CHECKING:
    from ..auth import SiwcAuth


class CodexProcesses:
    """同一个 Worker 的进程共享授权状态和关闭锁。"""

    def __init__(
        self,
        binary: str,
        home: Path,
        workspace: Path,
        tools: WorkerTools | None,
        auth: "SiwcAuth | None",
    ) -> None:
        """记录已核验的启动配置，直到打开连接才创建进程。

        Args:
            binary: Codex CLI 的绝对路径。
            home: SA 专用登录目录。
            workspace: 进程使用的独立工作目录。
            tools: 绑定到当前委派的工具。
            auth: SA 管理的授权客户端，CLI 登录时为空。
        """
        self.binary, self.home, self.workspace = binary, home, workspace
        self._lock = threading.Lock()
        self._closed = False
        self._processes: dict[asyncio.subprocess.Process, asyncio.AbstractEventLoop] = {}
        self.tools = tools
        self.auth = auth

        self._blocked_reason: str | None = None
        self.trace = None
        self.trace_rollout = None

    def _trace_close_rollout(self) -> None:
        """关闭可选的 Trace 采集，清理失败也应允许更换观察者或停止 Worker。"""
        if self.trace_rollout is None:
            return
        try:
            self.trace_rollout.close()
        except Exception as error:  # noqa: BLE001 - 可选观察者的清理失败不能中断 Worker 生命周期。
            logging.getLogger(__name__).debug("关闭 Trace 采集失败（%s）", type(error).__name__)

    def trace_configure(self, trace: TraceSink | None, rollout_root: Path | None = None) -> None:
        """在调度前绑定可选观察器，不修改桌面端配置。

        Args:
            trace: 事件接收器，未启用时可为空。
            rollout_root: 可选的独立采集目录，未提供时不采集原始记录。
        """
        self._trace_close_rollout()
        self.trace = trace
        self.trace_rollout = None
        if rollout_root is not None:
            try:
                factory = getattr(trace, "create_rollout", None)
                if callable(factory):
                    self.trace_rollout = factory(
                        rollout_root, self.binary, forbidden_roots=(self.home, self.workspace, Path.home() / ".codex")
                    )
            except Exception:  # noqa: BLE001 - Optional diagnostics cannot prevent Worker construction.
                trace_emit_safe(trace, "diagnostic.disabled", data={"reason": "rollout_unavailable"})

    def set_tools(self, tools: WorkerTools | None) -> None:
        """在回合之间更新工具，运行中的回合继续使用已绑定的定义。

        Args:
            tools: 宿主提供的工具集合，传入 None 时停用。

        Raises:
            BackendError: App Server 进程仍在运行。
        """
        with self._lock:
            if self._processes:
                raise BackendError("请在执行回合结束后更新 Worker 工具配置")
            self.tools = tools

    def _suspend_auth(self, reason: str) -> None:
        """先中止并发请求，再等待凭据文件锁并持久化暂停状态。

        Args:
            reason: 已确认的授权失效原因。
        """
        self._stop_authorized_processes(reason)
        self.auth.suspend(reason)

    @property
    def auth_restart_required(self) -> bool:
        """检查当前 Runtime 是否因授权错误而停止。

        Returns:
            已观察到授权失效，需要重建 Worker 时为 True。
        """
        with self._lock:
            return self._blocked_reason is not None

    def _stop_authorized_processes(self, reason: str) -> None:
        """禁止后续请求，并通知各事件循环终止使用当前授权的进程。

        Args:
            reason: 此 Worker 停止接收新请求的原因。
        """
        with self._lock:
            self._blocked_reason = reason
            for process, loop in self._processes.items():
                loop.call_soon_threadsafe(self._kill, process)

    async def _watch_authorization(self, check: Callable[[], None]) -> None:
        """监测其他本机进程的退出或授权变更，失败时停止执行，无法收回已送达的请求。

        Args:
            check: 只读校验当前账号和授权版本的回调。
        """
        while True:
            await asyncio.sleep(0.5)
            try:
                await asyncio.to_thread(check)
            except Exception:  # noqa: BLE001 - Any failed authorization check must stop the process.
                # Fail closed even when the credential store cannot be read.
                self._stop_authorized_processes("auth_changed")
                return

    def ensure_running(self) -> None:
        """确认进程管理器仍可接收新请求。

        Raises:
            BackendError: Worker 已关闭或当前授权已失效。
        """
        with self._lock:
            if self._closed:
                raise BackendError("Codex Worker 已停止")
            if self._blocked_reason is not None:
                raise AccessBlocked(self._blocked_reason)

    def _environment(self) -> dict[str, str]:
        """仅继承启动所需的环境变量，访问令牌单独注入。

        Returns:
            指向专用登录和数据库目录的子进程环境。
        """
        keys = (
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
        )
        env = {key: os.environ[key] for key in keys if key in os.environ}
        env.update(CODEX_HOME=str(self.home), CODEX_SQLITE_HOME=str(self.home))
        return env

    async def _authorize_process(
        self,
        env: dict[str, str],
    ) -> tuple[str | None, Callable[[], None] | None]:
        """为当前子进程准备授权，后续检查只保留账号身份和授权版本。

        Args:
            env: 仅传入本次 CLI 的环境变量。

        Returns:
            账号绑定标识和授权检查回调，CLI 自行登录时两者都为空。

        Raises:
            BackendError: 授权凭据缺失或账号已变更。
        """
        if self.auth is None:
            return None, None
        auth = self.auth
        grant = await asyncio.to_thread(auth.access)
        if (
            not isinstance(grant.access_token, str)
            or not grant.access_token
            or not isinstance(grant.registration_id, str)
            or not grant.registration_id
            or not isinstance(grant.subject, str)
            or not grant.subject
        ):
            raise BackendError("SIWC 未返回有效的授权凭据与账号身份")
        account = hashlib.sha256(json.dumps([grant.registration_id, grant.subject]).encode()).hexdigest()
        registration, subject, epoch = grant.registration_id, grant.subject, grant.authorization_epoch

        def check_auth() -> None:
            """按本次授权的账号和版本复核凭据是否仍可用。"""
            auth.check_active(registration, subject, epoch)

        await asyncio.to_thread(check_auth)
        env["ACCESS_TOKEN"] = grant.access_token
        return account, check_auth

    async def _trace_prepare_rollout(self, env: dict[str, str]) -> tuple[Path | None, dict[str, str] | None]:
        """使用不含本次访问令牌的环境准备可选诊断，失败时继续执行。

        Args:
            env: 只在诊断可用时写入采集路径的子进程环境。

        Returns:
            采集目录或诊断不可用的原因，未启用时两者都为空。
        """
        if self.trace_rollout is None:
            return None, None
        try:
            capture = await asyncio.to_thread(self.trace_rollout.prepare, self._environment())
            if capture is not None:
                env["CODEX_ROLLOUT_TRACE_ROOT"] = str(capture)
                return capture, None
            status = self.trace_rollout.status()
            reason = status.get("reason") if isinstance(status, dict) else None
            diagnostic = {
                "reason": reason
                if reason in ("unsupported_cli_version", "capture_unavailable")
                else "capture_unavailable"
            }
            if isinstance(status, dict) and isinstance(status.get("cliVersion"), str):
                diagnostic["cliVersion"] = status["cliVersion"]
            return None, diagnostic
        except Exception:  # noqa: BLE001 - 诊断失败不能中断任务。
            return None, {"reason": "capture_unavailable"}

    async def _initialize_session(self, rpc: StdioSession, *, permission_only: bool) -> None:
        """完成握手，仅在可调用宿主工具的执行回合声明扩展能力。

        Args:
            rpc: 本次启动的 App Server 会话。
            permission_only: 独立的权限解析不开放工具。

        Raises:
            BackendError: 专用 CLI 未使用要求的账号类型登录。
        """
        initialization: dict[str, object] = {
            "clientInfo": {
                "name": "lazyhz-superagent",
                "title": "LazyHz SuperAgent",
                "version": "0.2.0",
            }
        }
        if self.tools is not None and not permission_only:
            initialization["capabilities"] = {"experimentalApi": True}
        await rpc.rpc("initialize", initialization)
        await rpc.send({"method": "initialized"})
        if self.auth is None:
            account_info = (await rpc.rpc("account/read", {"refreshToken": False})).get("account")
            if not isinstance(account_info, dict) or account_info.get("type") != "chatgpt":
                raise BackendError("SA 专用 CLI 未使用 ChatGPT 登录，请在专用目录完成订阅登录")

    @asynccontextmanager
    async def connection(
        self, build_argv: Callable[[], list[str]], *, permission_only: bool = False
    ) -> AsyncIterator[StdioSession]:
        """启动并登记单回合子进程，在退出前清理授权监听和进程。

        Args:
            build_argv: 启动前按本回合用途构造命令行。
            permission_only: 权限解析使用无工具的独立会话。

        Yields:
            已完成协议握手和账户校验的会话。
        """
        self.ensure_running()
        env = self._environment()
        account, check_auth = await self._authorize_process(env)
        self.ensure_running()
        process = None
        watcher = None
        rpc = None
        capture, diagnostic_status = await self._trace_prepare_rollout(env)
        try:
            process = await asyncio.create_subprocess_exec(
                *build_argv(),
                cwd=self.workspace,
                env=env,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                limit=8 * 1024 * 1024,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
            env.pop("ACCESS_TOKEN", None)
            with self._lock:
                if self._closed:
                    raise BackendError("Codex Worker 已停止")
                if self._blocked_reason is not None:
                    raise AccessBlocked(self._blocked_reason)
                self._processes[process] = asyncio.get_running_loop()
            rpc = StdioSession(process, self._suspend_auth if self.auth is not None else None, account, check_auth)
            rpc.trace_rollout_status = diagnostic_status
            await self._initialize_session(rpc, permission_only=permission_only)
            if self.auth is not None:
                await asyncio.to_thread(check_auth)
                watcher = asyncio.create_task(self._watch_authorization(check_auth))
            yield rpc
        finally:
            env.pop("ACCESS_TOKEN", None)
            if watcher is not None:
                watcher.cancel()
                await asyncio.gather(watcher, return_exceptions=True)
            if process is not None:
                with self._lock:
                    self._processes.pop(process, None)
                self._kill(process)
                await process.communicate()
            if capture is not None and rpc is not None and self.trace_rollout is not None:
                try:
                    self.trace_rollout.submit(capture, rpc.trace_scope)
                except Exception:  # noqa: BLE001 - Import failures cannot change task completion.
                    trace_emit_safe(self.trace, "diagnostic.disabled", data={"reason": "rollout_import_unavailable"})

    @staticmethod
    def _kill(process: asyncio.subprocess.Process) -> None:
        """终止仍在运行的子进程，容忍进程在检查后自行退出。

        Args:
            process: 属于当前 Worker 的 App Server 进程。
        """
        if process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass

    def close(self) -> None:
        """停止创建连接，通知各事件循环终止活动进程，随后关闭可选采集器。"""
        with self._lock:
            self._closed = True
            for proc, loop in self._processes.items():
                loop.call_soon_threadsafe(self._kill, proc)
        self._trace_close_rollout()
