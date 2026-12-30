"""Worker 的回合输入、投递回执、输出和只读恢复契约。"""

from dataclasses import dataclass
from typing import Literal, NotRequired, Protocol, TypedDict

from ..errors import BackendError
from ..sources.trigger import IssueLabel
from .permissions import PermissionContext, PermissionEffects, PermissionResult


class InputImage(TypedDict):
    """只在当前调用中传给后端的已读取图片。"""

    id: str
    mimeType: str
    data: bytes


class AttachmentMetadata(TypedDict):
    """可传给 Worker 的材料元数据，不含下载地址。"""

    id: str
    name: str
    kind: Literal["image", "file"]
    status: Literal["pending", "ready", "unsupported", "failed"]
    mimeType: str | None
    size: int | None
    error: str | None


class RepositoryEntry(TypedDict):
    """Worker 可见的仓库目录项，宿主机路径和远端地址不在其中。"""

    id: str
    description: str
    role: str
    environment: NotRequired[str]


class WorkerPermission(PermissionEffects):
    """当前配置下的有效权限，不携带历史版本号。"""

    repositoryId: str


class RepositoryRequest(TypedDict):
    """传给 Worker 的申请状态，不包含宿主仓库路径。"""

    repositoryId: str
    status: str
    access: NotRequired[str | None]
    grantedAccess: NotRequired[str | None]
    reason: NotRequired[str]


class WorkerBinding(TypedDict):
    """权限解析只需要这三个身份字段。"""

    id: str
    workerId: str
    assignmentId: str


class WorkerAssignment(WorkerBinding):
    """宿主核验委派时还要检查类型和配置，旧任务可以没有配置标识。"""

    workerTypeId: NotRequired[str]
    workerConfigId: NotRequired[str | None]


VaCPhase = Literal["criteria", "write", "review", "diagnosis"]


class WorkerInput(WorkerAssignment):
    """执行和验证回合共用的任务输入。可选字段随任务来源和工具能力提供。"""

    runId: str | None  # 只读恢复时任务已释放运行标识。
    issue: str
    title: str
    threadId: NotRequired[str | None]
    description: NotRequired[str]
    instruction: NotRequired[str]
    labels: NotRequired[list[IssueLabel]]
    attachments: NotRequired[list[AttachmentMetadata]]
    inputImages: NotRequired[list[InputImage]]
    repositoryCatalog: NotRequired[list[RepositoryEntry]]
    repositoryRequests: NotRequired[list[RepositoryRequest]]
    permissions: NotRequired[list[WorkerPermission]]
    workspaceKind: NotRequired[str | None]
    verificationPrompt: NotRequired[str]
    ontologyBuild: NotRequired[Literal["domain", "project"]]
    vacRole: NotRequired[Literal["writer", "reviewer"]]
    vacPhase: NotRequired[VaCPhase]
    diagnosisRefs: NotRequired[list[str]]


class DeliveryUncertain(BackendError):
    """输入可能已经送达，核对原会话前禁止自动重发。"""


@dataclass(frozen=True)
class WorkerOutput:
    kind: Literal["question", "result", "repository_request"]
    text: str
    repository_id: str | None = None
    access: str = "write"


class WorkerToolDeferred(Exception):
    """先终止原生回合，再向任务服务提交工作区申请。"""

    def __init__(self, output: WorkerOutput) -> None:
        """保存需要在回合结束后发布的申请。

        Args:
            output: 已核对的工作区申请。
        """
        super().__init__(output.text)
        self.output = output


class SessionRecorder(Protocol):
    def __call__(self, session_id: str, turn_id: str | None = None, /) -> None:
        """记录投递前的会话，后端确认后再次调用以补齐回合标识。

        Args:
            session_id: 绑定到本次尝试的后端会话。
            turn_id: 后端已接收输入的原生回合，投递前为空。
        """
        ...


class WorkerRuntime(Protocol):
    """执行前记录会话，后端确认后保存回合编号。

    可选的 confirm_interrupted 只读核对指定中断回合，必须验证账号与会话绑定，
    确认完整历史仅有用户输入，不能发送或恢复执行。
    """

    def run_turn(
        self,
        task: WorkerInput,
        text: str,
        session_id: str | None,
        save_session: SessionRecorder,
    ) -> WorkerOutput:
        """运行一次输入，在发送前登记会话，后端确认后补记原生回合。

        Args:
            task: 本轮独立的任务输入。
            text: 本次输入正文。
            session_id: 要恢复的会话，首次执行时为空。
            save_session: 持久化会话和回合回执的回调。

        Returns:
            待任务服务核对的回合输出。

        Raises:
            BackendError: 后端明确失败。
            DeliveryUncertain: 输入可能已送达，不能自动重试。
        """
        ...

    def read_turn(self, task: WorkerInput, session_id: str, turn_id: str) -> WorkerOutput | None:
        """只读查询已投递的执行回合。

        Args:
            task: 当前任务及委派身份。
            session_id: 原生会话标识。
            turn_id: 待核对的原生回合。

        Returns:
            已确认的回合输出，尚不能确定时为 None。
        """
        ...

    def interpret_permissions(
        self,
        task: WorkerBinding,
        context: PermissionContext,
        save_session: SessionRecorder,
    ) -> PermissionResult:
        """通过独立会话解释用户意图，不修改仓库授权。

        Args:
            task: 仅含任务和委派身份的绑定。
            context: 允许解释的用户消息及仓库信息。
            save_session: 持久化本次权限解析会话及回合的回调。

        Returns:
            由任务服务校验和应用的权限决定。
        """
        ...

    def read_permissions(self, task: WorkerBinding, session_id: str, turn_id: str) -> PermissionResult | None:
        """只读核对原权限解析回合，禁止重发指令。

        Args:
            task: 原任务和委派身份。
            session_id: 解析会话标识。
            turn_id: 待核对的原生回合。

        Returns:
            已确认的解析结果，无法确认时为 None。
        """
        ...

    def close(self) -> None:
        """停止本实例的活动回合并释放资源。"""
        ...
