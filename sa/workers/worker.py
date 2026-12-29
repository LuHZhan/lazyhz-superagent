"""Execution Agent facade. Every Worker exclusively owns one runtime instance."""

from collections.abc import Callable
from contextlib import contextmanager
from copy import deepcopy
from threading import Lock

from ..errors import BackendError
from .runtime import WorkerRuntime
from .tools import BoundWorkerTools, WorkerIdentity, WorkerTools


class Worker:
    def __init__(self, identity: WorkerIdentity, runtime: WorkerRuntime,
                 ensure_active: Callable[[WorkerIdentity], None] | None = None):
        self.identity = identity
        self._runtime = runtime
        self._ensure_active = ensure_active
        self._operation = Lock()
        self._lifecycle = Lock()
        self._closed = False

    @property
    def runtime_name(self):
        return type(self._runtime).__name__

    @property
    def auth_restart_required(self):
        return getattr(self._runtime, "auth_restart_required", False) is True

    @contextmanager
    def _using(self, task):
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

    def execute(self, task, text, save_session):
        with self._using(task) as snapshot:
            session = snapshot.get("threadId")
            return self._runtime.run_turn(snapshot, text, session, self._recorder(save_session, session))

    @staticmethod
    def _recorder(save_session, expected=None):
        bound = expected
        def record(session_id, turn_id=None):
            nonlocal bound
            if not isinstance(session_id, str) or not session_id.strip():
                raise BackendError("未取得有效 Worker 会话标识")
            if bound is not None and session_id != bound:
                raise BackendError("返回的 Worker 会话与原任务不一致")
            # Persist before accepting the binding; the task service owns transactional checks.
            save_session(session_id, turn_id)
            bound = session_id
        return record

    def recover(self, task, session_id, turn_id):
        with self._using(task) as snapshot:
            if snapshot.get("threadId") != session_id:
                raise BackendError("恢复会话与 Worker 绑定不一致")
            return self._runtime.read_turn(snapshot, session_id, turn_id)

    def confirm_interrupted(self, task, session_id, turn_id):
        with self._using(task) as snapshot:
            if snapshot.get("threadId") != session_id:
                raise BackendError("恢复会话与 Worker 绑定不一致")
            confirm = getattr(self._runtime, "confirm_interrupted", None)
            if not callable(confirm):
                raise BackendError("此 Worker 不支持只读确认中断回合，不能重新发送")
            return confirm(snapshot, session_id, turn_id)

    def interpret_permissions(self, task, context, save_session):
        with self._using(task) as snapshot:
            interpret = getattr(self._runtime, "interpret_permissions", None)
            if not callable(interpret):
                raise BackendError("此 Worker 尚不支持权限意图解析，工作区操作已暂停")
            identity = {key: snapshot[key] for key in ("id", "workerId", "assignmentId")}
            return interpret(identity, deepcopy(context), self._recorder(save_session))

    def read_permissions(self, task, session_id, turn_id):
        with self._using(task) as snapshot:
            identity = {key: snapshot[key] for key in ("id", "workerId", "assignmentId")}
            return self._runtime.read_permissions(identity, session_id, turn_id)

    def close(self):
        # Do not wait on the operation lock: close must interrupt an active runtime.
        with self._lifecycle:
            if self._closed:
                return
            self._closed = True
        self._runtime.close()


RuntimeFactory = Callable[[WorkerIdentity, WorkerTools | None], WorkerRuntime]


class Workers:
    """Application-owned registry; reconstructed identities come from durable task records."""

    def __init__(self, factory: RuntimeFactory, tools: WorkerTools | None = None, *,
                 ensure_active: Callable[[WorkerIdentity], None] | None = None):
        self.factory, self.tools = factory, tools
        self.ensure_active = ensure_active
        self._workers: dict[str, Worker] = {}
        self._lock = Lock()
        self._closed = False

    def get(self, task: dict) -> Worker:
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
    def auth_restart_required(self):
        with self._lock:
            return any(worker.auth_restart_required for worker in self._workers.values())

    def close(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
            workers = list(self._workers.values())
        errors = []
        for worker in workers:
            try:
                worker.close()
            except Exception as error:  # noqa: BLE001 - 先关闭其余独立实例，再向调用方报告首个错误。
                errors.append(error)
        if errors:
            raise errors[0]
