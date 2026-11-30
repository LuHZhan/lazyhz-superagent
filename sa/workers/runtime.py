"""Worker turn input delivery, output and recovery contracts."""

from dataclasses import dataclass
from typing import Literal, Protocol

from ..errors import BackendError


class DeliveryUncertain(BackendError):
    """A Worker turn may already have run. Do not retry the input automatically."""


@dataclass(frozen=True)
class WorkerOutput:
    kind: Literal["question", "result"]
    text: str


class SessionRecorder(Protocol):
    def __call__(self, session_id: str, turn_id: str | None = None, /) -> None: ...


class WorkerRuntime(Protocol):
    """Persist each attempt's session before sending; record the native turn ID on acknowledgement."""

    def run_turn(self, task: dict, text: str, session_id: str | None,
                 save_session: SessionRecorder) -> WorkerOutput: ...

    def read_turn(self, task: dict, session_id: str, turn_id: str) -> WorkerOutput | None: ...
