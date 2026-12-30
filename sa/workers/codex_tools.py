"""校验回合工具定义，按会话和回合隔离并发调用及关闭操作。"""

import asyncio
import base64
import json
from collections.abc import Awaitable, Callable
from typing import TypedDict

from ..errors import BackendError, FatalToolError
from .runtime import (
    WorkerInput,
    WorkerOutput,
    WorkerToolDeferred,
)
from .tools import ToolDefinition, WorkerTools


def build_definitions(task: WorkerInput, tools: WorkerTools | None) -> list[ToolDefinition]:
    """检查工具名称和参数定义并复制本轮注册表，避免回调修改已注册内容。

    Args:
        task: 工具所属的执行输入。
        tools: 已绑定的宿主工具，省略时不注册工具。

    Returns:
        仅供本回合使用的工具定义副本。

    Raises:
        BackendError: 工具描述不合法或名称重复。
    """
    definitions = tools.definitions(task) if tools is not None else []
    if not isinstance(definitions, list):
        raise BackendError("Worker 工具定义必须是列表")
    names = set()
    for definition in definitions:
        if (
            not isinstance(definition, dict)
            or definition.get("type") != "function"
            or not isinstance(definition.get("name"), str)
            or not definition["name"]
            or not isinstance(definition.get("description"), str)
            or not isinstance(definition.get("inputSchema"), dict)
        ):
            raise BackendError("Worker 工具需提供 function 类型、name、description 和 inputSchema；尚不支持 namespace")
        if definition["name"] in names:
            raise BackendError("Worker 工具名称重复")
        names.add(definition["name"])
    return json.loads(json.dumps(definitions, allow_nan=False))


class _ToolCall(TypedDict):
    """已核对会话、回合与注册范围的工具请求。"""

    tool: str
    arguments: dict[str, object]
    callId: str


class _ToolResponse(TypedDict):
    """按 callId 缓存的 App Server 回执，同一调用重传时复用。"""

    success: bool
    contentItems: list[dict[str, str]]


def _tool_response(
    result: dict[str, object],
    *,
    success: bool,
    images: list[dict[str, str]] | None = None,
) -> _ToolResponse:
    """按协议先放文本结果，再附加验证图片。

    Args:
        result: 可序列化的工具结果或错误。
        success: 工具调用是否成功，待用户决定的申请也算成功受理。
        images: 可选的验证截图。

    Returns:
        可发回 App Server 的工具回执。
    """
    text = json.dumps(result, ensure_ascii=False, allow_nan=False)
    return {"success": success, "contentItems": [{"type": "inputText", "text": text}, *(images or [])]}


async def _call_tool(
    tools: WorkerTools,
    task: WorkerInput,
    params: _ToolCall,
) -> tuple[_ToolResponse, WorkerOutput | None]:
    """在线程中执行宿主工具，转换结果并保留需要交回任务服务的申请。

    Args:
        tools: 当前 Worker 绑定的宿主工具。
        task: 发起工具调用的任务。
        params: 已核对范围且未处理过的调用。

    Returns:
        发给模型的回执，以及需要停止回合后处理的申请，普通调用后者为空。

    Raises:
        FatalToolError: 工具要求终止回合，或测试工具内部异常。
    """
    images = []
    try:
        result = await asyncio.to_thread(tools.call, task, params["tool"], params["arguments"], params["callId"])
        if not isinstance(result, dict):
            raise TypeError("工具必须返回 JSON 对象")
        if (
            task.get("verificationPrompt")
            and params["tool"] in ("device_screenshot", "artifact_read")
            and isinstance(result.get("image"), bytes)
        ):
            # 图片单独传递，不改写工具返回的原始记录。
            encoded = base64.b64encode(result["image"]).decode("ascii")
            result = {key: value for key, value in result.items() if key != "image"}
            images = [{"type": "inputImage", "imageUrl": "data:image/png;base64," + encoded}]
        return _tool_response(result, success=True, images=images), None
    except WorkerToolDeferred as pending:
        output = pending.output
        receipt = {
            "status": "pending",
            "kind": output.kind,
            "text": output.text,
            "repositoryId": output.repository_id,
            "access": output.access,
        }
        return _tool_response(receipt, success=True), output
    except FatalToolError:
        raise
    except (BackendError, ValueError) as error:
        return _tool_response({"error": str(error)}, success=False, images=images), None
    except Exception:  # noqa: BLE001 - 不向模型暴露宿主异常中的路径或凭据。
        if task.get("verificationPrompt"):
            raise FatalToolError("测试工具执行异常") from None
        return _tool_response({"error": "工具执行失败，请核对本地工作区状态"}, success=False, images=images), None


class TurnTools:
    """单个回合的工具调用状态。回执和待审批申请都不能跨回合复用。"""

    def __init__(
        self,
        thread_id: str,
        turn_id: str,
        task: WorkerInput | None,
        tools: WorkerTools | None,
        definitions: list[ToolDefinition] | None,
    ) -> None:
        """固定本次回合允许的工具，按调用编号保存首个回执。

        Args:
            thread_id: 本次允许接受工具请求的原生会话。
            turn_id: 当前原生回合。
            task: 工具绑定的任务，纯文本回合可为空。
            tools: 处理调用的宿主实现。
            definitions: 向后端注册的函数清单。
        """
        self.thread_id = thread_id
        self.turn_id = turn_id
        self.task = task
        self.tools = tools
        self.allowed = {definition["name"] for definition in (definitions or [])}
        self.closing = False
        self.deferred: WorkerOutput | None = None
        self._lock = asyncio.Lock()
        self._seen: dict[str, tuple[str, _ToolResponse]] = {}

    def _validate(self, params: object) -> _ToolCall | None:
        """校验工具是否已注册及请求是否属于当前会话和回合。

        Args:
            params: App Server 传入的原始调用参数。

        Returns:
            有效调用的必要字段，越权或格式无效时返回空值。
        """
        if (
            not isinstance(params, dict)
            or params.get("threadId") != self.thread_id
            or params.get("turnId") != self.turn_id
            or params.get("namespace") is not None
            or not isinstance(params.get("tool"), str)
            or params["tool"] not in self.allowed
            or not isinstance(params.get("arguments"), dict)
            or not isinstance(params.get("callId"), str)
            or not params["callId"]
        ):
            return None
        return _ToolCall(tool=params["tool"], arguments=params["arguments"], callId=params["callId"])

    async def execute(
        self,
        message: dict[str, object],
        send: Callable[[dict[str, object]], Awaitable[None]],
    ) -> None:
        """串行执行并发送回执，重传时仅复用参数一致的首次结果。

        Args:
            message: 需要回复的工具请求。
            send: 当前会话的异步发送方法。

        Raises:
            FatalToolError: 宿主要求立即终止回合。
        """
        params = self._validate(message.get("params"))
        if params is None or self.tools is None or self.task is None:
            await send(
                {
                    "id": message["id"],
                    "result": _tool_response(
                        {"error": "工具未注册，或请求不属于当前会话和回合"},
                        success=False,
                    ),
                }
            )
            return
        call_id = params["callId"]
        signature = json.dumps([params["tool"], params["arguments"]], sort_keys=True, allow_nan=False)
        async with self._lock:
            previous = self._seen.get(call_id)
            if previous:
                signature_before, response = previous
                if signature_before != signature:
                    response = _tool_response({"error": "同一 callId 的参数发生变化"}, success=False)
            else:
                if self.closing or self.deferred is not None:
                    response = _tool_response({"error": "当前回合正在结束，不再执行新的工具操作"}, success=False)
                else:
                    response, self.deferred = await _call_tool(self.tools, self.task, params)
                self._seen[call_id] = (signature, response)
            await send({"id": message["id"], "result": response})

    async def finish(self, calls: set[asyncio.Task[None]]) -> None:
        """释放任务前停止宿主操作，等待全部在途请求退出。

        Args:
            calls: 回合结束时尚未收取结果的工具任务。
        """
        finish = getattr(self.tools, "finish_turn", None)
        try:
            if finish is not None:
                await asyncio.to_thread(finish, self.task)
        finally:
            if calls:
                await asyncio.gather(*calls, return_exceptions=True)
                # 线程可能在第一次停止期间才进入执行器，等待后再停止一次。
                if finish is not None:
                    await asyncio.to_thread(finish, self.task)
