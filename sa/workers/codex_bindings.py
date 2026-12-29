"""保存和核对 Codex 原生会话对应的工具、账号和权限解析上下文。"""

import hashlib
import json
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from ..errors import BackendError
from .permissions import (
    PermissionContext,
    permission_context,
)
from .runtime import (
    WorkerBinding,
    WorkerInput,
)
from .tools import ToolDefinition


@dataclass(frozen=True)
class CodexBindings:
    """所有记录均位于本机专用登录目录，按原生会话查找。"""

    home: Path
    requires_account: bool

    def _record_path(self, kind: Literal["tool", "account", "permission"], session_id: str) -> Path:
        """按会话 ID 的摘要定位记录，保持已有目录和文件名格式。

        Args:
            kind: 需要核对的绑定类别。
            session_id: Codex 返回的原生会话标识。

        Returns:
            位于专用登录目录下的记录路径。
        """
        key = hashlib.sha256(session_id.encode()).hexdigest()
        return self.home / f"sa-{kind}-sessions" / f"{key}.json"

    @staticmethod
    def _save_record(path: Path, content: str) -> None:
        """临时文件写完后原子替换，防止读取到不完整的绑定。

        Args:
            path: 记录的最终路径。
            content: 按原格式编码的 JSON 文本。
        """
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        temporary = path.with_suffix(f".{threading.get_ident()}.tmp")
        try:
            temporary.write_text(content, encoding="utf-8")
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)

    def check_tools(self, task: WorkerInput, session_id: str, definitions: list[ToolDefinition]) -> None:
        """恢复执行前核对原会话登记的工具集合，避免复用不兼容的工具上下文。

        Args:
            task: 当前执行输入。
            session_id: 准备恢复的会话。
            definitions: 当前拟注册的工具定义。

        Raises:
            BackendError: 工具集合与原登记不匹配。
        """
        path = self._record_path("tool", session_id)
        if not path.exists():
            if definitions:
                raise BackendError("原 Codex 会话缺少 SA 工具登记记录，请显式建立新会话，不能给旧会话直接追加工具")
            return  # 旧版纯文本会话没有动态工具。
        manifest = json.loads(path.read_text(encoding="utf-8"))
        expected = {"sessionId": session_id, "taskId": task["id"], "definitions": definitions}
        if manifest != expected:
            raise BackendError("Codex 会话绑定的任务或工具定义已变化，请显式建立新会话，原输入不会自动重发")

    def remember_tools(self, task: WorkerInput, session_id: str, definitions: list[ToolDefinition]) -> None:
        """在发送首轮指令前保存会话工具清单，供后续恢复时核对。

        Args:
            task: 当前任务。
            session_id: 新建会话标识。
            definitions: 实际注册的工具定义。
        """
        path = self._record_path("tool", session_id)
        manifest = {"sessionId": session_id, "taskId": task["id"], "definitions": definitions}
        self._save_record(path, json.dumps(manifest, ensure_ascii=False))

    def check_account(self, task: WorkerBinding, session_id: str, account: str | None, *, create: bool = False) -> None:
        """在 SIWC 模式下核对会话与任务、账号的绑定，新会话才允许首次记录。

        Args:
            task: 持有会话的任务。
            session_id: 会话编号。
            account: 当前已核验的账号标识。
            create: 是否允许原子保存尚不存在的绑定记录。

        Raises:
            BackendError: 绑定已变化或恢复旧会话时缺少记录。
        """
        if not self.requires_account:
            return
        expected = {"sessionId": session_id, "taskId": task["id"], "account": account}
        path = self._record_path("account", session_id)
        if path.exists():
            if json.loads(path.read_text(encoding="utf-8")) != expected:
                raise BackendError("Codex 会话绑定的 ChatGPT 账号或任务不匹配，请使用原账号或显式建立新会话")
        elif not create:
            raise BackendError("原 Codex 会话缺少 SIWC 账号绑定，不能自动迁移或跨账号恢复")
        else:
            self._save_record(path, json.dumps(expected))

    def remember_permission(self, task: WorkerBinding, session_id: str, context: PermissionContext) -> None:
        """将权限解析上下文与任务、会话一同原子保存，供后续只读恢复。

        Args:
            task: 仅含委派身份的输入。
            session_id: 新建的权限会话。
            context: 发送前冻结的解释范围。
        """
        path = self._record_path("permission", session_id)
        data = {"taskId": task["id"], "sessionId": session_id, "context": context}
        self._save_record(path, json.dumps(data, ensure_ascii=False))

    def get_permission_context(self, task: WorkerBinding, session_id: str) -> PermissionContext:
        """读取原权限会话冻结的解析上下文，阻止跨任务复用。

        Args:
            task: 当前委派的任务身份。
            session_id: 已记录的权限会话。

        Returns:
            通过校验的原始上下文。

        Raises:
            BackendError: 本地记录与委派不一致。
        """
        record = json.loads(self._record_path("permission", session_id).read_text(encoding="utf-8"))
        if record.get("taskId") != task["id"] or record.get("sessionId") != session_id:
            raise BackendError("权限解析记录不属于当前任务")
        return permission_context(record["context"])
