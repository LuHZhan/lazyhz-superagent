"""Worker turn input delivery, output and recovery contracts."""

from dataclasses import dataclass
from typing import Literal, Protocol

from ..errors import BackendError


class DeliveryUncertain(BackendError):
    """A Worker turn may already have run. Do not retry the input automatically."""


@dataclass(frozen=True)
class WorkerOutput:
    kind: Literal["question", "result", "repository_request"]
    text: str
    repository_id: str | None = None
    access: str = "write"


class WorkerToolDeferred(Exception):
    """Stop the native Turn before publishing a workspace request to the task service."""

    def __init__(self, output: WorkerOutput):
        super().__init__(output.text)
        self.output = output


class WorkerTools(Protocol):
    """Task-bound host tools; implementations enforce their own resource permissions.

    Optional hooks: finish_turn(task) stops active operations; recover_deferred(task,
    session_id, turn_id) returns a persisted request only for that native Turn.
    """

    def definitions(self, task: dict) -> list[dict]: ...
    def call(self, task: dict, name: str, arguments: dict, call_id: str) -> dict: ...


class SessionRecorder(Protocol):
    def __call__(self, session_id: str, turn_id: str | None = None, /) -> None: ...


class WorkerRuntime(Protocol):
    """Persist each attempt's session before sending; record the native turn ID on acknowledgement.

    Optional confirm_interrupted(task, session_id, turn_id) -> bool reads an exact
    interrupted Turn and confirms full history contains only user input. It must
    validate the account/session binding and never send or resume a Turn.
    """

    def run_turn(self, task: dict, text: str, session_id: str | None,
                 save_session: SessionRecorder) -> WorkerOutput: ...

    def read_turn(self, task: dict, session_id: str, turn_id: str) -> WorkerOutput | None: ...

    def interpret_permissions(self, task: dict, context: dict, save_session: SessionRecorder) -> dict: ...

    def read_permissions(self, task: dict, session_id: str, turn_id: str) -> dict | None: ...

    def close(self) -> None: ...
