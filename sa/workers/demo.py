"""Worker used by the demo workbench; its fixed rules never authorize live Workers."""

import re
from uuid import uuid4

from .runtime import SessionRecorder, WorkerOutput
from .scope import allows_repository


class DemoWorkerRuntime:
    def __init__(self) -> None:
        self._permission_results: dict[tuple[str, str], dict] = {}

    def interpret_permissions(self, task: dict, context: dict, save_session: SessionRecorder) -> dict:
        """Generate deterministic permission intents for local demonstrations only.

        Live Workers use their model in a separate, tool-free permission step.
        These deliberately small example rules are not a production fallback.
        """
        session_id, turn_id = f"demo-permission-{uuid4().hex}", f"demo-permission-turn-{uuid4().hex}"
        save_session(session_id)
        save_session(session_id, turn_id)
        current = {entry["repository_id"]: dict(entry) for entry in context.get("current", [])}
        decisions = []
        for message in context["messages"]:
            text = message["text"].strip()
            changes = []
            for repo in context["repositories"]:
                state = current.setdefault(repo["id"], {"read": "allow", "write": "ask"})
                read, write = self._permission_change(text, repo, state)
                if read == "keep" and write == "keep":
                    continue
                changes.append({"repository_id": repo["id"], "read": read, "write": write,
                                "evidence": message["text"]})
                if read != "keep":
                    state["read"] = read
                if write != "keep":
                    state["write"] = write
            decisions.append({"message_id": message["id"], "changes": changes, "question": ""})
        result = {"decisions": decisions}
        self._permission_results[session_id, turn_id] = result
        return result

    @staticmethod
    def _permission_change(text: str, repo: dict, current: dict) -> tuple[str, str]:
        role_name = {"frontend": "前端", "backend": "后端"}.get(repo.get("role"))
        names = [repo["id"]] + ([role_name] if role_name else [])
        selected = any(name in text for name in names) or any(name in text for name in ("所有仓库", "任何仓库", "全部仓库"))
        if selected and re.search(r"禁止(?:读取|访问)|不要(?:读取|访问)|不许(?:读|访问)|不能(?:读|访问)", text):
            return "deny", "deny"
        if selected and re.search(r"保持不动|保持原样|禁止修改|不要修改|不许修改|先别改", text):
            return "keep", "deny"
        if selected and re.search(r"允许(?:读取|访问)|可以(?:读取|访问)", text):
            return "allow", "keep"
        if selected and re.search(r"允许(?:修改|写入)|批准(?:修改|写入)|可以(?:修改|修|写)", text):
            return "allow", "allow"
        # Preserve the pre-existing demo language for simple repair and scope examples.
        # A request to repair does not silently lift an earlier explicit denial.
        if allows_repository([text], repo["id"], repo.get("role", "")):
            if "deny" in (current["read"], current["write"]):
                return "keep", "keep"
            return "allow", "allow"
        if re.search(r"(?:只|仅)改", text):
            return "keep", "deny"
        return "keep", "keep"

    def read_permissions(self, task: dict, session_id: str, turn_id: str) -> dict | None:
        return self._permission_results.get((session_id, turn_id))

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
