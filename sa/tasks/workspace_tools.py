"""Task-bound tools: authorize first, execute through Docker, retain actual results."""

from __future__ import annotations

import hashlib
import json
import re
import threading
from pathlib import Path
from time import monotonic

from ..db.store import now
from ..db.task_dao import TaskDAO
from ..db.workspace_dao import WorkspaceDAO
from ..execution.docker import WorkspaceMount
from ..observability import safe_emit
from ..repositories.git import inspect_changes
from ..workers.runtime import WorkerOutput, WorkerToolDeferred
from .workspaces import _config_identity


def _tool(name, description, properties, required):
    return {"type": "function", "name": name, "description": description,
            "inputSchema": {"type": "object", "properties": properties, "required": required,
                            "additionalProperties": False}}


STRING = {"type": "string"}
REPO = {"repository_id": STRING}
EXEC_TIMEOUT_MIN = 1
EXEC_TIMEOUT_MAX = 300
EXEC_TIMEOUT_DEFAULT = 60
EXEC_TIMEOUT_DESCRIPTION = f"单位为秒，允许 {EXEC_TIMEOUT_MIN}–{EXEC_TIMEOUT_MAX}，默认 {EXEC_TIMEOUT_DEFAULT}"
TOOLS = [
    _tool("workspace_list", "列出本 Task 的已登记仓库及实际读取/写入权限；不接受宿主路径。", {}, []),
    _tool("workspace_request", "申请仓库读取或修改权限；范围内自动准备，超出范围只问用户一次。",
          REPO | {"access": {"type": "string", "enum": ["read", "write"]}, "reason": STRING},
          ["repository_id", "access", "reason"]),
    _tool("workspace_read", "在隔离容器中读取已授权仓库的相对文件路径。",
          REPO | {"path": STRING, "offset": {"type": "integer"}, "limit": {"type": "integer"}},
          ["repository_id", "path"]),
    _tool("workspace_apply_patch", "在可写仓库中唯一匹配替换 old_text；old_text 为空仅允许新建文件。",
          REPO | {"path": STRING, "old_text": STRING, "new_text": STRING},
          ["repository_id", "path", "old_text", "new_text"]),
    _tool("workspace_exec", f"在 Docker 中执行 argv 数组并返回真实退出码和有界输出。cwd 为仓库内相对目录。timeout {EXEC_TIMEOUT_DESCRIPTION}。",
          REPO | {"argv": {"type": "array", "items": STRING}, "cwd": STRING,
                  "timeout": {"type": "integer", "minimum": EXEC_TIMEOUT_MIN, "maximum": EXEC_TIMEOUT_MAX,
                              "description": EXEC_TIMEOUT_DESCRIPTION}}, ["repository_id", "argv"]),
    _tool("workspace_git", "只读查询本 Task 仓库的 Git 状态或当前改动统计，worktree 模式也支持。",
          REPO | {"action": {"type": "string", "enum": ["status", "diff"]}}, ["repository_id", "action"]),
    _tool("workspace_process", "查询本 Task 操作的持久化结果，或停止本 Task 的容器命令。",
          {"action": {"type": "string", "enum": ["query", "stop"]}, "operation_id": STRING}, ["action"]),
]


class WorkspaceTools:
    def __init__(self, workspaces, executor, *, trace=None, worktree_enabled: bool = False):
        self.trace = trace
        self.workspaces, self.executor = workspaces, executor
        self.store = workspaces.store
        self.worktree_enabled = worktree_enabled
        self._finished_runs: set[tuple[str, str]] = set()
        self._lifecycle_lock = threading.Lock()
        self.workspaces.prepare_environment = self.prepare_environment

    def prepare_environment(self, task_id, run_id, repo, workspace, access):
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
        task = {"id": task_id, "runId": run_id}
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

    def definitions(self, task: dict) -> list[dict]:
        return TOOLS

    def _mount(self, repo, path: Path, access: str, kind: str, branch: str) -> WorkspaceMount:
        absolute = path.resolve()
        if kind == "worktree":
            if not self.worktree_enabled:
                raise ValueError("当前环境未启用 worktree 挂载")
            if not isinstance(branch, str) or not re.fullmatch(r"sa/bug-[A-Za-z0-9-]+-[a-f0-9]{12}", branch):
                raise ValueError("worktree 任务分支无效")
            parent = repo.clone_path.resolve() / ".sa-worktrees"
            name = branch.removeprefix("sa/")
            marker = absolute / ".git"
            if (absolute != parent / name
                    or parent.resolve() != parent or not marker.is_file() or marker.resolve() != marker
                    or marker.stat().st_size > 4096):
                raise ValueError("worktree 的路径或 Git 管理入口与已登记任务不符")
            pointer = marker.read_text(encoding="utf-8").strip()
            admin = Path(pointer.removeprefix("gitdir: ")).resolve()
            common = repo.clone_path.resolve() / ".git"
            if (not pointer.startswith("gitdir: ") or admin.parent != common / "worktrees"
                    or not (admin / "commondir").is_file()
                    or (admin / (admin / "commondir").read_text(encoding="utf-8").strip()).resolve() != common):
                raise ValueError("worktree 的 Git 管理目录与基础仓库不符")
            return WorkspaceMount(repo.id, absolute, access, hide_git=True)
        root = self.workspaces.clone_root
        if kind != "clone" or not root or not absolute.is_relative_to(root.resolve()) or absolute == root.resolve():
            raise ValueError("工作区路径不在 SA 管理的独立 clone 目录内")
        return WorkspaceMount(repo.id, absolute, access)

    def _active(self, db, task):
        with self._lifecycle_lock:
            if (task["id"], task.get("runId")) in self._finished_runs:
                raise ValueError("此 Worker Turn 已结束，工具调用被拒绝")
        row = TaskDAO.get_by_id(db, task["id"])
        if (row is None or row["run_id"] != task.get("runId") or not row["run_id"]
                or row["status"] != "running" or row["hold_reason"]):
            raise ValueError("此 Worker Turn 已结束或任务已暂停，工具调用被拒绝")
        if self.workspaces.permissions.pending(db, row):
            raise ValueError("新指令的权限意图尚未核对，工作区工具已暂停")
        return row

    def _mounts(self, db, row, environment, *, repository_ids=None):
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
            if request["config"] != _config_identity(repo):
                raise ValueError(f"仓库 {repo.id} 的配置已变更，需重新核对授权")
            if request["workspace_kind"] == "worktree" and row["workspace_kind"] != "worktree":
                # Legacy worktrees did not opt in to Docker's protected mount.
                continue
            grant = dict(request) | {"access": request["granted_access"],
                                     "decision": request["granted_decision"],
                                     "decision_cursor": request["granted_cursor"]}
            if not self.workspaces._permitted(db, row, repo, grant):
                # A write restriction is not a read revocation. Rebuild the
                # effective mounts as ro when the independent read grant survives.
                grant["access"] = "read"
                if not self.workspaces._permitted(db, row, repo, grant):
                    continue
            mounts.append(self._mount(repo, Path(request["worktree_path"]), grant["access"],
                                      request["workspace_kind"], request["branch"]))
        return mounts

    def _context(self, task, repository_id):
        """在同一事务内核对工具调用的任务和仓库范围。

        Args:
            task: 当前任务。
            repository_id: 仓库 ID。

        Returns:
            目标仓库、当前挂载、可用挂载列表和申请详情。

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
            value = dict(request) if request else None
            if value is not None:
                value["newInstruction"] = self.workspaces.instruction_cursor(db, row) > value["request_cursor"]
            return repo, mount, mounts, value

    def call(self, task: dict, name: str, arguments: dict, call_id: str) -> dict:
        started = monotonic()
        scope = {"component": "workspace", "task_id": task.get("id"), "run_id": task.get("runId"),
                 "session_id": task.get("threadId"), "item_id": call_id}
        request = {"name": name, "arguments": arguments, "callId": call_id}
        safe_emit(self.trace, "workspace.tool.started", **scope, data=request)
        try:
            result = self._call(task, name, arguments, call_id)
        except WorkerToolDeferred as error:
            safe_emit(self.trace, "workspace.tool.completed", **scope,
                      data={**request, "status": "waiting", "output": error.output.__dict__,
                            "durationMs": round((monotonic() - started) * 1000)})
            raise
        except Exception as error:
            safe_emit(self.trace, "workspace.tool.failed", **scope,
                      data={**request, "errorType": type(error).__name__,
                            "error": str(error) if isinstance(error, ValueError) else "工作区操作失败",
                            "durationMs": round((monotonic() - started) * 1000)})
            raise
        safe_emit(self.trace, "workspace.tool.completed", **scope,
                  data={**request, "result": result, "durationMs": round((monotonic() - started) * 1000)})
        return result

    def _call(self, task: dict, name: str, arguments: dict, call_id: str) -> dict:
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
            valid = ((spec["type"] == "string" and isinstance(value, str))
                     or (spec["type"] == "integer" and type(value) is int)
                     or (spec["type"] == "array" and isinstance(value, list) and all(isinstance(v, str) for v in value)))
            if not valid or ("enum" in spec and value not in spec["enum"]):
                raise ValueError(f"工具参数 {key} 的类型或取值无效")
            minimum, maximum = spec.get("minimum", value), spec.get("maximum", value)
            if spec["type"] == "integer" and not minimum <= value <= maximum:
                unit = " 秒" if name == "workspace_exec" and key == "timeout" else ""
                raise ValueError(f"工具参数 {key} 超出允许范围：实际值 {value}{unit}，允许范围 {minimum}–{maximum}{unit}")
        with self.store.transaction() as db:
            row = self._active(db, task)
            if name == "workspace_list":
                repos = self.workspaces._repositories(row)
                access = {mount.repository_id: mount.access for environment in {r.environment for r in repos.values()}
                          for mount in self._mounts(db, row, environment)}
                # 面板可查看宿主工作区信息；模型只拿仓库标识、职责和权限状态。
                requests = [{key: request[key] for key in ("repoId", "status", "reason", "access", "grantedAccess")}
                            for request in WorkspaceDAO.list_repository_requests(db, row["id"])]
                return {"repositories": [{"id": repo.id, "description": repo.description, "role": repo.role,
                        "environment": repo.environment, "effectiveAccess": access.get(repo.id, "none"),
                        "permissionIntent": self.workspaces.permissions.effects(db, row, repo)} for repo in repos.values()],
                        "requests": requests}
        if name == "workspace_process":
            if arguments["action"] == "stop":
                return self.stop_task(task["id"])
            with self.store.transaction() as db:
                operation = WorkspaceDAO.get_task_operation(db, task["id"], arguments.get("operation_id", ""))
                if not operation:
                    raise ValueError("找不到本 Task 的操作记录")
                return {"operationId": operation["id"], "status": operation["state"],
                        "result": json.loads(operation["result"]) if operation["result"] else None}
        repo_id = arguments["repository_id"]
        repo, mount, mounts, request = self._context(task, repo_id)
        if name == "workspace_request":
            access = arguments["access"]
            reason = arguments["reason"].strip()
            if not reason or len(reason) > 4000:
                raise ValueError("仓库请求需要 1–4000 字的原因")
            if mount and (mount.access == "write" or access == "read"):
                return {"status": "ready", "repositoryId": repo_id, "access": mount.access,
                        "path": f"/workspace/{repo_id}", "environment": repo.environment}
            if (request and request["workspace_kind"] == "worktree" and request["worktree_path"]
                    and task.get("workspaceKind") != "worktree"):
                return {"status": "blocked", "reason": "原任务保留旧 worktree，不自动移动数据；请建立新任务使用独立 clone"}
            if request and request["status"] == "denied" and request["access"] == access and not request["newInstruction"]:
                return {"status": "denied", "reason": "用户已拒绝该权限；保持已批准范围"}
            if request and request["status"] == "ready" and request["access"] == access and not request["newInstruction"]:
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
                return {"operationId": op_id, "status": previous["state"],
                        "result": json.loads(previous["result"]) if previous["result"] else None}
            WorkspaceDAO.start_operation(db, op_id, task["id"], task["runId"], name, raw, now())
        # State changes invalidate an in-flight operation too, not just the next tool call.
        done = threading.Event()
        def monitor():
            while not done.wait(0.2):
                try:
                    _, current, current_mounts, _ = self._context(task, repo_id)
                    if current is None or current_mounts != mounts:
                        raise ValueError("权限已改变")
                except (ValueError, RuntimeError, OSError):
                    self.executor.stop_task(task["id"])
                    return
        watcher = threading.Thread(target=monitor, name="workspace-permissions", daemon=True)
        watcher.start()
        try:
            params = (task["id"], repo.environment, mounts)
            if name == "workspace_read":
                result = self.executor.read_file(*params, repo_id, arguments["path"],
                                                arguments.get("offset", 0), arguments.get("limit", 12000))
            elif name == "workspace_apply_patch":
                result = self.executor.apply_patch(*params, repo_id, arguments["path"],
                                                  arguments["old_text"], arguments["new_text"])
            elif name == "workspace_git":
                result = inspect_changes(mount.path, request["branch"], arguments["action"])
                # Discard the host query output if access changed during it.
                _, current, _, _ = self._context(task, repo_id)
                if current != mount:
                    raise ValueError("Git 查询期间仓库权限已改变")
            else:
                cwd = arguments.get("cwd", ".")
                if cwd.startswith(("/", "\\")) or ".." in cwd.replace("\\", "/").split("/") or ":" in cwd:
                    raise ValueError("cwd 必须是仓库内相对目录")
                result = self.executor.execute(*params, arguments["argv"],
                    cwd=f"/workspace/{repo_id}/" + cwd, timeout=arguments.get("timeout", EXEC_TIMEOUT_DEFAULT))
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

    def stop_task(self, task_id: str) -> dict:
        return self.executor.stop_task(task_id)

    def recover_deferred(self, task: dict, session_id: str, turn_id: str) -> WorkerOutput | None:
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

    def finish_turn(self, task: dict) -> None:
        # No background command may outlive its Turn. Source clones remain on disk.
        with self._lifecycle_lock:
            self._finished_runs.add((task["id"], task.get("runId")))
        self.executor.stop_task(task["id"])
