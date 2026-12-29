"""Assemble the local task service, its backends and its input sources."""

import hashlib
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from typing import NotRequired, TypedDict

from .db.store import Store
from .errors import BackendError
from .observability import create_trace
from .repositories import RepositoryCatalog
from .routing.deepseek import DeepSeekRouter
from .routing.demo import DemoRouter
from .routing.local import LocalRouter
from .sources.coding.env import project_values
from .sources.coding.inbox import DefectInbox
from .sources.coding.source import CodingSource
from .sources.pipeline import SourcePipeline
from .sources.trigger import Trigger
from .tasks.scheduler import Scheduler
from .tasks.service import TaskService
from .workers.acp import ACPWorkerRuntime, probe_acp
from .workers.catalog import (
    WorkerType,
    WorkerTypeCatalog,
    WorkerTypeState,
    homes_overlap,
)
from .workers.codex import CodexWorkerRuntime
from .workers.delivery import DeliveryJournal
from .workers.demo import DemoWorkerRuntime
from .workers.runtime import WorkerRuntime
from .workers.tools import WorkerIdentity, WorkerTools
from .workers.worker import Workers


def state_root() -> Path:
    if os.name == "nt":
        return Path(os.environ["LOCALAPPDATA"]) / "LazyHzSuperAgent"
    return Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state")) / "lazyhz-superagent"


def codex_settings(env) -> tuple[Path, Path]:
    binary = Path(env.get("SA_CODEX_BIN") or "")
    if not binary.is_absolute() or not binary.is_file() or (os.name == "nt" and binary.suffix.lower() != ".exe"):
        raise ValueError("SA_CODEX_BIN 需要指向独立安装的 Codex CLI 可执行文件")
    mode = auth_mode(env)
    if env.get("SA_CODEX_HOME"):
        home = Path(env["SA_CODEX_HOME"]).resolve()
        if mode == "siwc":
            home = home / "siwc"
    else:
        home = state_root() / ("codex-home-siwc" if mode == "siwc" else "codex-home")
    home = home.resolve()
    desktop_homes = {(Path.home() / ".codex").resolve()}
    if env.get("CODEX_HOME"):
        desktop_homes.add(Path(env["CODEX_HOME"]).resolve())
    if any(home == path or home.is_relative_to(path) for path in desktop_homes):
        raise ValueError("SA_CODEX_HOME 需要使用 SA 的独立目录")
    return binary, home


def auth_mode(env) -> str:
    mode = env.get("SA_CODEX_AUTH_MODE") or "siwc"
    if mode not in ("siwc", "cli"):
        raise ValueError("SA_CODEX_AUTH_MODE 可选 siwc 或 cli；不会自动切换认证或付费方式")
    return mode


def runtime_settings(env, project_root: Path) -> dict[str, str]:
    """Read only documented keys; OAuth credentials never come from project env files."""
    names = ("SA_CODEX_BIN", "SA_CODEX_HOME", "SA_CODEX_AUTH_MODE", "SA_CODEX_MODEL",
             "SA_TRACE_ENABLED", "SA_CODEX_ROLLOUT_TRACE", "DEEPSEEK_API_KEY", "SA_DEEPSEEK_MODEL",
             "SA_WORKSPACE_EXECUTION", "SA_DOCKER_BIN", "SA_WORKTREE_ENABLED")
    settings = dict(env)
    settings.update({key: value for key, value in project_values(env, project_root, *names).items() if value})
    if settings.get("SA_CODEX_HOME"):
        settings["SA_CODEX_HOME"] = str((project_root / settings["SA_CODEX_HOME"]).resolve())
    return settings


def siwc_auth():
    from .auth import SiwcAuth
    return SiwcAuth(state_root() / "auth-siwc")


class AuthenticationState(TypedDict):
    """工作台允许展示的本机认证摘要，不含原始凭据。"""

    mode: str
    authenticated: NotRequired[bool]
    planAuthorized: NotRequired[bool]
    suspended: NotRequired[bool]
    restartRequired: NotRequired[bool]
    reason: NotRequired[str | None]
    email: NotRequired[str]


def _codex_unavailable_reason(auth: AuthenticationState) -> str | None:
    """只检查本机已知的授权状态，实际调用仍由 Codex 复核。"""
    if auth["mode"] != "siwc":
        return None
    if auth.get("suspended"):
        return "Codex 授权已暂停，请在本机核对登录状态"
    if auth.get("restartRequired"):
        return "Codex 授权已变化，请重启 SA"
    if not auth.get("authenticated"):
        return "Codex 尚未登录，请在本机运行 python -m sa --login"
    if not auth.get("planAuthorized"):
        return "Codex 尚未获得订阅授权，请在本机重新授权"
    return None


class Application:
    def __init__(self, mode: str, directory: Path, env, *, project_root: Path | None = None):
        self.mode = mode
        project_root = (project_root or Path.cwd()).resolve()
        env = runtime_settings(env, project_root)
        self.auth = None
        self.auth_mode = "disabled"
        self._worker_types_path = project_root / ".sa" / "workers.toml"
        self._reload_lock = threading.Lock()
        self._directory = directory.resolve()
        self._protected_homes = {self._directory / "worker", state_root() / "codex-home",
                                 state_root() / "codex-home-siwc", state_root() / "auth-siwc"}
        self._protected_homes.update(Path(env[key]).resolve() for key in ("SA_CODEX_HOME", "CODEX_HOME")
                                     if env.get(key))
        self._rollout = env.get("SA_CODEX_ROLLOUT_TRACE", "0").lower() in ("1", "true", "yes")
        self._codex_error: str | None = None
        catalog = RepositoryCatalog.load(project_root / ".sa" / "repositories.toml")
        environment_file = project_root / ".sa" / "environments.toml"
        execution = env.get("SA_WORKSPACE_EXECUTION") or ("docker" if environment_file.is_file() else "disabled")
        if execution not in ("docker", "disabled"):
            raise ValueError("SA_WORKSPACE_EXECUTION 可选 docker 或 disabled")
        if mode == "worker" and execution != "docker":
            raise ValueError("本地真实 Worker 模式需要配置 Docker 工作区（.sa/environments.toml）")
        projects = catalog.local_projects() if mode in ("worker", "live") else []
        self.local_projects = projects if execution == "docker" else []
        self.workspace_tools = None
        self.workspace_executor = None
        if mode == "demo":
            router = DemoRouter()
            self._worker_types = WorkerTypeCatalog.demo()
        elif mode in ("live", "worker"):
            if mode == "live" and not env.get("DEEPSEEK_API_KEY"):
                raise ValueError("live 模式需要 DEEPSEEK_API_KEY")
            self._worker_types = WorkerTypeCatalog.load(self._worker_types_path)
            try:
                binary, home = codex_settings(env)
            except ValueError as error:
                if not self._worker_types.acp_types:
                    raise
                self._codex_error = str(error)
                self._codex = self._worker_types.get("codex")
            else:
                self.auth_mode = auth_mode(env)
                self.auth = siwc_auth() if self.auth_mode == "siwc" else None
                self._codex = WorkerType("codex", "Codex", "codex", binary, home=home,
                                         account_ref=self.auth_mode, model=env.get("SA_CODEX_MODEL") or None)
                self._protected_homes.add(home)
            if mode == "worker":
                router = LocalRouter()
        else:
            raise ValueError("SA_MODE 可选 demo、worker 或 live")
        self.store = Store(directory)
        # Observation is optional: it owns a separate store and never controls delivery.
        enabled = env.get("SA_TRACE_ENABLED", "0").lower() in ("1", "true", "yes")
        self.trace = create_trace(directory / "trace", enabled=enabled)
        try:
            if mode != "demo":
                self._worker_types = self._configure_worker_types(self._worker_types)
            if mode == "live":
                router = DeepSeekRouter(env["DEEPSEEK_API_KEY"], env.get("SA_DEEPSEEK_MODEL") or "deepseek-flash",
                                        thinking_enabled=self.store.router_thinking_enabled)
            self.workers = Workers(self._create_runtime, ensure_active=self._ensure_binding)
            self.service = TaskService(self.store, router, self.workers, catalog, trace=self.trace,
                                       get_worker_types=self._get_worker_types)
            if mode == "live":
                self.service.routers_by_source["local"] = LocalRouter()
            if execution == "docker":
                from .execution.docker import DockerExecutor
                from .execution.environments import EnvironmentCatalog
                from .tasks.workspace_tools import WorkspaceTools
                environments = EnvironmentCatalog.load(environment_file)
                self.workspace_executor = DockerExecutor(directory / "containers", environments,
                                                          docker_bin=env.get("SA_DOCKER_BIN") or "docker")
                self.service.workspaces.clone_root = directory / "workspaces"
                self.workspace_tools = WorkspaceTools(
                    self.service.workspaces, self.workspace_executor, trace=self.trace,
                    worktree_enabled=env.get("SA_WORKTREE_ENABLED", "").lower() in ("1", "true", "yes"),
                )
                self.workers.tools = self.workspace_tools
            from .verification.engine import Verification
            self.service.verification = Verification(self.service, project_root / ".sa" / "verification-skills",
                                                     self.workspace_tools)
            self.scheduler = Scheduler(self.service)
            self.inputs = SourcePipeline(self.service)
            self.source = (CodingSource.from_env(env, self.store, self.inputs, project_root=project_root,
                                                 inbox=DefectInbox(self.store))
                           if mode == "live" else None)
            self.service.workspaces.source_projects.update(
                {"local:" + project["id"]: project["id"] for project in self.local_projects})
            self.coding_project = None
            if self.source:
                self.coding_project = next(
                    (project for project in projects if project["id"] == self.source.config.project),
                    None,
                )
                self.service.workspaces.source_projects[self.source.config.source_instance] = self.source.config.project
                self.service.materials.loaders[self.source.config.source_instance] = self.source.fetch_attachment
            elif mode == "demo":
                self.service.workspaces.source_projects["demo"] = "demo"
        except BaseException:
            if self.workspace_executor:
                self.workspace_executor.close()
            self.store.close()
            self.trace.close()
            raise
        self._stop = threading.Event()
        self._poller = None
        self.last_scan = None
        self.source_error = ""

    def create_local_task(self, *, event_id: str, project: str, title: str,
                          instruction: str, description: str = "", criteria_draft: str = "",
                          worker_type_id: str | None = None) -> str:
        """在当前工作台创建本地任务，项目由本机登记表限定。

        Args:
            event_id: 客户端生成的提交标识，重试时沿用。
            project: 本地项目 ID。
            title: 任务标题。
            instruction: 用户指令。
            description: 补充描述。
            criteria_draft: 逐行填写的验收条件草稿。
            worker_type_id: 显式选择的类型 ID，省略时由受理入口解析默认值。

        Returns:
            新任务或同一提交已创建的任务 ID。
        """
        if self.workspace_tools is None:
            raise ValueError("本地新建任务需要启用 Docker 工作区")
        if project not in {item["id"] for item in self.local_projects}:
            raise ValueError("请从当前后台配置的仓库项目中选择")
        trigger = Trigger(source="local", source_instance="local:" + project, event_id=event_id,
                          thread_id="local:" + event_id, issue="LOCAL-" + event_id,
                          title=title, actor_id="owner", content=instruction, description=description,
                          criteria_draft=criteria_draft, worker_type_id=worker_type_id)
        task_id = self.inputs.accept(trigger)
        self.scheduler.wake()
        return task_id

    def start(self) -> None:
        self.scheduler.start()
        if self.source:
            self._poller = threading.Thread(target=self._poll, name="coding-poll")
            self._poller.start()

    def _poll(self) -> None:
        failures = 0
        while not self._stop.is_set():
            started = monotonic()
            try:
                self.source.poll()
                self.last_scan = datetime.now(UTC).isoformat()
                self.source_error = ""
                failures = 0
            except (ValueError, RuntimeError, OSError) as exc:
                self.source_error = str(exc)
                failures += 1
            finally:
                self.scheduler.wake()
            if failures:
                delay = min(600, 60 * 2 ** min(failures, 4))
            else:
                delay = max(0, 60 - (monotonic() - started))
            self._stop.wait(delay)

    def _probe_type(self, worker_type: WorkerType) -> str | None:
        """仅在启动或重载时握手。失败只影响该类型，不向客户端暴露启动参数。"""
        if not worker_type.command or not worker_type.command.is_file():
            return "找不到 ACP Agent 程序"
        if worker_type.home and any(homes_overlap(worker_type.home, path.resolve()) for path in self._protected_homes):
            return "ACP Agent 不能与 Codex 登录目录或 Worker 数据目录重叠"
        try:
            with TemporaryDirectory(prefix="sa-acp-") as scratch:
                probe_acp(worker_type, Path(scratch))
        except BackendError as error:
            return str(error)
        except OSError:
            return "无法创建或清理 ACP 探测目录"
        return None

    def _configure_worker_types(self, catalog: WorkerTypeCatalog) -> WorkerTypeCatalog:
        """在数据库事务及 Worker 锁外探测已确认隔离的类型。"""
        candidates = catalog.acp_types
        probes: dict[str, str | None] = {}
        if candidates:
            with ThreadPoolExecutor(max_workers=4, thread_name_prefix="acp-probe") as pool:
                probes = {item.id: result for item, result in zip(candidates, pool.map(self._probe_type, candidates))}
        return catalog.configured(self._codex, probes).with_codex_status(self._codex_error)

    def _ensure_binding(self, identity: WorkerIdentity) -> None:
        """缓存命中、启动和工具调用时核对当前目录，禁止替换旧委派。"""
        self._worker_types.get_bound(identity.worker_type_id, identity.config_id)

    def _create_runtime(self, identity: WorkerIdentity, tools: WorkerTools | None) -> WorkerRuntime:
        """按委派所选的协议构造独立实例，首次执行时再启动 Agent。"""
        selected = self._worker_types.get_bound(identity.worker_type_id, identity.config_id)
        if selected.runtime == "demo":
            return DemoWorkerRuntime()
        key = hashlib.sha256(identity.worker_id.encode()).hexdigest()
        workspace = self._directory / "worker" / key
        if selected.runtime == "acp":
            return ACPWorkerRuntime(selected, workspace, tools, journal=DeliveryJournal(self.store, identity),
                                    ensure_active=lambda: self._ensure_binding(identity))
        if selected.runtime != "codex" or selected.command is None or selected.home is None:
            raise BackendError("Worker 运行时缺少有效配置")
        rollout = self.trace.enabled and self._rollout
        return CodexWorkerRuntime(str(selected.command), selected.home, workspace, tools,
                                  auth=self.auth, model=selected.model, trace=self.trace,
                                  rollout_root=self._directory / "trace" / "codex-rollouts" / key if rollout else None)

    def _get_authentication(self) -> AuthenticationState:
        """读取本机授权摘要，不启动 Worker 或请求远端。"""
        authentication: AuthenticationState = {"mode": self.auth_mode}
        if self.auth:
            try:
                status = self.auth.status()
                # Never serialize the credential store or raw provider responses to the browser.
                authentication.update({key: status[key] for key in
                    ("authenticated", "planAuthorized", "suspended", "reason", "email") if key in status})
            except (RuntimeError, OSError, ValueError):
                authentication.update(authenticated=False, suspended=True, reason="credential_store_error")
            authentication["restartRequired"] = self.workers.auth_restart_required
        return authentication

    def _get_worker_types(self, auth: AuthenticationState | None = None) -> WorkerTypeCatalog:
        """工作台和任务受理共用当前目录与可用性规则。"""
        if auth is None:
            auth = self._get_authentication()
        return self._worker_types.with_codex_status(self._codex_error or _codex_unavailable_reason(auth))

    def reload_worker_types(self) -> WorkerTypeState:
        """完整校验本机配置后替换只读目录，读取失败时原目录保持有效。"""
        if self.mode != "demo":
            with self._reload_lock:
                catalog = WorkerTypeCatalog.load(self._worker_types_path)
                self._worker_types = self._configure_worker_types(catalog)
        return self._get_worker_types().state()

    def snapshot(self) -> dict:
        """汇总当前运行状态。收件箱信源取自已启用的入口，历史任务只保留来源标记。

        Returns:
            供本地工作台展示的信源、任务及运行配置。
        """
        authentication = self._get_authentication()
        worker_types = self._get_worker_types(authentication).state()
        names = {item["id"]: item["name"] for item in worker_types["workerTypes"]}
        tasks = self.service.list_tasks()
        for task in tasks:
            task.pop("workerConfigId", None)
            if not task["workerTypeName"]:
                task["workerTypeName"] = names.get(task["workerTypeId"], task["workerTypeId"])
        defects = (self.source.inbox.snapshot(self.source.config.source_instance)
                   if self.source and self.source.inbox else None)
        inbox_sources = ["coding"] if defects is not None else []
        if self.mode == "worker" or self.local_projects:
            inbox_sources.append("local")
        elif self.mode == "demo":
            inbox_sources.append("demo")
        return {"runtime": "python", "mode": self.mode, "codingDefects": defects,
                "inboxSources": inbox_sources,
                "routerThinking": self.store.router_thinking_enabled() if self.mode == "live" else None,
                "worktreeAvailable": bool(self.workspace_tools and self.workspace_tools.worktree_enabled),
                "source": " · ".join({"coding": "CODING", "local": "localhost", "demo": "演示"}[s]
                                    for s in inbox_sources) or "未配置",
                "canCreateLocalTask": bool(self.local_projects),
                "localProjects": self.local_projects,
                "codingProject": self.coding_project,
                "sourceError": self.source_error, "lastScan": self.last_scan,
                "authentication": authentication,
                **worker_types,
                "trace": self.trace.health(),
                "workspaceExecution": "docker" if self.workspace_tools else "disabled", "tasks": tasks}

    def close(self) -> None:
        self._stop.set()
        self.scheduler.stop()
        self.service.verification.close()
        if self.source:
            self.source.close()
        if self._poller:
            self._poller.join()
        try:
            self.workers.close()
        finally:
            try:
                if self.workspace_executor:
                    self.workspace_executor.close()
            finally:
                try:
                    self.scheduler.close()
                finally:
                    try:
                        self.store.close()
                    finally:
                        self.trace.close()
