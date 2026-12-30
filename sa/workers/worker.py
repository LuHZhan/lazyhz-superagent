"""每个 Worker 独占一个 Runtime，由应用统一管理生命周期。"""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from copy import deepcopy
from threading import Lock
from typing import TypeVar

from ..errors import BackendError
from .permissions import PermissionContext, PermissionResult
from .runtime import (
    SessionRecorder,
    WorkerAssignment,
    WorkerInput,
    WorkerOutput,
    WorkerRuntime,
)
from .tools import BoundWorkerTools, WorkerIdentity, WorkerTools

_Task = TypeVar("_Task", bound=WorkerAssignment)


class Worker:
    def __init__(
        self,
        identity: WorkerIdentity,
        runtime: WorkerRuntime,
        ensure_active: Callable[[WorkerIdentity], None] | None = None,
    ) -> None:
        """绑定单个执行实例，分开管理运行互斥和关闭状态。

        Args:
            identity: 任务当前的委派身份和执行配置。
            runtime: 专属于此 Worker 的运行时。
            ensure_active: 可选的实时配置校验，执行或恢复前调用。
        """
        self.identity = identity
        self._runtime = runtime
        self._ensure_active = ensure_active
        self._operation = Lock()
        self._lifecycle = Lock()
        self._closed = False

    @property
    def runtime_name(self) -> str:
        """返回记录诊断事件所用的运行时类名。"""
        return type(self._runtime).__name__

    @property
    def auth_restart_required(self) -> bool:
        """返回此运行时是否已因授权变化而需要重启。"""
        return getattr(self._runtime, "auth_restart_required", False) is True

    @contextmanager
    def _using(self, task: _Task) -> Iterator[_Task]:
        """核验委派身份后独占 Runtime，操作结束或失败时释放执行锁。

        Args:
            task: 需绑定到当前 Worker 的任务或权限解析输入。

        Yields:
            与调用方隔离的任务副本。

        Raises:
            BackendError: 委派身份不符、实例忙碌或已关闭。
        """
        self.identity.check(task)
        if self._ensure_active:
            self._ensure_active(self.identity)
        if not self._operation.acquire(blocking=False):
            raise BackendError("此 Worker 已有执行或恢复操作进行中")
        try:
            with self._lifecycle:
                if self._closed:
                    raise BackendError("Worker 已关闭")
            yield deepcopy(task)
        finally:
            self._operation.release()

    def execute(self, task: WorkerInput, text: str, save_session: SessionRecorder) -> WorkerOutput:
        """在独占的 Runtime 中执行一次输入，限制回执只能绑定当前会话。

        Args:
            task: 由任务服务准备的执行输入。
            text: 本轮指令或答复。
            save_session: 保存会话和回合回执的回调。

        Returns:
            后端返回的业务输出。

        Raises:
            BackendError: 身份不符、Worker 忙碌或后端执行失败。
        """
        with self._using(task) as snapshot:
            session = snapshot.get("threadId")
            return self._runtime.run_turn(snapshot, text, session, self._recorder(save_session, session))

    @staticmethod
    def _recorder(save_session: SessionRecorder, expected: str | None = None) -> SessionRecorder:
        """为一次执行创建会话校验回调，首次持久化成功后才接受绑定。

        Args:
            save_session: 负责事务校验和持久化的回调。
            expected: 已绑定的会话，新任务或权限解析时为空。

        Returns:
            拒绝空标识和会话切换的回调。
        """
        bound = expected

        def record(session_id: str, turn_id: str | None = None) -> None:
            """保存回执后才在本次调用内确认会话身份。

            Args:
                session_id: 运行时报告的会话。
                turn_id: 已确认的回合标识，只有会话时为空。

            Raises:
                BackendError: 会话标识无效或执行期间切换了会话。
            """
            nonlocal bound
            if not isinstance(session_id, str) or not session_id.strip():
                raise BackendError("未取得有效 Worker 会话标识")
            if bound is not None and session_id != bound:
                raise BackendError("返回的 Worker 会话与原任务不一致")
            save_session(session_id, turn_id)
            bound = session_id

        return record

    def recover(self, task: WorkerInput, session_id: str, turn_id: str) -> WorkerOutput | None:
        """核对已绑定的执行会话，只读恢复原回合。

        Args:
            task: 本次核对的任务及原委派身份。
            session_id: 原生会话标识。
            turn_id: 待查的原生回合标识。

        Returns:
            已核实的输出，无法确认时为 None。

        Raises:
            BackendError: 身份或会话不匹配，或后端读取失败。
        """
        with self._using(task) as snapshot:
            if snapshot.get("threadId") != session_id:
                raise BackendError("恢复会话与 Worker 绑定不一致")
            return self._runtime.read_turn(snapshot, session_id, turn_id)

    def confirm_interrupted(self, task: WorkerInput, session_id: str, turn_id: str) -> bool:
        """复核会话后请求后端只读确认，不自行重试。

        Args:
            task: 本次核对的任务及原委派身份。
            session_id: 原生会话标识。
            turn_id: 待查的原生回合标识。

        Returns:
            仅在后端确认回合中断且无执行动作时返回 True。

        Raises:
            BackendError: 会话不匹配或后端无法提供只读核验。
        """
        with self._using(task) as snapshot:
            if snapshot.get("threadId") != session_id:
                raise BackendError("恢复会话与 Worker 绑定不一致")
            confirm = getattr(self._runtime, "confirm_interrupted", None)
            if not callable(confirm):
                raise BackendError("此 Worker 不支持只读确认中断回合，不能重新发送")
            return confirm(snapshot, session_id, turn_id)

    def interpret_permissions(
        self,
        task: WorkerAssignment,
        context: PermissionContext,
        save_session: SessionRecorder,
    ) -> PermissionResult:
        """在独占操作期间隔离执行信息，并将授权上下文副本交给后端。

        Args:
            task: 需要核对的委派身份。
            context: 已筛选的消息及仓库权限。
            save_session: 记录独立权限会话的回调。

        Returns:
            待任务服务核验的权限意图。

        Raises:
            BackendError: 身份无效、Worker 不可用或后端不支持解析。
        """
        with self._using(task):
            interpret = getattr(self._runtime, "interpret_permissions", None)
            if not callable(interpret):
                raise BackendError("此 Worker 尚不支持权限意图解析，工作区操作已暂停")
            return interpret(self.identity.as_binding(), deepcopy(context), self._recorder(save_session))

    def read_permissions(self, task: WorkerAssignment, session_id: str, turn_id: str) -> PermissionResult | None:
        """只读恢复已投递的权限回合，使用原委派身份。

        Args:
            task: 本次核对的任务及原委派身份。
            session_id: 原生会话标识。
            turn_id: 待查的原生回合标识。

        Returns:
            已确认的权限决定，无法确认时为 None。

        Raises:
            BackendError: 身份不符或无法读取历史。
        """
        with self._using(task):
            return self._runtime.read_permissions(self.identity.as_binding(), session_id, turn_id)

    def close(self) -> None:
        """先阻止新操作，再中止活动回合。重复关闭直接返回。"""
        # 关闭必须能够中断正在运行的回合，因此只获取生命周期锁。
        with self._lifecycle:
            if self._closed:
                return
            self._closed = True
        self._runtime.close()


RuntimeFactory = Callable[[WorkerIdentity, WorkerTools | None], WorkerRuntime]


class Workers:
    """按持久化身份重建 Worker，应用关闭时统一释放。"""

    def __init__(
        self,
        factory: RuntimeFactory,
        tools: WorkerTools | None = None,
        *,
        ensure_active: Callable[[WorkerIdentity], None] | None = None,
    ) -> None:
        """按委派管理独立实例，在复用缓存和调用工具时重新检查绑定。

        Args:
            factory: 按执行类型创建独立运行时的工厂。
            tools: 可选的宿主工具，每个委派单独绑定。
            ensure_active: 验证持久化配置仍可用的回调，固定配置可以省略。
        """
        self.factory, self.tools = factory, tools
        self.ensure_active = ensure_active
        self._workers: dict[str, Worker] = {}
        self._lock = Lock()
        self._closed = False

    def get(self, task: WorkerAssignment) -> Worker:
        """根据持久化身份复用 Worker，首次访问时绑定工具并创建专属 Runtime。

        Args:
            task: 包含任务、执行者和委派标识的输入。

        Returns:
            通过身份核验的 Worker。

        Raises:
            BackendError: 管理器已关闭、身份冲突或工厂返回了共享实例。
        """
        identity = WorkerIdentity.from_task(task)
        if self.ensure_active:
            self.ensure_active(identity)
        with self._lock:
            if self._closed:
                raise BackendError("Worker 管理器已关闭")
            worker = self._workers.get(identity.worker_id)
            if worker is not None:
                worker.identity.check(task)
                return worker
            bound = BoundWorkerTools(identity, self.tools, self.ensure_active) if self.tools is not None else None
            runtime = self.factory(identity, bound)
            if any(worker._runtime is runtime for worker in self._workers.values()):
                raise BackendError("不同 Worker 不能共享 Runtime 实例")
            worker = Worker(identity, runtime, self.ensure_active)
            self._workers[identity.worker_id] = worker
            return worker

    @property
    def auth_restart_required(self) -> bool:
        """返回是否有任一运行时因授权变化而需要重启。"""
        with self._lock:
            return any(worker.auth_restart_required for worker in self._workers.values())

    def close(self) -> None:
        """禁止创建新实例，在锁外依次关闭所有 Worker。

        Raises:
            Exception: 任一 Runtime 关闭失败时，完成剩余清理后重新抛出首个异常。
        """
        with self._lock:
            if self._closed:
                return
            self._closed = True
            workers = list(self._workers.values())
        first_error: Exception | None = None
        for worker in workers:
            try:
                worker.close()
            except Exception as error:  # noqa: BLE001 - 先关闭其余独立实例，再向调用方报告首个错误。
                if first_error is None:
                    first_error = error
        if first_error is not None:
            raise first_error
