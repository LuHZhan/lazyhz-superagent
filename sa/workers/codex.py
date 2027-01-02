"""协调 Codex 执行、权限解析和原生历史的只读核对。"""

import asyncio
import json
import os
from contextlib import AbstractAsyncContextManager
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, cast

from ..errors import BackendError, FatalToolError
from ..observability import TraceSink, trace_emit_safe
from .codex_bindings import CodexBindings
from .codex_process import CodexProcesses
from .codex_protocol import (
    OUTPUT_SCHEMA,
    REPOSITORY_INSTRUCTIONS,
    WORKER_INSTRUCTIONS,
    WORKSPACE_INSTRUCTIONS,
    AccessBlocked,
    HistoryTurn,
    RequestRejected,
    build_turn_text,
    is_final_answer,
    parse_output,
)
from .codex_session import StdioSession
from .codex_tools import build_definitions
from .materials import image_inputs
from .permissions import (
    PERMISSION_INSTRUCTIONS,
    PermissionContext,
    PermissionResult,
    permission_context,
    permission_schema,
    validate_interpretation,
)
from .runtime import (
    DeliveryUncertain,
    SessionRecorder,
    WorkerBinding,
    WorkerInput,
    WorkerOutput,
)
from .tools import ToolDefinition, WorkerTools

if TYPE_CHECKING:
    from ..auth import SiwcAuth


# 禁用原生执行入口；工作区操作只通过显式注册的 SA 工具。
DISABLED_FEATURES = (
    "shell_tool",
    "unified_exec",
    "view_image",
    "image_generation",
    "apps",
    "plugins",
    "hooks",
    "multi_agent",
    "multi_agent_v2",
    "browser_use",
    "computer_use",
    "code_mode",
)


def _turn_timeout(task: WorkerInput, definitions: list[ToolDefinition]) -> int:
    """仅含真实沙箱试跑的编写回合需容纳多次设备导航、采集和调试。"""
    writing = task.get("vacRole") == "writer" and task.get("vacPhase") == "write"
    if writing and any(tool["name"] == "sandbox_run" for tool in definitions):
        return 1800
    return 900 if task.get("ontologyBuild") == "project" or task.get("vacRole") else 300


class CodexWorkerRuntime:
    def __init__(
        self,
        binary: str,
        home: Path,
        workspace: Path,
        tools: WorkerTools | None = None,
        *,
        auth: "SiwcAuth | None" = None,
        model: str | None = None,
        reasoning_effort: str | None = None,
        trace: TraceSink | None = None,
        rollout_root: Path | None = None,
    ) -> None:
        """创建隔离的登录目录与工作目录，实际进程在执行回合时启动。

        Args:
            binary: 独立安装的 Codex CLI。
            home: SA 专用的 Codex 登录与会话目录。
            workspace: App Server 工作目录，不与登录目录重叠。
            tools: 已按委派身份绑定的宿主工具。
            auth: SA 自有认证客户端，显式选择 CLI 认证时为空。
            model: 指定的模型，未配置时由后端选择。
            reasoning_effort: 推理强度，省略时使用模型默认设置。
            trace: 可选的事件观察器。
            rollout_root: 按配置启用的独立原始记录目录。

        Raises:
            ValueError: 程序路径无效或登录和工作目录没有隔离。
        """
        self.binary = str(binary)
        self.home = Path(home).resolve()
        self.workspace = Path(workspace).resolve()
        if os.name == "nt" and (not Path(binary).is_absolute() or Path(binary).suffix.lower() != ".exe"):
            raise ValueError("Windows 下请配置独立安装的 Codex CLI 的 codex.exe 绝对路径")
        if self.home == (Path.home() / ".codex").resolve():
            raise ValueError("请给 SA 设置独立的 Codex 登录目录")
        if self.home.is_relative_to(self.workspace) or self.workspace.is_relative_to(self.home):
            raise ValueError("Codex 登录目录和 Worker 工作目录必须分离")
        self.home.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.workspace.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.auth = auth
        self.model = model
        effort = (reasoning_effort or "").strip()
        self._turn_options = {"effort": effort} if effort else {}
        self.provider = "openai_chatgpt_plan" if auth is not None else "openai"
        self._bindings = CodexBindings(self.home, requires_account=auth is not None)
        self._process = CodexProcesses(self.binary, self.home, self.workspace, tools, auth)
        self.trace_configure(trace, rollout_root)

    @property
    def auth_restart_required(self) -> bool:
        """返回本 Worker 的授权是否已失效。"""
        return self._process.auth_restart_required

    @property
    def tools(self) -> WorkerTools | None:
        """返回本次委派可用的工具，未启用时为空。"""
        return self._process.tools

    def trace_configure(self, trace: TraceSink | None, rollout_root: Path | None = None) -> None:
        """在调度前绑定可选观察器，不修改桌面端配置。

        Args:
            trace: 事件接收器，未启用时可为空。
            rollout_root: 可选的独立采集目录，未提供时不采集原始记录。
        """
        self._process.trace_configure(trace, rollout_root)

    def _trace_bind(self, rpc: StdioSession, task: WorkerBinding, *, permission: bool = False) -> None:
        """按回合用途绑定事件归属，首次绑定时消费诊断状态。

        Args:
            rpc: 已完成握手的连接。
            task: 本次操作的委派身份。
            permission: 权限解析回合使用独立的事件来源。
        """
        if isinstance(rpc, StdioSession):
            rpc.trace_bind(self._process.trace, task, "permission_interpreter" if permission else "worker")
            if rpc.trace_rollout_status is not None:
                trace_emit_safe(
                    self._process.trace,
                    "diagnostic.status",
                    **rpc.trace_scope,
                    source="codex_rollout",
                    data=rpc.trace_rollout_status,
                )
                rpc.trace_rollout_status = None

    def set_tools(self, tools: WorkerTools | None) -> None:
        """在回合之间更新工具，运行中的回合继续使用已绑定的定义。

        Args:
            tools: 宿主提供的工具集合，传入 None 时停用。

        Raises:
            BackendError: App Server 进程仍在运行。
        """
        self._process.set_tools(tools)

    def _argv(self, *, permission_only: bool = False) -> list[str]:
        """构造隔离的 App Server 启动参数，按认证与回合用途限制可用能力。

        Args:
            permission_only: 权限解析时关闭执行工具宿主。

        Returns:
            传给独立子进程的参数数组，不含访问令牌。
        """
        args = [
            self.binary,
            "app-server",
            "--listen",
            "stdio://",
            "--strict-config",
            "-c",
            f'model_provider="{self.provider}"',
            "-c",
            'web_search="disabled"',
            "-c",
            "mcp_servers={}",
            "--enable",
            "skip_host_skill_discovery",
        ]
        if self.auth is not None:
            # 整体替换服务商配置，防止已有设置为本次凭据指定其他 URL、请求头或认证方式。
            args.extend(
                (
                    "-c",
                    (
                        "model_providers.openai_chatgpt_plan={"
                        'name="ChatGPT plan",base_url="https://api.openai.com/v1",'
                        'env_key="ACCESS_TOKEN",wire_api="responses",requires_openai_auth=false,'
                        "supports_websockets=false,request_max_retries=0,stream_max_retries=0}"
                    ),
                    "-c",
                    (
                        'otel={exporter="none",metrics_exporter="none",trace_exporter="none",'
                        "log_user_prompt=false,log_agent_responses=false}"
                    ),
                    "-c",
                    "analytics.enabled=false",
                )
            )
            for feature in ("tool_search", "tool_search_always_defer_mcp_tools", "unbounded_connection_retries"):
                args.extend(("--disable", feature))
        for feature in DISABLED_FEATURES:
            args.extend(("--disable", feature))
        # 当前模型可能指定 code_mode_only，即使关闭 code_mode 也需要工具宿主。
        # 此 V8 宿主仅编排已注册工具；不开放内置 shell、文件或网络工具。
        args.extend(("--enable" if self.tools is not None and not permission_only else "--disable", "code_mode_host"))
        if permission_only:
            # 权限解释和公共领域建模均不应加载工作区指令或其他项目记忆。
            args.extend(
                (
                    "-c",
                    "project_doc_max_bytes=0",
                    "-c",
                    "memories={use_memories=false,generate_memories=false,dedicated_tools=false}",
                )
            )
        return args

    def _connection(self, *, permission_only: bool = False) -> AbstractAsyncContextManager[StdioSession]:
        """按回合用途选择进程启动配置，权限解析始终禁用工具。

        Args:
            permission_only: 是否仅解析权限。

        Returns:
            负责启动、握手和资源回收的连接上下文。
        """
        build_argv = partial(self._argv, permission_only=True) if permission_only else self._argv
        return self._process.connection(build_argv, permission_only=permission_only)

    def run_turn(
        self,
        task: WorkerInput,
        text: str,
        session_id: str | None,
        save_session: SessionRecorder,
    ) -> WorkerOutput:
        """运行一次 Codex 回合，区分启动失败和投递结果不确定。

        Args:
            task: 仅含本轮所需字段的执行输入。
            text: 本轮指令正文。
            session_id: 已有会话，首次执行时为 None。
            save_session: 发送前保存会话、确认后补记回合的回调。

        Returns:
            模型的最终输出或等待宿主处理的仓库请求。

        Raises:
            BackendError: 无法启动、恢复或确认执行会话。
            DeliveryUncertain: 输入可能已送达，禁止自动重发。
        """
        try:
            return asyncio.run(self._run_turn(task, text, session_id, save_session))
        except (TimeoutError, EOFError, OSError, ValueError, TypeError, KeyError, AttributeError) as error:
            raise BackendError("无法启动或恢复 Codex 执行会话，请核对独立 CLI、登录及协议") from error

    def interpret_permissions(
        self,
        task: WorkerBinding,
        context: PermissionContext,
        save_session: SessionRecorder,
    ) -> PermissionResult:
        """在独立、无工具的会话中解释权限指令。

        Args:
            task: 只包含委派身份的输入。
            context: 需要校验和冻结的解析上下文。
            save_session: 保存权限会话和原生回合的回调。

        Returns:
            经协议校验、等待 SA 结合当前任务复核的意图。

        Raises:
            BackendError: 会话启动或权限解析失败。
        """
        frozen = permission_context(context)
        try:
            return asyncio.run(self._interpret_permissions(task, frozen, save_session))
        except (TimeoutError, EOFError, OSError, ValueError, TypeError, KeyError, AttributeError) as error:
            raise BackendError("无法启动权限意图解析，请核对独立 CLI、授权及协议") from error

    async def _interpret_permissions(
        self,
        task: WorkerBinding,
        context: PermissionContext,
        save_session: SessionRecorder,
    ) -> PermissionResult:
        """在独立只读会话中解析权限，先固定上下文和会话，再发送一次输入。

        Args:
            task: 仅包含委派身份的绑定。
            context: 已校验的用户指令和仓库范围。
            save_session: 记录发送前会话和接收回执的回调。

        Returns:
            按本次上下文核验的权限决定。

        Raises:
            BackendError: 会话隔离、服务商或授权校验失败。
            DeliveryUncertain: 无法确定已发送输入的处理结果。
        """
        async with self._connection(permission_only=True) as rpc:
            self._trace_bind(rpc, task, permission=True)
            options = {
                "cwd": str(self.workspace),
                "modelProvider": self.provider,
                "sandbox": "read-only",
                "approvalPolicy": "never",
                "developerInstructions": PERMISSION_INSTRUCTIONS,
            }
            if self.model:
                options["model"] = self.model
            # 永远新建权限线程，不把执行线程的 BUG、代码、工具结果当作授权依据。
            opened = await rpc.rpc("thread/start", options)
            thread_id = opened["thread"]["id"]
            if not isinstance(thread_id, str) or not thread_id or thread_id == task.get("threadId"):
                raise BackendError("权限解析必须使用独立的原生会话")
            if opened.get("modelProvider") != self.provider:
                raise BackendError("权限解析返回了不匹配的 provider")
            servers = await rpc.rpc("mcpServerStatus/list", {"threadId": thread_id, "limit": 1})
            if servers.get("data") != [] or servers.get("nextCursor"):
                raise BackendError("权限解析会话不得接入 MCP 工具")
            self._bindings.check_account(task, thread_id, rpc.account, create=True)
            self._bindings.remember_permission(task, thread_id, context)
            save_session(thread_id)
            self._process.ensure_running()
            if rpc.check_auth is not None:
                await asyncio.to_thread(rpc.check_auth)
            try:
                async with asyncio.timeout(180):
                    started = await rpc.rpc(
                        "turn/start",
                        {
                            "threadId": thread_id,
                            "input": [
                                {"type": "text", "text": json.dumps(context, ensure_ascii=False), "text_elements": []}
                            ],
                            "outputSchema": permission_schema(context),
                            **self._turn_options,
                        },
                    )
                    turn_id = started["turn"]["id"]
                    if not isinstance(turn_id, str) or not turn_id:
                        raise ValueError("缺少权限解析 Turn ID")
                    save_session(thread_id, turn_id)
                    return await rpc.output(
                        thread_id, turn_id, parse_output=lambda text: validate_interpretation(context, json.loads(text))
                    )
            except AccessBlocked as error:
                raise DeliveryUncertain(f"{error} 已保留权限解析会话和投递记录，请核对原回合。") from error
            except (RequestRejected, DeliveryUncertain):
                raise
            except Exception as error:
                raise DeliveryUncertain("权限解析输入已发送，但未取得可核验的完整意图；原输入不会自动重发") from error

    def read_permissions(self, task: WorkerBinding, session_id: str, turn_id: str) -> PermissionResult | None:
        """按原会话冻结的上下文核对权限决定，不恢复执行或重发。

        Args:
            task: 任务及原委派身份。
            session_id: 解析会话标识。
            turn_id: 本次待核对的解析回合。

        Returns:
            已校验的决定，历史不完整或没有最终答复时为 None。

        Raises:
            BackendError: 本地记录与任务不匹配或无法读取历史。
        """
        try:
            context = self._bindings.get_permission_context(task, session_id)
            return asyncio.run(self._read_permissions(task, session_id, turn_id, context))
        except (TimeoutError, EOFError, OSError, ValueError, TypeError, KeyError, AttributeError) as error:
            raise BackendError("无法核对权限解析历史，请保留原任务与投递记录") from error

    def _find_history_turn(
        self,
        history: dict[str, object],
        session_id: str,
        turn_id: str,
    ) -> HistoryTurn | None:
        """先核对会话和服务商，再要求目标回合唯一，避免恢复其他投递的结果。

        Args:
            history: thread/read 返回的原生历史。
            session_id: 绑定到任务的会话。
            turn_id: 原投递确认的回合编号。

        Returns:
            唯一匹配的回合，归属或数量不符时返回 None。完整性由调用方按用途判断。

        Raises:
            TypeError: 历史缺少有效会话或回合列表。
        """
        thread = history.get("thread")
        if not isinstance(thread, dict):
            raise TypeError("会话历史缺少 thread")
        if thread.get("id") != session_id or thread.get("modelProvider") != self.provider:
            return None
        turns = thread.get("turns")
        if not isinstance(turns, list) or not all(isinstance(item, dict) for item in turns):
            raise TypeError("会话历史缺少有效的回合列表")
        matches = [item for item in turns if item.get("id") == turn_id]
        return cast(HistoryTurn, matches[0]) if len(matches) == 1 else None

    async def _read_permissions(
        self,
        task: WorkerBinding,
        session_id: str,
        turn_id: str,
        context: PermissionContext,
    ) -> PermissionResult | None:
        """在独立连接中读取已完成的权限回合，按原上下文重新校验。

        Args:
            task: 原任务及委派身份。
            session_id: 原生会话标识。
            turn_id: 需要唯一匹配的原生回合。
            context: 原权限会话保存的用户指令和仓库范围。

        Returns:
            核验后的决定，历史不完整或没有最终答复时为 None。
        """
        async with self._connection(permission_only=True) as rpc:
            self._trace_bind(rpc, task, permission=True)
            self._bindings.check_account(task, session_id, rpc.account)
            history = await rpc.rpc("thread/read", {"threadId": session_id, "includeTurns": True})
        turn = self._find_history_turn(history, session_id, turn_id)
        if turn is None:
            return None
        if turn.get("status") != "completed" or turn.get("itemsView", "full") != "full":
            return None
        for item in reversed(turn["items"]):
            if is_final_answer(item):
                return validate_interpretation(context, json.loads(item.get("text")))
        return None

    async def _open_thread(
        self,
        rpc: StdioSession,
        session_id: str | None,
        instructions: str,
        definitions: list[ToolDefinition],
    ) -> str:
        """新建或恢复只读会话，检查会话归属、订阅模式与 MCP 状态。

        Args:
            rpc: 已完成初始化的 App Server 连接。
            session_id: 要恢复的会话，首次调用时为空。
            instructions: 对应本轮职责的开发者指令。
            definitions: 仅可在新建会话时注册的工具。

        Returns:
            经核验的原生会话 ID。

        Raises:
            BackendError: 会话、订阅模式或 MCP 隔离不符合要求。
        """
        options = {
            "cwd": str(self.workspace),
            "modelProvider": self.provider,
            "sandbox": "read-only",
            "approvalPolicy": "never",
            "developerInstructions": instructions,
        }
        if self.model:
            options["model"] = self.model
        if session_id:
            options["threadId"] = session_id
        elif definitions:
            options["dynamicTools"] = definitions
        opened = await rpc.rpc("thread/resume" if session_id else "thread/start", options)
        thread_id = opened["thread"]["id"]
        if not isinstance(thread_id, str) or not thread_id or (session_id and session_id != thread_id):
            raise BackendError("Codex 回传的执行会话与当前委派不符")
        if opened.get("modelProvider") != self.provider:
            raise BackendError("Codex 回传的 provider 与当前订阅接入模式不匹配")
        servers = await rpc.rpc("mcpServerStatus/list", {"threadId": thread_id, "limit": 1})
        if servers.get("data") != [] or servers.get("nextCursor"):
            raise BackendError("Worker 会话带有 MCP 接入，请使用仅用于 BUG 问答的干净配置")
        return thread_id

    async def _run_turn(
        self,
        task: WorkerInput,
        text: str,
        session_id: str | None,
        save_session: SessionRecorder,
    ) -> WorkerOutput:
        """核对绑定后发送一次输入，在会话创建和回合确认时分别保存回执。

        Args:
            task: 当前调用的独立输入。
            text: 本轮指令或补充正文。
            session_id: 待恢复会话，首次执行时为空。
            save_session: 任务服务提供的持久化回调。

        Returns:
            本轮输出或待任务服务处理的申请。

        Raises:
            BackendError: 会话校验失败或后端明确拒绝。
            DeliveryUncertain: 发起回合后无法核对执行结果。
        """
        tools = self.tools
        definitions = build_definitions(task, tools)
        if session_id:
            self._bindings.check_tools(task, session_id, definitions)
        # 只向模型提供职责信息，宿主路径、远端与分支始终由 SA 解析。
        catalog = [
            {key: repo[key] for key in ("id", "description", "role") if key in repo}
            for repo in task.get("repositoryCatalog", [])
        ]
        instructions = REPOSITORY_INSTRUCTIONS if catalog else WORKER_INSTRUCTIONS
        schema = OUTPUT_SCHEMA
        if tools is not None:
            instructions = WORKSPACE_INSTRUCTIONS
        elif catalog:
            schema = {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "kind": {"type": "string", "enum": ["question", "result", "repository_request"]},
                    "text": {"type": "string"},
                    "repository_id": {"enum": [None] + [repo["id"] for repo in catalog], "type": ["string", "null"]},
                },
                "required": ["kind", "text", "repository_id"],
            }
        if task.get("verificationPrompt"):
            instructions = task["verificationPrompt"]
        build = task.get("ontologyBuild")
        connection = self._connection(permission_only=True) if build == "domain" else self._connection()
        async with connection as rpc:
            self._trace_bind(rpc, task)
            if session_id:
                self._bindings.check_account(task, session_id, rpc.account)
            thread_id = await self._open_thread(rpc, session_id, instructions, definitions)
            if not session_id:
                self._bindings.check_account(task, thread_id, rpc.account, create=True)
                self._bindings.remember_tools(task, thread_id, definitions)
            save_session(thread_id)
            content = build_turn_text(task, text, catalog, resuming=bool(session_id))
            inputs = [{"type": "text", "text": content, "text_elements": []}, *image_inputs(task)]
            self._process.ensure_running()
            if rpc.check_auth is not None:
                await asyncio.to_thread(rpc.check_auth)
            seconds = _turn_timeout(task, definitions)
            deadline = asyncio.timeout(seconds)
            try:
                async with deadline:
                    started = await rpc.rpc(
                        "turn/start",
                        {
                            "threadId": thread_id,
                            "input": inputs,
                            "outputSchema": schema,
                            **self._turn_options,
                        },
                    )
                    turn_id = started["turn"]["id"]
                    if not isinstance(turn_id, str) or not turn_id:
                        raise ValueError("缺少 Codex Turn ID")
                    save_session(thread_id, turn_id)
                    return await rpc.output(thread_id, turn_id, task=task, tools=tools, definitions=definitions)
            except AccessBlocked as error:
                raise DeliveryUncertain(f"{error} 已保留执行会话和投递记录，请核对原回合。") from error
            except (RequestRejected, DeliveryUncertain, FatalToolError):
                raise
            except Exception as error:
                if deadline.expired():
                    raise DeliveryUncertain(
                        f"Codex 回合超过 {seconds} 秒，未取得完整结果。请核对原会话和已执行的操作，避免重复执行"
                    ) from error
                raise DeliveryUncertain("已向 Codex 发送输入，未取得完整回合结果，请核对原会话") from error

    def read_turn(self, task: WorkerInput, session_id: str, turn_id: str) -> WorkerOutput | None:
        """只读核对原回合，必要时恢复已持久化的宿主工具申请。

        Args:
            task: 原任务及委派身份。
            session_id: 原会话标识。
            turn_id: 原投递回合。

        Returns:
            确认的执行结果，无法确定时返回 None。

        Raises:
            BackendError: 无法读取或核验会话历史。
        """
        try:
            return asyncio.run(self._read_turn(task, session_id, turn_id))
        except (TimeoutError, EOFError, OSError, ValueError, TypeError, KeyError, AttributeError) as error:
            raise BackendError("无法核对 Codex 会话历史，请稍后重试") from error

    def confirm_interrupted(self, task: WorkerInput, session_id: str, turn_id: str) -> bool:
        """用户明确请求重试后，只读核验中断回合是否仅含用户输入。

        Args:
            task: 原任务及会话绑定。
            session_id: 待核对的原生会话。
            turn_id: 用户明确确认的原生回合。

        Returns:
            历史明确标记为完整且未发现任何执行动作时为 True。

        Raises:
            BackendError: 无法取得有效的会话历史。
        """
        if task.get("threadId") != session_id or not session_id or not turn_id:
            return False
        try:
            return asyncio.run(self._confirm_interrupted(task, session_id, turn_id))
        except (TimeoutError, EOFError, OSError, ValueError, TypeError, KeyError, AttributeError) as error:
            raise BackendError("无法确认原回合已中断且没有执行动作，原输入不会重新发送") from error

    async def _confirm_interrupted(self, task: WorkerInput, session_id: str, turn_id: str) -> bool:
        """只读核对显式重试依据，缺失完整性标识时拒绝确认。

        Args:
            task: 原任务及委派身份。
            session_id: 原生会话标识。
            turn_id: 需要唯一匹配的原生回合。

        Returns:
            完整回合已中断、没有错误且历史仅含用户消息时为 True。
        """
        async with self._connection() as rpc:
            self._trace_bind(rpc, task)
            self._bindings.check_account(task, session_id, rpc.account)
            history = await rpc.rpc("thread/read", {"threadId": session_id, "includeTurns": True})
        turn = self._find_history_turn(history, session_id, turn_id)
        if turn is None:
            return False
        items = turn.get("items")
        return (
            turn.get("status") == "interrupted"
            and turn.get("itemsView") == "full"
            and turn.get("error") is None
            and isinstance(items, list)
            and bool(items)
            and all(isinstance(item, dict) and item.get("type") == "userMessage" for item in items)
        )

    async def _read_turn(self, task: WorkerInput, session_id: str, turn_id: str) -> WorkerOutput | None:
        """读取完成回合的最终答复，必要时核对已经落库的工作区申请。

        Args:
            task: 原任务及委派身份。
            session_id: 原生会话标识。
            turn_id: 需要唯一匹配的原生回合。

        Returns:
            可核验的业务输出或待处理申请，依据不足时返回 None。

        Raises:
            ValueError: 答复或恢复的申请不符合 Worker 契约。
        """
        async with self._connection() as rpc:
            self._trace_bind(rpc, task)
            self._bindings.check_account(task, session_id, rpc.account)
            history = await rpc.rpc("thread/read", {"threadId": session_id, "includeTurns": True})
        turn = self._find_history_turn(history, session_id, turn_id)
        if turn is None:
            return None
        if turn.get("status") not in ("completed", "interrupted") or turn.get("itemsView", "full") != "full":
            return None
        if turn["status"] == "completed":
            for item in reversed(turn["items"]):
                if is_final_answer(item):
                    return parse_output(item.get("text"))
        # 原生中断与申请发布之间可能发生崩溃，只能恢复同一会话、同一回合的已保存申请。
        recover = getattr(self.tools, "recover_deferred", None)
        if recover is not None:
            output = await asyncio.to_thread(recover, task, session_id, turn_id)
            if output is not None and not isinstance(output, WorkerOutput):
                raise ValueError("恢复工作区请求必须返回 WorkerOutput 或 None")
            return output
        return None

    def close(self) -> None:
        """停止启动新回合，并关闭当前委派的所有子进程。"""
        self._process.close()
