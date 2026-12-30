"""管理单个 App Server 连接的 stdio 消息、回合事件与诊断记录。"""

import asyncio
import json
from collections import deque
from collections.abc import Callable

from ..observability import TraceSink, trace_emit_safe, trace_isolate
from .codex_protocol import (
    AccessBlocked,
    RequestRejected,
    get_auth_problem,
    is_final_answer,
)
from .codex_protocol import parse_output as parse_worker_output
from .codex_tools import TurnTools
from .permissions import PermissionResult
from .runtime import (
    DeliveryUncertain,
    WorkerBinding,
    WorkerInput,
    WorkerOutput,
)
from .tools import ToolDefinition, WorkerTools


class StdioSession:
    def __init__(
        self,
        process: asyncio.subprocess.Process,
        on_auth_error: Callable[[str], None] | None = None,
        account: str | None = None,
        check_auth: Callable[[], None] | None = None,
    ) -> None:
        """保存当前进程的连接与认证回调，协议事件的缓冲区由本连接独占。

        Args:
            process: 与 SA 通过标准输入输出通信的 App Server 进程。
            on_auth_error: 收到明确授权错误后的暂停回调，未启用时为空。
            account: 本次授权绑定的账号标识。
            check_auth: 发起回合前再次核对授权的回调。
        """
        self.process = process
        self.on_auth_error = on_auth_error
        self.account = account
        self.check_auth = check_auth
        self.next_id = 0
        self.early_events: deque[dict[str, object]] = deque()
        self._write_lock = asyncio.Lock()
        # 观察器不参与 RPC、授权或工具执行；握手完成后才绑定 Task。
        self.trace: TraceSink | None = None
        self.trace_scope: dict[str, str | None] = {}
        self._trace_pending: dict[int | str, str] = {}
        self._trace_tools: dict[int | str, dict[str, object]] = {}
        self.trace_rollout_status: dict[str, str] | None = None

    def trace_bind(self, trace: TraceSink | None, task: WorkerBinding, component: str) -> None:
        """为当前连接设置观察器和后续消息的事件归属。

        Args:
            trace: 接收协议事件的观察器，未启用时为空。
            task: 提供任务和运行标识的输入。
            component: 执行或权限解析组件名。
        """
        self.trace = trace
        self.trace_scope = {"task_id": task.get("id"), "run_id": task.get("runId"), "component": component}

    def _trace_event(self, kind: str, data: dict[str, object], params: dict[str, object] | None = None) -> None:
        """在回合范围内记录已筛选的协议事件。

        Args:
            kind: 事件类别。
            data: 允许写入 Trace 的字段。
            params: 可选的原生会话、回合及消息标识。
        """
        params = params or {}
        scope = dict(self.trace_scope)
        for name, key in (("session_id", "threadId"), ("turn_id", "turnId"), ("item_id", "itemId")):
            if isinstance(params.get(key), str):
                scope[name] = params[key]
        trace_emit_safe(self.trace, kind, **scope, data=data, source="codex_app_server")

    @staticmethod
    def _trace_error(message: dict[str, object]) -> dict[str, str]:
        """只提取错误类别，避免记录服务商返回的私有内容。

        Args:
            message: 含错误信息的协议消息。

        Returns:
            授权错误类别，无法识别时标为执行错误。
        """
        return {"category": get_auth_problem(message) or "execution_error"}

    def _trace_observe(self, message: dict[str, object], *, outgoing: bool) -> None:
        """只记录允许的协议字段，排除认证 RPC 和未识别的消息。

        Args:
            message: 与 App Server 交换的单条消息。
            outgoing: 为 True 时表示由 SA 发送。
        """
        if self.trace is None or not self.trace_scope:
            return
        with trace_isolate("codex.protocol"):
            self._trace_observe_message(message, outgoing=outgoing)

    def _trace_observe_message(self, message: dict[str, object], *, outgoing: bool) -> None:
        """按传输方向和请求 ID 区分请求、回执与异步事件。

        Args:
            message: 已解码的 App Server 消息。
            outgoing: 是否由 SA 发送。
        """
        method = message.get("method")
        params = message.get("params")
        request_id = message.get("id")
        if outgoing and method in ("thread/start", "thread/resume", "thread/read", "turn/start", "turn/interrupt"):
            keys = (
                "threadId",
                "turnId",
                "input",
                "developerInstructions",
                "baseInstructions",
                "dynamicTools",
                "model",
                "modelProvider",
                "cwd",
                "sandbox",
                "approvalPolicy",
                "outputSchema",
                "includeTurns",
            )
            selected = {key: params[key] for key in keys if key in params}
            self._trace_pending[request_id] = method
            if isinstance(params.get("threadId"), str):
                self.trace_scope["session_id"] = params["threadId"]
            self._trace_event("protocol.send", {"method": method, "params": selected}, params)
            return
        if outgoing and method is None and request_id in self._trace_tools:
            tool = self._trace_tools.pop(request_id)
            result = message.get("result")
            self._trace_event(
                "tool.result",
                {
                    "tool": tool.get("tool"),
                    "callId": tool.get("callId"),
                    "result": result if isinstance(result, dict) else {"success": False},
                },
                tool,
            )
            return
        if outgoing:
            return
        if method is None and request_id in self._trace_pending:
            requested = self._trace_pending.pop(request_id)
            if "error" in message:
                self._trace_event("protocol.error", {"method": requested, "error": self._trace_error(message)})
                return
            result = message.get("result", {})
            thread = result.get("thread", {})
            turn = result.get("turn", {})
            if isinstance(thread.get("id"), str):
                self.trace_scope["session_id"] = thread["id"]
            if isinstance(turn.get("id"), str):
                self.trace_scope["turn_id"] = turn["id"]
            data = {
                "method": requested,
                "sessionId": self.trace_scope.get("session_id"),
                "turnId": self.trace_scope.get("turn_id"),
                "status": turn.get("status"),
            }
            kind = {
                "thread/read": "session.history",
                "turn/start": "turn.accepted",
                "turn/interrupt": "protocol.ack",
            }.get(requested, "session.opened")
            self._trace_event(kind, data)
            return
        if isinstance(params, dict):
            self._trace_observe_event(message, params)

    def _trace_observe_event(self, message: dict[str, object], params: dict[str, object]) -> None:
        """只记录可观察事件的允许字段，保留后续工具回执需要的关联信息。

        Args:
            message: 收到的协议事件。
            params: 已确认是对象的事件参数。
        """
        method = message.get("method")
        request_id = message.get("id")
        allowed = {
            "turn/started",
            "turn/completed",
            "turn/plan/updated",
            "turn/diff/updated",
            "item/started",
            "item/completed",
            "item/tool/call",
            "item/agentMessage/delta",
            "item/plan/delta",
            "item/reasoning/summaryTextDelta",
            "item/reasoning/summaryPartAdded",
            "item/reasoning/textDelta",
            "item/commandExecution/outputDelta",
            "thread/tokenUsage/updated",
            "item/commandExecution/requestApproval",
            "item/fileChange/requestApproval",
            "error",
        }
        if method not in allowed:
            return
        selected = {
            key: params[key]
            for key in (
                "threadId",
                "turnId",
                "itemId",
                "callId",
                "tool",
                "arguments",
                "delta",
                "text",
                "summaryIndex",
                "contentIndex",
                "plan",
                "explanation",
                "diff",
                "tokenUsage",
                "command",
                "cwd",
                "reason",
                "willRetry",
            )
            if key in params
        }
        turn = params.get("turn")
        if isinstance(turn, dict):
            selected["turn"] = {key: turn[key] for key in ("id", "status") if key in turn}
            if turn.get("error"):
                selected["turn"]["error"] = self._trace_error(message)
            if isinstance(turn.get("id"), str):
                selected["turnId"] = turn["id"]
        item = params.get("item")
        if isinstance(item, dict):
            selected["item"] = {
                key: item[key]
                for key in (
                    "id",
                    "type",
                    "text",
                    "phase",
                    "summary",
                    "content",
                    "command",
                    "cwd",
                    "status",
                    "aggregatedOutput",
                    "exitCode",
                    "durationMs",
                    "changes",
                    "tool",
                    "arguments",
                    "result",
                    "success",
                    "contentItems",
                    "server",
                )
                if key in item
            }
            if item.get("error"):
                selected["item"]["error"] = {"category": "tool_error"}
            if isinstance(item.get("id"), str):
                selected["itemId"] = item["id"]
        if method == "error":
            selected = {key: params[key] for key in ("threadId", "turnId", "willRetry") if key in params}
            selected["error"] = self._trace_error(message)
        # 只缓存关联回执所需的标识，参数保留在有大小限制的事件中。
        if method == "item/tool/call" and request_id is not None and len(self._trace_tools) < 512:
            self._trace_tools[request_id] = {key: selected.get(key) for key in ("threadId", "turnId", "callId", "tool")}
        self._trace_event("protocol.receive", {"method": method, "params": selected}, selected)

    async def send(self, value: dict[str, object]) -> None:
        """串行写入完整消息，防止并发工具回执互相穿插。

        Args:
            value: 发往 App Server 的单条 JSON 消息。
        """
        async with self._write_lock:
            self.process.stdin.write(json.dumps(value, ensure_ascii=False).encode("utf-8") + b"\n")
            await self.process.stdin.drain()
        self._trace_observe(value, outgoing=True)

    async def receive(self) -> dict[str, object]:
        """从标准输出读取一条消息，发现已确认的授权错误时先暂停再退出。

        Returns:
            本次收到的协议对象。

        Raises:
            EOFError: 后端已关闭输出流。
            TypeError: 收到的 JSON 根节点不是对象。
            AccessBlocked: 授权被暂停，本连接不再继续投递。
        """
        line = await self.process.stdout.readline()
        if not line:
            raise EOFError("App Server 已关闭 stdio")
        message = json.loads(line)
        if not isinstance(message, dict):
            raise TypeError("无效的 App Server 消息")
        self._trace_observe(message, outgoing=False)
        reason = get_auth_problem(message) if self.on_auth_error is not None else None
        if reason is not None:
            await asyncio.to_thread(self.on_auth_error, reason)
            raise AccessBlocked(reason)
        return message

    async def reject_request(self, message: dict[str, object]) -> None:
        """按原请求编号拒绝未登记的工具或审批请求。

        Args:
            message: App Server 发来的请求。
        """
        await self.send(
            {
                "id": message["id"],
                "error": {
                    "code": -32601,
                    "message": "SA 不接受未注册工具或执行审批请求",
                },
            }
        )

    def buffer(self, message: dict[str, object]) -> None:
        """暂存早于回合确认到达的事件，等待取得回合标识。

        Args:
            message: 需要稍后按顺序处理的协议消息。

        Raises:
            ValueError: 未确认事件超过缓冲上限。
        """
        if len(self.early_events) >= 256:
            raise ValueError("App Server 在确认回合前发出过多事件")
        self.early_events.append(message)

    async def rpc(self, method: str, params: dict[str, object]) -> dict[str, object]:
        """等待当前请求的回执，暂存先于 turn/start 确认到达的工具调用和完成事件。

        Args:
            method: App Server 方法名。
            params: 该方法的请求参数。

        Returns:
            与本次请求 ID 唯一对应的结果对象。

        Raises:
            RequestRejected: 后端明确拒绝请求。
            ValueError: 回执格式不符或提前到达的事件过多。
            TimeoutError: 在等待期限内未取得回执。
        """
        self.next_id += 1
        request_id = self.next_id
        async with asyncio.timeout(30):
            await self.send({"id": request_id, "method": method, "params": params})
            while True:
                msg = await self.receive()
                if "id" in msg and "method" in msg:
                    if method == "turn/start" and msg["method"] == "item/tool/call":
                        self.buffer(msg)
                    else:
                        await self.reject_request(msg)
                    continue
                if msg.get("id") == request_id and "method" not in msg:
                    if "error" in msg:
                        raise RequestRejected(f"Codex 拒绝了 {method} 请求，请检查专用 CLI 的配置和登录状态")
                    if not isinstance(msg.get("result"), dict):
                        raise ValueError("无效的 RPC 返回值")
                    return msg["result"]
                if method == "turn/start" and msg.get("method") in ("item/completed", "turn/completed"):
                    self.buffer(msg)

    async def output(
        self,
        thread_id: str,
        turn_id: str,
        *,
        task: WorkerInput | None = None,
        tools: WorkerTools | None = None,
        definitions: list[ToolDefinition] | None = None,
        parse_output: Callable[[str | None], WorkerOutput | PermissionResult] = parse_worker_output,
    ) -> WorkerOutput | PermissionResult:
        """由单一读取循环处理回合事件，工具串行执行，重复调用复用首次回执。

        Args:
            thread_id: 当前原生会话。
            turn_id: 已确认接收输入的回合。
            task: 工具所属任务，纯文本解析可省略。
            tools: 已绑定的宿主工具。
            definitions: 本轮允许的工具定义。
            parse_output: 按执行或权限解析契约读取最终答复。

        Returns:
            校验过的答复，或回合停止后待处理的仓库申请。

        Raises:
            DeliveryUncertain: 已接收输入但回合没有正常完成。
            FatalToolError: 必须终止当前回合的工具错误。
        """
        answer = None
        terminal: str | None = None
        turn_tools = TurnTools(thread_id, turn_id, task, tools, definitions)
        interrupt_sent = False
        calls: set[asyncio.Task[None]] = set()
        reader: asyncio.Task[dict[str, object]] | None = None

        try:
            while True:
                if turn_tools.deferred is not None and not interrupt_sent and terminal is None:
                    self.next_id += 1
                    await self.send(
                        {
                            "id": self.next_id,
                            "method": "turn/interrupt",
                            "params": {"threadId": thread_id, "turnId": turn_id},
                        }
                    )
                    interrupt_sent = True
                if terminal is not None and not calls:
                    if turn_tools.deferred is not None and terminal in ("completed", "interrupted"):
                        return turn_tools.deferred
                    if terminal != "completed":
                        raise DeliveryUncertain(
                            "Codex 已接收输入，本回合中断或失败。已保留原会话和回合 ID，请核对历史；原输入不会自动重发。"
                        )
                    return parse_output(answer)
                if self.early_events:
                    msg = self.early_events.popleft()
                else:
                    if reader is None and terminal is None:
                        reader = asyncio.create_task(self.receive())
                    waiting = calls | ({reader} if reader is not None else set())
                    done, _ = await asyncio.wait(waiting, return_when=asyncio.FIRST_COMPLETED)
                    for call in done & calls:
                        calls.remove(call)
                        call.result()
                    if reader is None or reader not in done:
                        continue
                    msg = reader.result()
                    reader = None
                if "id" in msg and "method" in msg:
                    if msg["method"] == "item/tool/call":
                        calls.add(asyncio.create_task(turn_tools.execute(msg, self.send)))
                    else:
                        await self.reject_request(msg)
                    continue
                params = msg.get("params", {})
                if not isinstance(params, dict) or params.get("threadId") != thread_id:
                    continue
                if msg.get("method") == "item/completed" and params.get("turnId") == turn_id:
                    item = params["item"]
                    if is_final_answer(item):
                        answer = item.get("text")
                if msg.get("method") == "turn/completed" and params["turn"]["id"] == turn_id:
                    terminal = params["turn"]["status"]
                    turn_tools.closing = terminal is not None
        finally:
            turn_tools.closing = True
            if reader is not None:
                reader.cancel()
                await asyncio.gather(reader, return_exceptions=True)
            await turn_tools.finish(calls)
