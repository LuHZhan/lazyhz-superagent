"""Host tool contracts and identity binding; authority stays in the host service."""

from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass
from typing import Protocol

from ..errors import BackendError


@dataclass(frozen=True)
class WorkerIdentity:
    task_id: str
    worker_id: str
    assignment_id: str
    worker_type_id: str = "codex"
    config_id: str | None = None

    @classmethod
    def from_task(cls, task: dict):
        values = [task.get(key) for key in ("id", "workerId", "assignmentId")]
        if any(not isinstance(value, str) or not value.strip() for value in values):
            raise BackendError("Worker 缺少任务、执行者或委派身份")
        type_id = task.get("workerTypeId", "codex")
        config_id = task.get("workerConfigId")
        if not isinstance(type_id, str) or not type_id.strip():
            raise BackendError("Worker 类型标识无效")
        if config_id is not None and (not isinstance(config_id, str) or not config_id):
            raise BackendError("Worker 配置标识无效")
        return cls(*values, worker_type_id=type_id, config_id=config_id)

    def check(self, task: dict) -> None:
        if self != self.from_task(task):
            raise BackendError("Worker 身份与当前任务或委派不匹配")


class WorkerTools(Protocol):
    def definitions(self, task: dict) -> list[dict]: ...
    def call(self, task: dict, name: str, arguments: dict, call_id: str) -> dict: ...


class BoundWorkerTools:
    """A Worker-scoped view of shared host tools. Each call rechecks live host permissions."""

    def __init__(self, identity: WorkerIdentity, host: WorkerTools,
                 ensure_active: Callable[[WorkerIdentity], None] | None = None):
        self.identity, self.host = identity, host
        self.ensure_active = ensure_active

    def definitions(self, task):
        self.identity.check(task)
        if self.ensure_active:
            self.ensure_active(self.identity)
        return deepcopy(self.host.definitions(task))

    def call(self, task, name, arguments, call_id):
        self.identity.check(task)
        if self.ensure_active:
            self.ensure_active(self.identity)
        return self.host.call(task, name, arguments, call_id)

    def finish_turn(self, task):
        self.identity.check(task)
        finish = getattr(self.host, "finish_turn", None)
        if finish is not None:
            finish(task)

    def recover_deferred(self, task, session_id, turn_id):
        self.identity.check(task)
        recover = getattr(self.host, "recover_deferred", None)
        return recover(task, session_id, turn_id) if recover is not None else None
