"""SA 本地仓库方案。客户端只提交选择，执行节点由 SA 从已登记的仓库解析。"""

import hashlib
import json
import re
import threading
import tomllib
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, NotRequired, TypedDict

import tomlkit

from ..db import verification_dao
from ..repositories.catalog import Repository, RepositoryCatalog
from . import mumu, resources, skill_files
from .protocol import (
    BUILDER_SKILL,
    KEY,
    ROLES,
    PlanStep,
    SkillDefinition,
    UnconfiguredStep,
    build_prompt,
    check,
    nonempty,
    plan,
    role_prompt,
    skills,
)

if TYPE_CHECKING:
    from ..tasks.workspace_tools import WorkspaceTools
    from ..tasks.workspaces import TaskWorkspaces


class _PlanEntry(TypedDict):
    name: str
    steps: list[str]
    enabled: NotRequired[bool]


class _PlanDocument(TypedDict):
    """磁盘上的方案定义，节点 ID 由 steps 的键提供。"""

    project: str | None
    repository: str
    default_plan: NotRequired[str]
    plans: dict[str, _PlanEntry]
    steps: dict[str, dict[str, str | bool]]


class _PlanFile(TypedDict):
    config: _PlanDocument
    revision: str
    toml: str


class _PlanOption(TypedDict):
    id: str
    name: str
    busyDevices: list[str]
    problem: str
    problemNode: str | None
    steps: list[str]
    vacSteps: list[int]
    sandboxSteps: list[int]


DEVICE_FIELDS = {"service", "device", "package", "scheme"}
RESOURCE_FIELDS = {"devices": "device", "services": "service", "environments": "environment", "skills": "skill"}


def selections(steps: list[PlanStep]) -> list[dict[str, str]]:
    """从每个仓库唯一的编码节点还原有序选择。

    Args:
        steps: 已保存的节点列表。

    Returns:
        按执行顺序排列的仓库方案，旧计划返回空列表。
    """
    return [
        {k: step[k] for k in ("repository_id", "plan_id", "supplement")}
        for step in steps
        if step.get("repository_id") and step["role"] == "coding_test"
    ]


def _expand(
    group: dict[str, str],
    document: _PlanDocument,
    repo: Repository,
    methods: dict[str, SkillDefinition],
    *,
    freeze: bool = False,
) -> list[PlanStep]:
    """按仓库校验一次节点协议，并把调度字段与角色的指令分开。

    Args:
        group: 本次仓库选择。
        document: 已解析的仓库方案文件。
        repo: 注册仓库。
        methods: 已安装的 Skill。
        freeze: 是否固定运行指令和工具。

    Returns:
        带仓库、方案和节点 ID 的有序节点。

    Raises:
        ValueError: 引用、角色或设备条件不满足要求。
    """
    key, note = group["plan_id"], group.get("supplement", "")
    check(isinstance(key, str) and key in document["plans"], "未找到所选方案")
    check(isinstance(note, str) and len(note) <= 12000, "补充说明过长或无效")
    entry = document["plans"][key]
    raw, bindings = [], []
    for node in entry["steps"]:
        check(isinstance(node, str) and node in document["steps"], f"未找到节点 {node}")
        fields = document["steps"][node].copy()
        role = fields.get("role")
        binding = {}
        if role in ("coding_test", "custom"):
            environment = fields.pop("environment", repo.environment)
            check(nonempty(environment), f"{node}.environment 无效")
            binding["environment"] = environment
        if role == "custom" and not DEVICE_FIELDS.intersection(fields):
            skill = fields.get("skill")
            if isinstance(skill, str) and methods.get(skill, {}).get("requires_device") and bindings:
                binding.update({k: bindings[-1][k] for k in DEVICE_FIELDS if k in bindings[-1]})
        if role == "real_test" or role == "custom" and DEVICE_FIELDS.intersection(fields):
            for field in sorted(DEVICE_FIELDS):
                check(nonempty(fields.get(field)), f"{node}.{field} 未配置")
                binding[field] = fields.pop(field)
        if note:
            check(isinstance(fields.get("prompt", ""), str), f"{node}.prompt 无效")
            fields["prompt"] = fields.get("prompt", "") + "\n本次补充说明\n" + note
        raw.append({**fields, "id": node})
        bindings.append(binding)
    result = plan(raw, methods, freeze=freeze, repository_draft=not freeze)
    if any(node.get("sandbox") for node in result):
        # 有后续设备验收时，编码回归可单独举证，不能据此计为设备覆盖。
        result[0]["independent_regression"] = True
        if freeze:
            result[0]["instructions"] = build_prompt(result[0], methods)
    for step, binding in zip(result, bindings, strict=True):
        if freeze and step["role"] == "custom":
            if step["tools"] and "device" not in binding:
                raise UnconfiguredStep(step, "需要设备，请放在设备节点之后或指定设备和 Metro")
            if not step["tools"] and "device" in binding:
                raise UnconfiguredStep(step, "未声明设备工具，请重新保存节点配置")
        step.update(binding)
        step.update(
            repository_id=repo.id,
            plan_id=key,
            plan_name=entry["name"],
            supplement=note,
            node_id=step["id"],
            id=f"{repo.id}:{step['id']}",
        )
    return result


def _decode(
    content: bytes,
    project: str | None,
    repo: Repository,
    methods: dict[str, SkillDefinition],
) -> _PlanDocument:
    """校验整个仓库文件，包括共享节点和默认引用。

    Args:
        content: TOML 文件内容。
        project: 所属项目。
        repo: 已注册的仓库。
        methods: 本地 Skill。

    Returns:
        经校验的方案配置。

    Raises:
        ValueError: 文件格式、方案或引用无效。
    """
    config = tomllib.loads(content.decode("utf-8-sig")) if content else {"project": project, "repository": repo.id}
    check(config.get("project") == project and config.get("repository") == repo.id, "方案与仓库登记不匹配")
    check(config.keys() <= {"project", "repository", "default_plan", "plans", "steps"}, "仓库方案包含未知字段")
    for table in ("plans", "steps"):
        rows = config.setdefault(table, {})
        check(
            isinstance(rows, dict) and all(KEY.fullmatch(k) and isinstance(v, dict) for k, v in rows.items()),
            f"{table} 需要有效的 ID 和配置表",
        )
    for node, fields in config["steps"].items():
        check(
            "id" not in fields
            and all(
                isinstance(v, (str, bool)) or (k == "device_actions" and isinstance(v, list)) for k, v in fields.items()
            ),
            f"{node} 字段无效",
        )
    for key, entry in config["plans"].items():
        check(
            entry.keys() <= {"steps", "name", "enabled"}
            and nonempty(entry.get("name"))
            and isinstance(entry.get("enabled", True), bool)
            and isinstance(entry.get("steps"), list),
            f"{key} 方案需要名称、有序节点和有效的启用状态",
        )
        _expand({"plan_id": key}, config, repo, methods)
    default = config.get("default_plan", "")
    check(
        isinstance(default, str)
        and (not default or default in config["plans"] and config["plans"][default].get("enabled", True)),
        "默认方案不存在或已停用",
    )
    return config


class RepositoryPlans:
    """只在已注册仓库和 SA 自己的方案目录中读写。"""

    def __init__(
        self,
        root: Path,
        workspaces: "TaskWorkspaces",
        workspace: "WorkspaceTools | None",
        busy_instances: Callable[[], set[tuple[str, int]]],
    ) -> None:
        """连接方案目录与执行端的设备状态。

        Args:
            root: 本机 Skill 根目录。
            workspaces: 仓库登记与任务存储。
            workspace: 当前工作区工具。
            busy_instances: 读取被验证执行器独占的模拟器实例。
        """
        self.root = root
        self.directory = root.parent / "verification-plans"
        self.workspaces = workspaces
        self.workspace = workspace
        self.busy_instances = busy_instances
        self.edit_lock = threading.Lock()

    def fingerprint(self, repo: str) -> str:
        """审批绑定整份本地仓库方案。任何变动都需要重新确认。"""
        import hashlib

        return hashlib.sha256(self._file(repo).read_bytes()).hexdigest()

    def _file(self, repo: str) -> Path:
        """目录和文件均不能通过链接改指向其他位置。

        Args:
            repo: 已登记的仓库 ID。

        Returns:
            该仓库在 SA 目录内的方案路径。

        Raises:
            ValueError: 路径指向其他位置或使用保留名。
        """
        path = self.directory / f"{repo}.toml"
        check(
            path.resolve() == path.absolute()
            and not re.fullmatch(r"(?i)(con|prn|aux|nul|com[1-9]|lpt[1-9])", repo.split(".")[0]),
            "仓库方案路径无效",
        )
        return path

    def _read(self, project: str | None, repo: Repository, methods: dict[str, SkillDefinition]) -> _PlanFile:
        """读取单个方案和编辑版本，防止覆盖另一窗口的修改。

        Args:
            project: 所属项目。
            repo: 已注册的仓库。
            methods: 本地 Skill。

        Returns:
            方案配置、原文与内容摘要。
        """
        path = self._file(repo.id)
        content = path.read_bytes() if path.exists() else b""
        config = _decode(content, project, repo, methods)
        return {"config": config, "revision": hashlib.sha256(content).hexdigest(), "toml": content.decode("utf-8-sig")}

    def save_form(self, request: dict[str, object]) -> _PlanFile:
        """从工作台表单生成方案文件，预览的 TOML 不作为保存输入。

        Args:
            request: 目标仓库、版本号、结构化配置及可选的同步节点 ID。

        Returns:
            保存后的方案和新版本号。
        """
        config = request.get("config")
        check("toml" not in request and isinstance(config, dict), "方案 TOML 只读，请通过表单修改")
        check(isinstance(config.get("plans"), dict) and isinstance(config.get("steps"), dict), "请提交完整的方案和节点")
        return self.save(
            request["project"],
            request["repository"],
            tomlkit.dumps(config),
            request["revision"],
            sync_step=request.get("syncStep"),
        )

    def save(
        self,
        project: str,
        repository: str,
        content: str,
        revision: str,
        *,
        sync_step: str | None = None,
    ) -> _PlanFile:
        """校验后在同一目录内原子替换当前仓库方案。

        Args:
            project: 所属项目。
            repository: 仓库 ID。
            content: 新版 TOML。
            revision: 编辑时读取的文件摘要。
            sync_step: 用户明确选择同步修改的共用节点 ID。

        Returns:
            保存后的方案和新版本号。

        Raises:
            ValueError: 仓库未登记、配置无效或已被其他窗口修改。
        """
        catalog = self.workspaces.catalog
        check(
            isinstance(project, str)
            and isinstance(repository, str)
            and catalog
            and repository in catalog.for_project(project),
            "未登记的仓库",
        )
        check(nonempty(content), "请输入仓库方案 TOML")
        repo = catalog.for_project(project)[repository]
        methods = skills(self.root)
        config = _decode(content.encode(), project, repo, methods)
        with self.edit_lock:
            path = self._file(repo.id)
            current = path.read_bytes() if path.exists() else b""
            check(revision == hashlib.sha256(current).hexdigest(), "方案已有更新，请刷新后重试")
            if current:
                existing = tomllib.loads(current.decode("utf-8-sig"))
                check(
                    existing.get("project") == project and existing.get("repository") == repository,
                    "同名仓库的方案归属不同，禁止覆盖",
                )
                uses = Counter(step for plan in existing.get("plans", {}).values() for step in plan["steps"])
                for step, count in uses.items():
                    if count > 1 and existing["steps"][step] != config["steps"].get(step):
                        check(step == sync_step, "修改共用节点前，请确认同步更新关联方案")
            self.directory.mkdir(exist_ok=True, parents=True)
            with TemporaryDirectory(dir=self.directory) as temp:
                staged = Path(temp) / path.name
                staged.write_bytes(content.encode())
                staged.replace(path)
        return self._read(project, repo, methods)

    def _locked_resources(self) -> dict[str, dict[str, list[str]]]:
        """从正在运行的方案快照读取被锁定的配置，与设备是否被独占无关。

        Returns:
            按资源类型和 ID 分组的任务 ID 列表。
        """
        locked = {kind: {} for kind in RESOURCE_FIELDS}
        with self.workspaces.store.transaction() as db:
            rows = verification_dao.list_running_plans(db)
        for task_id, snapshot in rows:
            for step in json.loads(snapshot):
                for kind, field in RESOURCE_FIELDS.items():
                    key = step.get(field)
                    if key:
                        locked[kind].setdefault(key, set()).add(task_id)
                if env := step.get("runtime", {}).get("environment"):
                    locked["environments"].setdefault(env, set()).add(task_id)
        return {kind: {key: sorted(ids) for key, ids in items.items()} for kind, items in locked.items()}

    def inventory(self) -> dict[str, object]:
        """提供可管理的仓库、方案及资源引用，不暴露远端地址和设备安装路径。

        Returns:
            仓库配置和允许在工作台查看的本地资源字段。
        """
        catalog = self.workspaces.catalog
        methods = skills(self.root)
        result = []
        for project in catalog.local_projects() if catalog else []:
            name = project["id"]
            for repo in catalog.for_project(name).values():
                item = {
                    "project": name,
                    "id": repo.id,
                    "name": repo.description,
                    "branch": repo.base_branch,
                    "environment": repo.environment,
                    "test_paths": repo.test_paths,
                }
                try:
                    item.update(self._read(name, repo, methods))
                except ValueError as exc:
                    item["error"] = str(exc)
                result.append(item)
        data = resources.inventory(self.root.parent / "environments.toml", busy=self.busy_instances())
        data["rolePrompts"] = {role: role_prompt(role) for role in ROLES if role != "human"}
        data["sandboxPrompts"] = {"tester": role_prompt("tester"), "reviewer": role_prompt("program_reviewer")}
        data["reviewPrompt"] = role_prompt("vac_reviewer")
        data["ontologyPrompts"] = {
            "builder": BUILDER_SKILL.read_text(encoding="utf8"),
            "tester": role_prompt("ontology_test"),
        }
        data["lockedResources"] = self._locked_resources()
        data["resources"]["skills"] = {k: {f: v[f] for f in skill_files.VISIBLE if f in v} for k, v in methods.items()}
        return {"repositories": result, **data}

    def preview_skill(self, request: dict[str, object]) -> dict[str, object]:
        """校验工作台表单并预览生效的设备授权。

        Args:
            request: 待保存的 Skill 资源。

        Returns:
            文件预览与角色、设备、控件和动作。
        """
        return skill_files.configure(self.root, request)

    def save_resource(self, request: dict[str, object]) -> dict[str, object]:
        """保存测试资源，保护开发仓库和正在运行的验证所使用的配置。

        Args:
            request: 工作台提交的资源表单及版本。

        Returns:
            更新后的资源和引用。

        Raises:
            ValueError: 资源被开发仓库引用、正在使用或配置无效。
        """
        kind, key = request.get("kind"), request.get("id")
        check(isinstance(kind, str) and kind in RESOURCE_FIELDS and isinstance(key, str), "资源类型或 ID 无效")
        with self.edit_lock:
            if kind == "environments":
                # 保护当前 Worker 以及本机刚登记、重启后才会生效的开发仓库。
                for catalog in (
                    self.workspaces.catalog,
                    RepositoryCatalog.load(self.root.parent / "repositories.toml"),
                ):
                    for project in catalog.local_projects() if catalog else []:
                        for repo in catalog.for_project(project["id"]).values():
                            check(repo.environment != key, f"{repo.id} 的开发环境只读，请复制为测试环境")
            check(key not in self._locked_resources()[kind], "验证正在使用该资源，请在本轮结束后编辑")
            if kind == "skills":
                skill_files.configure(self.root, request, save=True)
            else:
                resources.save(
                    self.root.parent / "environments.toml",
                    request,
                    catalog=self.workspace.executor.catalog if self.workspace and kind == "environments" else None,
                )
        return self.inventory()

    def preview_resources(self, steps: list[PlanStep]) -> list[str]:
        """只读检查节点资源，返回当前需排队的设备名，不启动 Docker 或模拟器。

        Args:
            steps: 已按启动规则解析的方案节点。

        Returns:
            方案引用且已被占用的设备 ID。
        """
        check(self.workspace is not None, "当前未配置测试执行环境")
        catalog = self.workspace.executor.catalog
        busy = self.busy_instances()
        waiting = set()
        for step in steps:
            try:
                if "environment" in step:
                    catalog.get(step["environment"])
                if step["role"] == "real_test" or step.get("tools"):
                    runtime = mumu.resolve_resources(self.root.parent, step)
                    catalog.get(runtime["environment"])
                    if (runtime["manager"].casefold(), runtime["index"]) in busy:
                        waiting.add(step["device"])
            except OSError as exc:
                raise UnconfiguredStep(step, "无法读取本机测试资源") from exc
            except ValueError as exc:
                raise UnconfiguredStep(step, str(exc)) from exc
        return sorted(waiting)

    def _choice(
        self,
        config: _PlanDocument,
        key: str,
        repo: Repository,
        methods: dict[str, SkillDefinition],
    ) -> _PlanOption:
        """构建单个方案选项，资源缺失时保留选择及出错节点供用户修正。

        Args:
            config: 该仓库的方案及节点定义。
            key: 要预览的方案编号。
            repo: 受测仓库配置。
            methods: 可用测试 Skill。

        Returns:
            方案摘要、设备占用情况和可定位的配置错误。
        """
        entry = config["plans"][key]
        nodes = [config["steps"][node] for node in entry["steps"]]
        option: _PlanOption = {
            "id": key,
            "name": entry["name"],
            "busyDevices": [],
            "problem": "",
            "problemNode": None,
            "steps": [s.get("name", ROLES[s["role"]]).strip() for s in nodes],
            "vacSteps": [i for i, s in enumerate(nodes) if s["role"] == "real_test" and not s.get("sandbox")],
            "sandboxSteps": [i for i, s in enumerate(nodes) if s.get("sandbox")],
        }
        try:
            steps = _expand({"plan_id": key}, config, repo, methods, freeze=True)
            option["busyDevices"] = self.preview_resources(steps)
        except ValueError as exc:
            option["problem"] = str(exc)
            if isinstance(exc, UnconfiguredStep):
                option["problemNode"] = exc.node_id
        return option

    def choices(self, project: str | None, repositories: dict[str, Repository]) -> list[dict[str, object]]:
        """只列任务涉及的仓库，单个文件错误不影响其他仓库。

        Args:
            project: 任务所属项目。
            repositories: 本次已授权的仓库。

        Returns:
            每个仓库的可选方案、默认方案和读取错误。
        """
        result = []
        methods = None
        for key, repo in repositories.items():
            item = {"id": key, "plans": [], "default_plan": ""}
            try:
                if self._file(key).exists():
                    if methods is None:
                        methods = skills(self.root)
                    config = self._read(project, repo, methods)["config"]
                    item["default_plan"] = config.get("default_plan", "")
                    item["plans"] = [
                        self._choice(config, name, repo, methods)
                        for name, entry in config["plans"].items()
                        if entry.get("enabled", True)
                    ]
            except ValueError as exc:
                item["error"] = str(exc)
            result.append(item)
        return result

    def confirmed_steps(
        self,
        project: str | None,
        repositories: dict[str, Repository],
        steps: list[PlanStep],
    ) -> list[PlanStep]:
        """按当前仓库配置重新解析选择，确认范围和启动时都需检查。

        Args:
            project: 项目标识，没有关联项目时为空。
            repositories: 当前受测范围内的仓库。
            steps: 用户看到并确认的节点预览。

        Returns:
            附带执行指令、工具和 VaC 约束的冻结节点。

        Raises:
            ValueError: 配置无法解析或预览与已选节点不再一致。
        """
        frozen = self.resolve(project, repositories, selections(steps), freeze=True)
        preview = [
            {k: v for k, v in step.items() if k not in ("instructions", "review_instructions", "tools", "vac")}
            for step in frozen
        ]
        check(preview == steps, "所选仓库方案已变化，请重新选择并确认")
        return frozen

    def resolve(
        self,
        project: str | None,
        repositories: dict[str, Repository],
        groups: list[dict[str, str]],
        *,
        freeze: bool = False,
    ) -> list[PlanStep]:
        """按确认顺序解析，每个仓库独立调用角色协议。

        Args:
            project: Task 所属项目。
            repositories: 任务已获准使用的仓库。
            groups: 有序的仓库、方案与本次说明。
            freeze: 启动时冻结指令与工具。

        Returns:
            带仓库和方案标识的节点列表。
        """
        check(isinstance(groups, list), "请选择仓库测试方案")
        methods = skills(self.root)
        selected, steps = set(), []
        for group in groups:
            check(
                isinstance(group, dict) and group.keys() <= {"repository_id", "plan_id", "supplement"},
                "选择只接受仓库、方案和补充说明",
            )
            key, name = group.get("repository_id"), group.get("plan_id")
            check(isinstance(key, str) and key in repositories and key not in selected, "仓库未授权或重复选择")
            selected.add(key)
            repo = repositories[key]
            try:
                doc = self._read(project, repo, methods)["config"]
                check(
                    isinstance(name, str) and name in doc["plans"] and doc["plans"][name].get("enabled", True),
                    "方案不存在或已停用",
                )
                steps.extend(_expand(group, doc, repo, methods, freeze=freeze))
            except ValueError as exc:
                raise ValueError(f"{key} / {name} · {exc}") from exc
        return steps
