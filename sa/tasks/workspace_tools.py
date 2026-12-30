"""按任务核对授权，通过 Docker 执行工作区操作并保存实际结果。"""

from __future__ import annotations

import hashlib
import json
import re
import threading
from collections.abc import Collection
from dataclasses import dataclass
from pathlib import Path
from sqlite3 import Connection, Row
from time import monotonic
from typing import NotRequired, TypedDict

from ..db.store import now
from ..db.task_dao import TaskDAO
from ..db.workspace_dao import WorkspaceDAO
from ..execution.docker import DockerExecutor, StopResult, WorkspaceMount
from ..observability import TraceSink, trace_emit_safe
from ..repositories import Repository, Worktree
from ..repositories.git import inspect_changes
from ..workers.runtime import WorkerOutput, WorkerToolDeferred
from ..workers.tools import ToolDefinition
from .permissions import config_identity
from .workspaces import TaskWorkspaces


def _tool(
    name: str,
    description: str,
    properties: dict[str, object],
    required: list[str],
) -> ToolDefinition:
    """声明工作区工具允许的字段及必填项。

    Args:
        name: 宿主注册的工具名。
        description: 供模型理解用途的说明。
        properties: 各参数对应的 JSON Schema。
        required: 每次调用必须提供的参数名。

    Returns:
        禁止额外参数的函数工具定义。
    """
    return {
        "type": "function",
        "name": name,
        "description": description,
        "inputSchema": {
            "type": "object",
            "properties": properties,
            "required": required,
            "additionalProperties": False,
        },
    }


STRING = {"type": "string"}
REPO = {"repository_id": STRING}
EXEC_TIMEOUT_MIN = 1
EXEC_TIMEOUT_MAX = 300
EXEC_TIMEOUT_DEFAULT = 60
EXEC_TIMEOUT_DESCRIPTION = f"单位为秒，允许 {EXEC_TIMEOUT_MIN}–{EXEC_TIMEOUT_MAX}，默认 {EXEC_TIMEOUT_DEFAULT}"
TOOLS = [
    _tool("workspace_list", "列出本 Task 的已登记仓库及实际读取/写入权限；不接受宿主路径。", {}, []),
    _tool(
        "workspace_request",
        "申请仓库读取或修改权限；范围内自动准备，超出范围只问用户一次。",
        REPO | {"access": {"type": "string", "enum": ["read", "write"]}, "reason": STRING},
        ["repository_id", "access", "reason"],
    ),
    _tool(
        "workspace_read",
        "在隔离容器中读取已授权仓库的相对文件路径。",
        REPO | {"path": STRING, "offset": {"type": "integer"}, "limit": {"type": "integer"}},
        ["repository_id", "path"],
    ),
    _tool(
        "workspace_apply_patch",
        "在可写仓库中唯一匹配替换 old_text；old_text 为空仅允许新建文件。",
        REPO | {"path": STRING, "old_text": STRING, "new_text": STRING},
        ["repository_id", "path", "old_text", "new_text"],
    ),
    _tool(
        "workspace_exec",
        f"在 Docker 中执行 argv 数组并返回真实退出码和有界输出。cwd 为仓库内相对目录。timeout {EXEC_TIMEOUT_DESCRIPTION}。",
        REPO
        | {
            "argv": {"type": "array", "items": STRING},
            "cwd": STRING,
            "timeout": {
                "type": "integer",
                "minimum": EXEC_TIMEOUT_MIN,
                "maximum": EXEC_TIMEOUT_MAX,
                "description": EXEC_TIMEOUT_DESCRIPTION,
            },
        },
        ["repository_id", "argv"],
    ),
    _tool(
        "workspace_git",
        "只读查询本 Task 仓库的 Git 状态或当前改动统计，worktree 模式也支持。",
        REPO | {"action": {"type": "string", "enum": ["status", "diff"]}},
        ["repository_id", "action"],
    ),
    _tool(
        "workspace_process",
        "查询本 Task 操作的持久化结果，或停止本 Task 的容器命令。",
        {"action": {"type": "string", "enum": ["query", "stop"]}, "operation_id": STRING},
        ["action"],
    ),
]


class _ToolTask(TypedDict):
    """工作区工具核对当前回合所需的任务字段。"""

    id: str
    runId: str
    workspaceKind: NotRequired[str]


class _ToolArguments(TypedDict, total=False):
    """各工具共享的参数名，必填项和取值由 TOOLS 中对应的 Schema 校验。"""

    repository_id: str
    access: str
    reason: str
    path: str
    offset: int
    limit: int
    old_text: str
    new_text: str
    argv: list[str]
    cwd: str
    timeout: int
    action: str
    operation_id: str


@dataclass(frozen=True)
class _WorkspaceContext:
    """同一事务内读到的授权快照，保留原申请记录和单独计算的新指令标记。"""

    repository: Repository
    mount: WorkspaceMount | None
    mounts: list[WorkspaceMount]
    request: Row | None
    has_new_instruction: bool


class WorkspaceTools:
    def __init__(
        self,
        workspaces: TaskWorkspaces,
        executor: DockerExecutor,
        *,
        trace: TraceSink | None = None,
        worktree_enabled: bool = False,
    ) -> None:
        self.trace = trace
        self.workspaces, self.executor = workspaces, executor
        self.store = workspaces.store
        self.worktree_enabled = worktree_enabled
        self._finished_runs: set[tuple[str, str]] = set()
        self._lifecycle_lock = threading.Lock()
        self.workspaces.prepare_environment = self.prepare_environment

    def prepare_environment(
        self,
        task_id: str,
        run_id: str,
        repo: Repository,
        workspace: Worktree,
        access: str,
    ) -> None:
        """在启动环境前后核对任务和仓库权限。

        Args:
            task_id: 任务 ID。
            run_id: 本次运行 ID。
            repo: 已登记的仓库配置。
            workspace: 待挂载的工作区。
            access: 申请的访问权限。

        Raises:
            ValueError: 任务、授权或挂载路径已失效。
        """
        task: _ToolTask = {"id": task_id, "runId": run_id}
        with self.store.transaction() as db:
            row = self._active(db, task)
            request = WorkspaceDAO.get_request(db, task_id, repo.id)
            if not request or not self.workspaces._permitted(db, row, repo, request):
                raise ValueError("准备期间任务权限已改变，请重新核对")
            mounts = [m for m in self._mounts(db, row, repo.environment) if m.repository_id != repo.id]
            mounts.append(self._mount(repo, workspace.path, access, request["workspace_kind"], workspace.branch))
        self.executor.ready(task_id, repo.environment, mounts)
        try:
            with self.store.transaction() as db:
                row = self._active(db, task)
                if not self.workspaces._permitted(db, row, repo, request):
                    raise ValueError("准备期间任务权限已改变，请重新核对")
        except BaseException:
            self.executor.stop_task(task_id)
            raise

    def definitions(self, task: _ToolTask) -> list[ToolDefinition]:
        return TOOLS

    def _mount(self, repo: Repository, path: Path, access: str, kind: str, branch: str) -> WorkspaceMount:
        """核对工作区路径及其 Git 归属，为 worktree 附加管理目录隔离要求。

        Args:
            repo: 当前授权对应的仓库登记项。
            path: 任务保存的工作区位置。
            access: 此次允许的访问级别。
            kind: 任务使用的 clone 或 worktree 模式。
            branch: 登记的任务分支，worktree 模式下必须与目录匹配。

        Returns:
            交给执行器的工作区挂载说明。

        Raises:
            ValueError: 工作区不受 SA 管理或 Git 元数据归属异常。
        """
        absolute = path.resolve()
        if kind == "worktree":
            if not self.worktree_enabled:
                raise ValueError("当前环境未启用 worktree 挂载")
            if not isinstance(branch, str) or not re.fullmatch(r"sa/bug-[A-Za-z0-9-]+-[a-f0-9]{12}", branch):
                raise ValueError("worktree 任务分支无效")
            parent = repo.clone_path.resolve() / ".sa-worktrees"
            name = branch.removeprefix("sa/")
            marker = absolute / ".git"
            if (
                absolute != parent / name
                or parent.resolve() != parent
                or not marker.is_file()
                or marker.resolve() != marker
                or marker.stat().st_size > 4096
            ):
                raise ValueError("worktree 的路径或 Git 管理入口与已登记任务不符")
            pointer = marker.read_text(encoding="utf-8").strip()
            admin = Path(pointer.removeprefix("gitdir: ")).resolve()
            common = repo.clone_path.resolve() / ".git"
            if (
                not pointer.startswith("gitdir: ")
                or admin.parent != common / "worktrees"
                or not (admin / "commondir").is_file()
                or (admin / (admin / "commondir").read_text(encoding="utf-8").strip()).resolve() != common
            ):
                raise ValueError("worktree 的 Git 管理目录与基础仓库不符")
            return WorkspaceMount(repo.id, absolute, access, hide_git=True)
        root = self.workspaces.clone_root
        if kind != "clone" or not root or not absolute.is_relative_to(root.resolve()) or absolute == root.resolve():
            raise ValueError("工作区路径不在 SA 管理的独立 clone 目录内")
        return WorkspaceMount(repo.id, absolute, access)

    def _active(self, db: Connection, task: _ToolTask) -> Row:
        """执行前复核运行归属、任务状态和未解析的权限指令。

        Args:
            db: 用于实时核对的事务。
            task: 工具调用携带的任务和运行标识。

        Returns:
            本次仍可使用的任务记录。

        Raises:
            ValueError: 回合已结束、已暂停或有新的权限指令待确认。
        """
        with self._lifecycle_lock:
            if (task["id"], task.get("runId")) in self._finished_runs:
                raise ValueError("此 Worker Turn 已结束，工具调用被拒绝")
        row = TaskDAO.get_by_id(db, task["id"])
        if (
            row is None
            or row["run_id"] != task.get("runId")
            or not row["run_id"]
            or row["status"] != "running"
            or row["hold_reason"]
        ):
            raise ValueError("此 Worker Turn 已结束或任务已暂停，工具调用被拒绝")
        if self.workspaces.permissions.pending(db, row):
            raise ValueError("新指令的权限意图尚未核对，工作区工具已暂停")
        return row

    def _mounts(
        self,
        db: Connection,
        row: Row,
        environment: str,
        *,
        repository_ids: Collection[str] | None = None,
    ) -> list[WorkspaceMount]:
        """按当前有效权限组装挂载，写入受限时独立核对读取权限。

        Args:
            db: 当前事务的连接。
            row: 当前任务记录。
            environment: 工作区所属执行环境。
            repository_ids: 验证时限定的仓库，开发阶段省略则按原有授权挂载。

        Returns:
            本环境可以访问的挂载列表。

        Raises:
            ValueError: 仓库配置或工作区路径已发生不允许的变化。
        """
        catalog = self.workspaces._repositories(row)
        mounts = []
        for request in WorkspaceDAO.list_requests(db, row["id"]):
            if repository_ids is not None and request["repo_id"] not in repository_ids:
                continue
            repo = catalog.get(request["repo_id"])
            if not repo or repo.environment != environment or not request["granted_access"]:
                continue
            if request["config"] != config_identity(repo):
                raise ValueError(f"仓库 {repo.id} 的配置已变更，需重新核对授权")
            if request["workspace_kind"] == "worktree" and row["workspace_kind"] != "worktree":
                # Legacy worktrees did not opt in to Docker's protected mount.
                continue
            grant = dict(request) | {
                "access": request["granted_access"],
                "decision": request["granted_decision"],
                "decision_cursor": request["granted_cursor"],
            }
            if not self.workspaces._permitted(db, row, repo, grant):
                # A write restriction is not a read revocation. Rebuild the
                # effective mounts as ro when the independent read grant survives.
                grant["access"] = "read"
                if not self.workspaces._permitted(db, row, repo, grant):
                    continue
            mounts.append(
                self._mount(
                    repo, Path(request["worktree_path"]), grant["access"], request["workspace_kind"], request["branch"]
                )
            )
        return mounts

    def _context(self, task: _ToolTask, repository_id: str) -> _WorkspaceContext:
        """在同一事务内核对工具调用的任务和仓库范围。

        Args:
            task: 当前任务。
            repository_id: 仓库 ID。

        Returns:
            仓库、有效挂载、原申请以及此后是否有新指令。

        Raises:
            ValueError: 任务不能继续执行或仓库未登记。
        """
        with self.store.transaction() as db:
            row = self._active(db, task)
            repo = self.workspaces._repositories(row).get(repository_id)
            if repo is None:
                raise ValueError("仓库未登记在当前项目中；请使用 workspace_list 中的 ID")
            mounts = self._mounts(db, row, repo.environment)
            mount = next((m for m in mounts if m.repository_id == repository_id), None)
            request = WorkspaceDAO.get_request(db, task["id"], repository_id)
            has_new_instruction = (
                request is not None and self.workspaces.instruction_cursor(db, row) > request["request_cursor"]
            )
            return _WorkspaceContext(repo, mount, mounts, request, has_new_instruction)

    def call(
        self,
        task: _ToolTask,
        name: str,
        arguments: _ToolArguments,
        call_id: str,
    ) -> dict[str, object]:
        """记录工具调用结果，等待审批或发生异常时由上层决定如何结束回合。

        Args:
            task: 本次调用绑定的任务和运行。
            name: 已注册的工作区工具名。
            arguments: 工具参数，实际执行前再次校验。
            call_id: 用于关联幂等回执的原始调用标识。

        Returns:
            宿主执行或查询得到的工具回执。

        Raises:
            WorkerToolDeferred: 操作需要等待仓库决定。
            ValueError: 参数或实时授权无效。
        """
        started = monotonic()
        scope = {
            "component": "workspace",
            "task_id": task.get("id"),
            "run_id": task.get("runId"),
            "session_id": task.get("threadId"),
            "item_id": call_id,
        }
        request = {"name": name, "arguments": arguments, "callId": call_id}
        trace_emit_safe(self.trace, "workspace.tool.started", **scope, data=request)
        try:
            result = self._call(task, name, arguments, call_id)
        except WorkerToolDeferred as error:
            trace_emit_safe(
                self.trace,
                "workspace.tool.completed",
                **scope,
                data={
                    **request,
                    "status": "waiting",
                    "output": error.output.__dict__,
                    "durationMs": round((monotonic() - started) * 1000),
                },
            )
            raise
        except Exception as error:
            trace_emit_safe(
                self.trace,
                "workspace.tool.failed",
                **scope,
                data={
                    **request,
                    "errorType": type(error).__name__,
                    "error": str(error) if isinstance(error, ValueError) else "工作区操作失败",
                    "durationMs": round((monotonic() - started) * 1000),
                },
            )
            raise
        trace_emit_safe(
            self.trace,
            "workspace.tool.completed",
            **scope,
            data={**request, "result": result, "durationMs": round((monotonic() - started) * 1000)},
        )
        return result

    def _call(
        self,
        task: _ToolTask,
        name: str,
        arguments: _ToolArguments,
        call_id: str,
    ) -> dict[str, object]:
        """校验并执行工具，按调用 ID 复用结果并记录中断状态。

        Args:
            task: 当前任务。
            name: 工具名称。
            arguments: 工具调用参数。
            call_id: 当前回合内的工具调用 ID。

        Returns:
            工具结果或已有操作的状态。

        Raises:
            ValueError: 参数无效、权限不足或调用 ID 冲突。
            WorkerToolDeferred: 仓库申请需要转交任务服务处理。
        """
        op_id = self._validate_call(task, name, arguments, call_id)
        with self.store.transaction() as db:
            row = self._active(db, task)
            if name == "workspace_list":
                return self._list_repositories(db, row)
        if name == "workspace_process":
            if arguments["action"] == "stop":
                return self.stop_task(task["id"])
            with self.store.transaction() as db:
                operation = WorkspaceDAO.get_task_operation(db, task["id"], arguments.get("operation_id", ""))
                if not operation:
                    raise ValueError("找不到本 Task 的操作记录")
                return {
                    "operationId": operation["id"],
                    "status": operation["state"],
                    "result": json.loads(operation["result"]) if operation["result"] else None,
                }
        repo_id = arguments["repository_id"]
        context = self._context(task, repo_id)
        if name == "workspace_request":
            return self._request_access(task, arguments, op_id, context)
        mount = context.mount
        if mount is None:
            raise ValueError("仓库尚未获得有效权限，请先调用 workspace_request")
        if name == "workspace_apply_patch" and mount.access != "write":
            raise ValueError("仓库只有读取权限，请先申请 write")
        raw = json.dumps(arguments, sort_keys=True, ensure_ascii=False)
        if len(raw) > 262144:
            raise ValueError("单次工具参数超过 256 KiB 限制，请拆分操作")
        with self.store.transaction() as db:
            self._active(db, task)
            previous = WorkspaceDAO.get_operation(db, op_id)
            if previous:
                if previous["tool"] != name or previous["arguments"] != raw:
                    raise ValueError("同一工具调用 ID 对应了不同操作，拒绝重复执行")
                return {
                    "operationId": op_id,
                    "status": previous["state"],
                    "result": json.loads(previous["result"]) if previous["result"] else None,
                }
            WorkspaceDAO.start_operation(db, op_id, task["id"], task["runId"], name, raw, now())
        return self._execute_operation(task, name, arguments, op_id, context)

    @staticmethod
    def _validate_call(task: _ToolTask, name: str, arguments: _ToolArguments, call_id: str) -> str:
        """按工具声明核对参数，生成限定在任务和本轮执行内的操作 ID。

        Args:
            task: 调用所属任务和回合。
            name: 工具名称。
            arguments: 模型提交的原始参数。
            call_id: 后端提供的调用标识。

        Returns:
            重复投递同一调用时复用的操作 ID。

        Raises:
            ValueError: 工具未登记、调用标识无效或参数不符合声明。
        """
        definition = next((d for d in TOOLS if d["name"] == name), None)
        if not definition or not isinstance(arguments, dict):
            raise ValueError("未知工作区工具或参数格式错误")
        if not call_id or len(call_id) > 256:
            raise ValueError("缺少有效工具调用标识")
        op_id = hashlib.sha256(f"{task['id']}:{task.get('runId')}:{call_id}".encode()).hexdigest()
        schema = definition["inputSchema"]
        if set(arguments) - set(schema["properties"]) or not set(schema["required"]).issubset(arguments):
            raise ValueError("工作区工具参数缺失或含额外字段")
        for key, value in arguments.items():
            spec = schema["properties"][key]
            valid = (
                (spec["type"] == "string" and isinstance(value, str))
                or (spec["type"] == "integer" and type(value) is int)
                or (spec["type"] == "array" and isinstance(value, list) and all(isinstance(v, str) for v in value))
            )
            if not valid or ("enum" in spec and value not in spec["enum"]):
                raise ValueError(f"工具参数 {key} 的类型或取值无效")
            minimum, maximum = spec.get("minimum", value), spec.get("maximum", value)
            if spec["type"] == "integer" and not minimum <= value <= maximum:
                unit = " 秒" if name == "workspace_exec" and key == "timeout" else ""
                raise ValueError(
                    f"工具参数 {key} 超出允许范围：实际值 {value}{unit}，允许范围 {minimum}–{maximum}{unit}"
                )
        return op_id

    def _list_repositories(self, db: Connection, row: Row) -> dict[str, object]:
        """按执行环境核对有效挂载，只向模型返回职责和授权信息。

        Args:
            db: 已核对当前回合的事务。
            row: 当前任务记录。

        Returns:
            不含宿主路径的仓库和申请清单。
        """
        repos = self.workspaces._repositories(row)
        access = {}
        for environment in {repo.environment for repo in repos.values()}:
            for mount in self._mounts(db, row, environment):
                access[mount.repository_id] = mount.access

        fields = ("repoId", "status", "reason", "access", "grantedAccess")
        requests = [
            {key: request[key] for key in fields} for request in WorkspaceDAO.list_repository_requests(db, row["id"])
        ]
        repositories = []
        for repo in repos.values():
            repositories.append(
                {
                    "id": repo.id,
                    "description": repo.description,
                    "role": repo.role,
                    "environment": repo.environment,
                    "effectiveAccess": access.get(repo.id, "none"),
                    "permissionIntent": self.workspaces.permissions.effects(db, row, repo),
                }
            )
        return {"repositories": repositories, "requests": requests}

    def _request_access(
        self,
        task: _ToolTask,
        arguments: _ToolArguments,
        op_id: str,
        context: _WorkspaceContext,
    ) -> dict[str, object]:
        """核对既有授权，只有需要新决定时才保存申请并中断当前回合。

        Args:
            task: 申请所属任务。
            arguments: 仓库、权限和理由。
            op_id: 用于核对重复申请的操作 ID。
            context: 调用时的仓库授权快照。

        Returns:
            可直接使用的挂载，或无法重复申请的原因。

        Raises:
            ValueError: 申请理由无效、回合失效或调用标识冲突。
            WorkerToolDeferred: 已保存新申请，等待任务服务处理。
        """
        name = "workspace_request"
        repo_id = arguments["repository_id"]
        repo, mount, request = context.repository, context.mount, context.request
        access = arguments["access"]
        reason = arguments["reason"].strip()
        if not reason or len(reason) > 4000:
            raise ValueError("仓库请求需要 1–4000 字的原因")
        if mount and (mount.access == "write" or access == "read"):
            return {
                "status": "ready",
                "repositoryId": repo_id,
                "access": mount.access,
                "path": f"/workspace/{repo_id}",
                "environment": repo.environment,
            }
        if (
            request
            and request["workspace_kind"] == "worktree"
            and request["worktree_path"]
            and task.get("workspaceKind") != "worktree"
        ):
            return {"status": "blocked", "reason": "原任务保留旧 worktree，不自动移动数据；请建立新任务使用独立 clone"}
        if request and request["access"] == access and not context.has_new_instruction:
            if request["status"] == "denied":
                return {"status": "denied", "reason": "用户已拒绝该权限；保持已批准范围"}
            if request["status"] == "ready":
                return {"status": "blocked", "reason": "原权限已被后续指令限制；请向用户说明后重新授权"}
        output = WorkerOutput("repository_request", reason, repo_id, access)
        raw = json.dumps(arguments, sort_keys=True, ensure_ascii=False)
        result = {"kind": output.kind, "text": reason, "repository_id": repo_id, "access": access}
        with self.store.transaction() as db:
            self._active(db, task)
            previous = WorkspaceDAO.get_operation(db, op_id)
            if previous and (previous["tool"] != name or previous["arguments"] != raw):
                raise ValueError("同一工具调用 ID 对应了不同操作")
            WorkspaceDAO.defer_request(db, op_id, task["id"], task["runId"], name, raw, result, now())
        raise WorkerToolDeferred(output)

    def _execute_operation(
        self,
        task: _ToolTask,
        name: str,
        arguments: _ToolArguments,
        op_id: str,
        context: _WorkspaceContext,
    ) -> dict[str, object]:
        """执行已登记的操作，期间持续复核挂载，结束后记录结果。

        Args:
            task: 执行中的任务。
            name: 已核对权限的工具名。
            arguments: 按工具声明校验过的参数。
            op_id: 已登记、尚未完成的操作 ID。
            context: 操作开始前的仓库与挂载快照。

        Returns:
            含操作 ID、状态与结果的工具响应。
        """
        repo_id = arguments["repository_id"]
        done = threading.Event()

        def monitor() -> None:
            """权限变化或无法核对时停止进行中的容器操作。"""
            while not done.wait(0.2):
                try:
                    current = self._context(task, repo_id)
                    authorized = current.mount is not None and current.mounts == context.mounts
                except (ValueError, RuntimeError, OSError):
                    authorized = False
                if not authorized:
                    self.executor.stop_task(task["id"])
                    return

        watcher = threading.Thread(target=monitor, name="workspace-permissions", daemon=True)
        watcher.start()
        try:
            params = (task["id"], context.repository.environment, context.mounts)
            if name == "workspace_read":
                result = self.executor.read_file(
                    *params, repo_id, arguments["path"], arguments.get("offset", 0), arguments.get("limit", 12000)
                )
            elif name == "workspace_apply_patch":
                result = self.executor.apply_patch(
                    *params, repo_id, arguments["path"], arguments["old_text"], arguments["new_text"]
                )
            elif name == "workspace_git":
                result = inspect_changes(context.mount.path, context.request["branch"], arguments["action"])
                # 宿主查询无法靠停止容器撤销，返回前再次核对权限。
                if self._context(task, repo_id).mount != context.mount:
                    raise ValueError("Git 查询期间仓库权限已改变")
            else:
                cwd = arguments.get("cwd", ".")
                if cwd.startswith(("/", "\\")) or ".." in cwd.replace("\\", "/").split("/") or ":" in cwd:
                    raise ValueError("cwd 必须是仓库内相对目录")
                result = self.executor.execute(
                    *params,
                    arguments["argv"],
                    cwd=f"/workspace/{repo_id}/" + cwd,
                    timeout=arguments.get("timeout", EXEC_TIMEOUT_DEFAULT),
                )
            state = result.get("status", "completed")
            if state not in ("completed", "failed", "cancelled", "timed_out"):
                state = "completed"
        except (ValueError, RuntimeError, OSError) as exc:
            result, state = {"error": str(exc)}, "failed"
        except BaseException:
            with self.store.transaction() as db:
                WorkspaceDAO.mark_operation_uncertain(db, op_id, now())
            raise
        finally:
            done.set()
            watcher.join(timeout=15)
        with self.store.transaction() as db:
            WorkspaceDAO.finish_operation(db, op_id, state, result, now())
        return {"operationId": op_id, "status": state, "result": result}

    def stop_task(self, task_id: str) -> StopResult:
        return self.executor.stop_task(task_id)

    def recover_deferred(self, task: _ToolTask, session_id: str, turn_id: str) -> WorkerOutput | None:
        """在原生回合确认结束后核对待处理的仓库申请。

        Args:
            task: 当前任务。
            session_id: 原生会话 ID。
            turn_id: 原生回合 ID。

        Returns:
            唯一匹配的申请，无法唯一确定时为 None。
        """
        # Called only after the runtime confirms this exact native Turn is terminal.
        with self.store.transaction() as db:
            rows = WorkspaceDAO.list_deferred_results(db, task["id"], session_id, turn_id)
        if len(rows) != 1:
            return None
        value = json.loads(rows[0]["result"])
        return WorkerOutput(value["kind"], value["text"], value["repository_id"], value["access"])

    def finish_turn(self, task: _ToolTask) -> None:
        """记录回合已结束，再通知执行器停止该任务的容器。

        Args:
            task: 需要关闭工具访问的任务和运行。
        """
        # No background command may outlive its Turn. Source clones remain on disk.
        with self._lifecycle_lock:
            self._finished_runs.add((task["id"], task.get("runId")))
        self.executor.stop_task(task["id"])
