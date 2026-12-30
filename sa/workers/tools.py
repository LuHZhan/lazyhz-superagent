"""绑定宿主工具与 Worker 身份，每次执行仍由宿主服务核对授权。"""

from collections.abc import Callable, Mapping
from copy import deepcopy
from dataclasses import dataclass
from typing import Literal, Protocol, Self, TypedDict

from ..errors import BackendError
from .runtime import WorkerAssignment, WorkerBinding, WorkerInput, WorkerOutput


@dataclass(frozen=True)
class WorkerIdentity:
    task_id: str
    worker_id: str
    assignment_id: str
    worker_type_id: str = "codex"
    config_id: str | None = None

    @classmethod
    def from_task(cls, task: Mapping[str, object]) -> Self:
        """从任务视图或执行输入中核验委派身份和执行配置。

        Args:
            task: 含任务、执行者和委派标识的快照。

        Returns:
            不含任务正文和会话的独立身份。

        Raises:
            BackendError: 任一标识缺失或为空。
        """

        def required_id(key: str) -> str:
            """检查绑定字段，保留原始标识用于精确比对。

            Args:
                key: 待核验的身份字段。

            Returns:
                输入中非空的标识。

            Raises:
                BackendError: 字段缺失或为空。
            """
            value = task.get(key)
            if not isinstance(value, str) or not value.strip():
                raise BackendError("Worker 缺少任务、执行者或委派身份")
            return value

        type_id = task.get("workerTypeId", "codex")
        config_id = task.get("workerConfigId")
        if not isinstance(type_id, str) or not type_id.strip():
            raise BackendError("Worker 类型标识无效")
        if config_id is not None and (not isinstance(config_id, str) or not config_id):
            raise BackendError("Worker 配置标识无效")
        return cls(
            required_id("id"),
            required_id("workerId"),
            required_id("assignmentId"),
            worker_type_id=type_id,
            config_id=config_id,
        )

    def as_binding(self) -> WorkerBinding:
        """构造仅含已核验身份的输入。

        Returns:
            任务、执行者和委派标识，不传递执行历史。
        """
        return WorkerBinding(id=self.task_id, workerId=self.worker_id, assignmentId=self.assignment_id)

    def as_assignment(self) -> WorkerAssignment:
        """为宿主定位原 Worker，保留类型及执行配置。

        Returns:
            可用于缓存命中和恢复校验的委派快照，不含执行会话和正文。
        """
        return WorkerAssignment(**self.as_binding(), workerTypeId=self.worker_type_id, workerConfigId=self.config_id)

    def check(self, task: WorkerAssignment) -> None:
        """核对本次输入是否仍属于同一委派。

        Args:
            task: 当前工具调用携带的身份。

        Raises:
            BackendError: 任务、执行者、委派或执行配置不匹配。
        """
        if self != self.from_task(task):
            raise BackendError("Worker 身份与当前任务或委派不匹配")


class ToolDefinition(TypedDict):
    """交给后端注册的宿主函数描述。"""

    type: Literal["function"]
    name: str
    description: str
    inputSchema: dict[str, object]


class WorkerTools(Protocol):
    def definitions(self, task: WorkerInput) -> list[ToolDefinition]:
        """列出当前回合允许向后端注册的工具。

        Args:
            task: 本次调用的执行输入。

        Returns:
            当前任务可用的工具定义。
        """
        ...

    def call(self, task: WorkerInput, name: str, arguments: dict[str, object], call_id: str) -> dict[str, object]:
        """请求宿主执行工具，实际权限由宿主在使用时复核。

        Args:
            task: 已绑定的执行输入。
            name: 工具注册名。
            arguments: 模型提供的参数，按对应工具定义校验。
            call_id: 本回合中用于关联回执的调用标识。

        Returns:
            对应操作的回执。
        """
        ...


class BoundWorkerTools:
    """限于单个 Worker 的工具视图，每次调用都重新核对身份。"""

    def __init__(
        self, identity: WorkerIdentity, host: WorkerTools, ensure_active: Callable[[WorkerIdentity], None] | None = None
    ) -> None:
        """将工具限制在当前任务的委派内。

        Args:
            identity: 创建实例时核验的委派身份和配置。
            host: 实际处理工具请求的宿主。
            ensure_active: 可选的实时配置检查，列出或执行工具前调用。
        """
        self.identity, self.host = identity, host
        self.ensure_active = ensure_active

    def definitions(self, task: WorkerInput) -> list[ToolDefinition]:
        """检查委派后复制工具定义，避免后端改动宿主配置。

        Args:
            task: 申请使用工具的执行输入。

        Returns:
            与宿主隔离的工具定义列表。

        Raises:
            BackendError: 委派身份不匹配。
        """
        self.identity.check(task)
        if self.ensure_active:
            self.ensure_active(self.identity)
        return deepcopy(self.host.definitions(task))

    def call(self, task: WorkerInput, name: str, arguments: dict[str, object], call_id: str) -> dict[str, object]:
        """验证身份后将调用委托给宿主。

        Args:
            task: 本次调用的任务快照。
            name: 已注册的工具名称。
            arguments: 由宿主校验的调用参数。
            call_id: 用于去重及关联回执的调用标识。

        Returns:
            宿主执行回执。

        Raises:
            BackendError: 身份不匹配或宿主执行失败。
        """
        self.identity.check(task)
        if self.ensure_active:
            self.ensure_active(self.identity)
        return self.host.call(task, name, arguments, call_id)

    def finish_turn(self, task: WorkerInput) -> None:
        """在回合结束时通知宿主停止相关操作。

        Args:
            task: 需要释放资源的回合输入。
        """
        self.identity.check(task)
        finish = getattr(self.host, "finish_turn", None)
        if finish is not None:
            finish(task)

    def recover_deferred(self, task: WorkerInput, session_id: str, turn_id: str) -> WorkerOutput | None:
        """按原会话和回合查找中断前保存的申请。

        Args:
            task: 本次核对的任务及原委派身份。
            session_id: 原生会话标识。
            turn_id: 待查的原生回合标识。

        Returns:
            待发布的申请，不支持恢复或没有记录时为 None。
        """
        self.identity.check(task)
        recover = getattr(self.host, "recover_deferred", None)
        return recover(task, session_id, turn_id) if recover is not None else None
