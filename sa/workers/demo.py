"""Worker used by the demo workbench."""

from uuid import uuid4

from .runtime import SessionRecorder, WorkerOutput


class DemoWorker:
    def run_turn(self, task: dict, text: str, session_id: str | None,
                 save_session: SessionRecorder) -> WorkerOutput:
        native_id = session_id or f"demo-{task['id']}"
        save_session(native_id)
        save_session(native_id, f"demo-{uuid4().hex}")
        catalog = {repo["id"] for repo in task.get("repositoryCatalog", [])}
        if catalog:
            # A deterministic local fixture. Live Workers select repositories from evidence.
            requested = {row["repositoryId"] for row in task.get("repositoryRequests", [])}
            for line in task.get("description", "").splitlines():
                marker, _, reason = line.strip().partition(" ")
                if marker.startswith("repo:") and reason.strip():
                    repo_id = marker.removeprefix("repo:")
                    if repo_id in catalog and repo_id not in requested:
                        return WorkerOutput("repository_request", reason.strip(), repo_id)
            if requested:
                return WorkerOutput("result", "已核对本任务的仓库准备结果。（本地演示）")
        if session_id:
            return WorkerOutput("result", f"已在原任务中收到你的答复「{text}」。（演示结果）")
        return WorkerOutput("question", "请补充这张 BUG 的复现步骤。（演示问题）")

    def close(self) -> None:
        pass

    def read_turn(self, task: dict, session_id: str, turn_id: str) -> WorkerOutput | None:
        return None
