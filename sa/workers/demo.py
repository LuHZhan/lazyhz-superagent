"""Worker used by the demo workbench."""

from uuid import uuid4

from .runtime import SessionRecorder, WorkerOutput


class DemoWorker:
    def run_turn(self, task: dict, text: str, session_id: str | None,
                 save_session: SessionRecorder) -> WorkerOutput:
        native_id = session_id or f"demo-{task['id']}"
        save_session(native_id)
        save_session(native_id, f"demo-{uuid4().hex}")
        if session_id:
            return WorkerOutput("result", f"已在原任务中收到你的答复「{text}」。（演示结果）")
        return WorkerOutput("question", "请补充这张 BUG 的复现步骤。（演示问题）")

    def close(self) -> None:
        pass

    def read_turn(self, task: dict, session_id: str, turn_id: str) -> WorkerOutput | None:
        return None
