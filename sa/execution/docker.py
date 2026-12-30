"""SA 按任务管理 Linux 容器，容器生命周期与 Worker 的运行时相互独立。"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import threading
import time
import uuid
from dataclasses import asdict, dataclass
from itertools import product
from pathlib import Path, PurePosixPath
from typing import IO, Literal, NotRequired, TypedDict

from ..errors import BackendError
from .container_files import FILE_PROGRAM
from .environments import Environment, EnvironmentCatalog
from .source_search import validate_query


def _git_names() -> list[str]:
    return ["." + "".join(chars) for chars in product("gG", "iI", "tT")] if os.name == "nt" else [".git"]


@dataclass(frozen=True)
class WorkspaceMount:
    repository_id: str
    path: Path
    access: str
    hide_git: bool = False


class _BindMount(TypedDict):
    """写入容器配置指纹并与 Docker 实际挂载逐项核对的绑定。"""

    repositoryId: str
    source: str
    target: str
    access: str


class _ResourceProfile(TypedDict):
    """环境配置中需要与实际容器核对的字段。"""

    user: str
    cpus: float
    memory_mb: int
    pids_limit: int
    tmpfs_mb: int


class _ContainerSpec(TypedDict):
    """容器创建时的期望配置，指纹不包含运行后才有的容器 ID。"""

    taskId: str
    environmentId: str
    imageId: str
    profile: _ResourceProfile
    mounts: list[_BindMount]
    fingerprint: str
    containerId: NotRequired[str]
    name: NotRequired[str]


class _HostConfig(TypedDict, total=False):
    """Docker inspect 中影响隔离和资源限制的宿主设置。"""

    ReadonlyRootfs: bool
    Privileged: bool
    NetworkMode: str
    PidMode: str
    IpcMode: str
    NanoCpus: int
    Memory: int
    MemorySwap: int
    PidsLimit: int
    Init: bool
    CapAdd: list[str] | None
    CapDrop: list[str] | None
    SecurityOpt: list[str] | None
    Devices: list[object] | None
    DeviceRequests: list[object] | None
    PortBindings: dict[str, object] | None
    Tmpfs: dict[str, str] | None


class _ContainerConfig(TypedDict, total=False):
    Labels: dict[str, str] | None
    User: str
    WorkingDir: str


class _ReportedMount(TypedDict, total=False):
    Type: str
    Destination: str
    Source: str
    RW: bool


class _ContainerInfo(TypedDict, total=False):
    """从 Docker inspect 读取的实际配置，只声明核验使用的字段。"""

    Id: str
    State: dict[str, bool]
    Image: str
    Config: _ContainerConfig
    HostConfig: _HostConfig
    Mounts: list[_ReportedMount]


def _paths_overlap(first: Path, second: Path) -> bool:
    """判断已解析的路径是否相同或相互包含。

    Args:
        first: 待挂载的目录。
        second: 管理目录或已登记的仓库目录。

    Returns:
        两条路径是否存在重叠。
    """
    return first == second or first in second.parents or second in first.parents


@dataclass(frozen=True)
class CommandResult:
    code: int
    stdout: str
    stderr: str
    timed_out: bool = False
    truncated: bool = False


class ReadyEnvironment(TypedDict):
    status: Literal["ready"]
    containerId: str
    environmentId: str
    paths: dict[str, str]


class ExecutionResult(TypedDict):
    """命令执行回执。超时后容器已移除，没有可用的退出码。"""

    status: Literal["completed", "failed", "cancelled", "timed_out"]
    exitCode: int | None
    stdout: str
    stderr: str
    truncated: bool
    durationSeconds: float
    containerId: str


class StopResult(TypedDict):
    status: Literal["stopped"]
    containersStopped: int
    changesPreserved: bool


class DockerExecutor:
    def __init__(self, state_dir: Path, catalog: EnvironmentCatalog, docker_bin: str = "docker") -> None:
        """创建或复用本地归属标识，重启后据此核对任务容器。

        Args:
            state_dir: 仅供执行器保存归属和容器记录的目录。
            catalog: 允许启动的环境配置。
            docker_bin: 本机 Docker 客户端程序。

        Raises:
            ValueError: 既有归属文件损坏。
        """
        self.state_dir = Path(state_dir).resolve()
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.catalog, self.docker_bin = catalog, str(docker_bin)
        owner_file = self.state_dir / "owner"
        try:
            with owner_file.open("x", encoding="ascii") as handle:
                handle.write(uuid.uuid4().hex)
        except FileExistsError:
            pass
        self._owner = owner_file.read_text(encoding="ascii").strip()
        if not re.fullmatch(r"[a-f0-9]{32}", self._owner):
            raise ValueError("Docker 执行器归属记录无效")
        self._guard = threading.RLock()
        self._locks: dict[str, threading.RLock] = {}
        self._epochs: dict[str, int] = {}
        self._closed = False

    @staticmethod
    def _drain(stream: IO[bytes], target: bytearray, limit: int, truncated: threading.Event) -> None:
        """持续读取管道到结束，达到保留上限后仍要排空，防止子进程阻塞。

        Args:
            stream: 子进程的标准输出或错误流。
            target: 当前流独占的缓冲区。
            limit: 每条流允许保留的最大字节数。
            truncated: 任一输出超限时设置的共享标记。
        """
        try:
            while block := stream.read(8192):
                remaining = max(0, limit - len(target))
                target.extend(block[:remaining])
                if len(block) > remaining:
                    truncated.set()
        finally:
            stream.close()

    @staticmethod
    def _write_input(stream: IO[bytes], text: str) -> None:
        """写入标准输入并关闭管道，子进程提前退出时由执行结果报告失败。

        Args:
            stream: 子进程输入流。
            text: 文件程序请求正文。
        """
        try:
            stream.write(text.encode("utf-8"))
            stream.flush()
        except (BrokenPipeError, OSError):
            pass
        finally:
            stream.close()

    def _run(
        self, args: list[str], *, input_text: str | None = None, timeout: int = 30, output_limit: int = 131072
    ) -> CommandResult:
        """运行 Docker CLI，独立读写管道以限制输出并处理超时。

        Args:
            args: 传给 Docker CLI 的参数。
            input_text: 可选标准输入。
            timeout: 等待子进程的秒数。
            output_limit: 每条输出流保留的字节上限。

        Returns:
            命令退出码、双路输出以及超时和截断标记。

        Raises:
            BackendError: 无法启动 Docker CLI。
        """
        keys = (
            "PATH",
            "SystemRoot",
            "WINDIR",
            "TEMP",
            "TMP",
            "HOME",
            "USERPROFILE",
            "APPDATA",
            "LOCALAPPDATA",
            "DOCKER_HOST",
            "DOCKER_CONTEXT",
            "DOCKER_CONFIG",
            "LANG",
        )
        env = {key: os.environ[key] for key in keys if key in os.environ}
        try:
            proc = subprocess.Popen(
                [self.docker_bin, *args],
                stdin=subprocess.PIPE if input_text is not None else subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                shell=False,
                env=env,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
        except OSError as error:
            raise BackendError("无法启动 Docker CLI，请检查 Docker Desktop 和执行文件配置") from error
        buffers = [bytearray(), bytearray()]
        truncated = threading.Event()

        readers = [
            threading.Thread(target=self._drain, args=(stream, target, output_limit, truncated), daemon=True)
            for stream, target in zip((proc.stdout, proc.stderr), buffers, strict=True)
        ]
        for reader in readers:
            reader.start()

        writer = None
        if input_text is not None:
            writer = threading.Thread(target=self._write_input, args=(proc.stdin, input_text), daemon=True)
            writer.start()
        timed_out = False
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            proc.kill()
            proc.wait(timeout=10)
        for reader in readers:
            reader.join(timeout=5)
        if writer:
            writer.join(timeout=2)
        return CommandResult(
            proc.returncode,
            buffers[0].decode("utf-8", "replace"),
            buffers[1].decode("utf-8", "replace"),
            timed_out,
            truncated.is_set(),
        )

    @staticmethod
    def _check(result: CommandResult, operation: str) -> str:
        if result.timed_out:
            raise BackendError(f"Docker {operation} 超时，请核对引擎状态")
        if result.code != 0:
            detail = (result.stderr or result.stdout).strip()[:800]
            raise BackendError(f"Docker {operation} 失败：{detail or '没有返回错误详情'}")
        if result.truncated:
            raise BackendError(f"Docker {operation} 返回过长，无法可靠核对")
        return result.stdout.strip()

    def _lock(self, task_id: str) -> threading.RLock:
        if not isinstance(task_id, str) or not task_id or len(task_id) > 128:
            raise ValueError("无效 Task ID")
        with self._guard:
            if self._closed:
                raise BackendError("Docker 执行器已停止")
            return self._locks.setdefault(task_id, threading.RLock())

    def _manifest_path(self, task_id: str, environment_id: str) -> Path:
        key = hashlib.sha256(json.dumps([task_id, environment_id]).encode()).hexdigest()[:32]
        return self.state_dir / (key + ".json")

    def _mounts(self, mounts: list[WorkspaceMount]) -> list[_BindMount]:
        """校验授权目录并按仓库 ID 排序，保证容器指纹与输入顺序无关。

        Args:
            mounts: 本次执行允许访问的工作区。

        Returns:
            仓库挂载和用于隐藏 worktree 元数据的只读挂载。

        Raises:
            ValueError: 权限、路径、目录隔离或 Git 隔离文件不符合要求。
        """
        if not mounts:
            raise ValueError("执行前至少需要一个已授权工作区")
        checked: list[_BindMount] = []
        ids: set[str] = set()
        for mount in mounts:
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", mount.repository_id) or mount.repository_id in ids:
                raise ValueError("仓库 ID 无效或重复")
            ids.add(mount.repository_id)
            if mount.access not in ("read", "write"):
                raise ValueError("挂载权限必须为 read 或 write")
            source = Path(mount.path)
            if not source.is_absolute() or not source.is_dir() or source.is_symlink():
                raise ValueError("工作区需要已存在的绝对目录，不能是符号链接")
            source = source.resolve()
            if _paths_overlap(source, self.state_dir):
                raise ValueError("不能把 Docker 管理记录挂进任务容器")
            if any(c in str(source) for c in (",", "\n", "\r", "\x00")):
                raise ValueError("Docker 工作区路径包含不支持的字符")
            if any(_paths_overlap(source, Path(entry["source"])) for entry in checked):
                raise ValueError("仓库挂载路径不能相同或嵌套")
            checked.append(
                {
                    "repositoryId": mount.repository_id,
                    "source": str(source),
                    "target": "/workspace/" + mount.repository_id,
                    "access": mount.access,
                }
            )
        checked.sort(key=lambda m: m["repositoryId"])
        masked = {mount.repository_id for mount in mounts if mount.hide_git}
        if not masked:
            return checked
        return self._add_git_masks(checked, masked)

    def _add_git_masks(self, checked: list[_BindMount], masked: set[str]) -> list[_BindMount]:
        """为需要隔离 Git 元数据的工作树补充只读覆盖挂载。

        Args:
            checked: 已校验并排序的仓库挂载。
            masked: 需要隐藏 Git 元数据的仓库 ID 集合。

        Returns:
            原挂载及其附加覆盖，不修改传入列表。

        Raises:
            ValueError: 隔离文件不是预期路径上的空文件。
        """
        mask = self.state_dir / "empty-git"
        try:
            mask.touch(exist_ok=False)
        except FileExistsError:
            pass
        if mask.resolve() != mask or not mask.is_file() or mask.stat().st_size:
            raise ValueError("worktree 的 Git 隔离文件无效")
        # Windows 上不同大小写可能访问同一份 Git 元数据，每种拼写都要覆盖。
        bindings = checked.copy()
        for entry in checked:
            if entry["repositoryId"] not in masked:
                continue
            for alias in _git_names():
                bindings.append(
                    {
                        "repositoryId": entry["repositoryId"],
                        "source": str(mask),
                        "target": f"{entry['target']}/{alias}",
                        "access": "read",
                    }
                )
        return bindings

    def _inspect(self, reference: str) -> _ContainerInfo | None:
        """按引用读取单个容器的运行状态和配置。

        Args:
            reference: 待核对的容器名称或标识。

        Returns:
            Docker 返回的容器信息，明确不存在时返回 None。

        Raises:
            BackendError: 引用无效、查询失败或返回值不能唯一确定容器。
        """
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,150}", reference):
            raise BackendError("容器引用无效")
        result = self._run(["container", "inspect", reference])
        if result.code and ("No such container" in result.stderr or "No such object" in result.stderr):
            return None
        try:
            data = json.loads(self._check(result, "查询容器"))
            if not isinstance(data, list) or len(data) != 1 or not isinstance(data[0], dict):
                raise ValueError()
            return data[0]
        except (ValueError, TypeError):
            raise BackendError("Docker 返回的容器信息无法核对") from None

    def _owned(self, data: _ContainerInfo, task_id: str, environment_id: str) -> bool:
        labels = data.get("Config", {}).get("Labels") or {}
        return all(
            labels.get(key) == value
            for key, value in {
                "io.lazyhz.sa.owner": self._owner,
                "io.lazyhz.sa.task": task_id,
                "io.lazyhz.sa.environment": environment_id,
            }.items()
        )

    @staticmethod
    def _source_equal(actual: str, expected: str) -> bool:
        # Docker Desktop may report native Windows paths or its shared VM paths.
        actual = actual.replace("\\", "/").rstrip("/")
        expected = expected.replace("\\", "/").rstrip("/")
        if re.match(r"^[A-Za-z]:/", expected):
            drive, tail = expected[0].lower(), expected[2:]
            options = [
                expected.lower(),
                f"/run/desktop/mnt/host/{drive}{tail}".lower(),
                f"/host_mnt/{drive}{tail}".lower(),
            ]
            return actual.lower() in options
        return actual == expected

    def _matches(self, info: _ContainerInfo, spec: _ContainerSpec) -> bool:
        """先核对容器归属与指纹，再检查实际隔离、资源限制和挂载权限。

        Args:
            info: Docker 报告的当前容器信息。
            spec: 本次任务根据授权和环境生成的配置。

        Returns:
            所有核验均通过时才允许使用该容器。
        """
        profile = spec["profile"]
        config = info.get("Config", {})
        labels = config.get("Labels") or {}
        if not self._owned(info, spec["taskId"], spec["environmentId"]):
            return False
        if labels.get("io.lazyhz.sa.spec") != spec["fingerprint"] or info.get("Image") != spec["imageId"]:
            return False
        if config.get("User") != profile["user"] or config.get("WorkingDir") != "/tmp":
            return False

        host = info.get("HostConfig", {})
        if not self._has_expected_isolation(host):
            return False
        memory_bytes = profile["memory_mb"] * 1024 * 1024
        if (
            host.get("NanoCpus") != int(profile["cpus"] * 1_000_000_000)
            or host.get("Memory") != memory_bytes
            or host.get("MemorySwap") != memory_bytes
            or host.get("PidsLimit") != profile["pids_limit"]
        ):
            return False

        tmpfs = host.get("Tmpfs") or {}
        if set(tmpfs) != {"/tmp"} or tmpfs["/tmp"] != self._tmpfs(profile):
            return False
        return self._matches_mounts(info.get("Mounts", []), spec["mounts"])

    @staticmethod
    def _has_expected_isolation(host: _HostConfig) -> bool:
        """核对容器的文件系统、网络、进程、设备和权限边界。

        Args:
            host: Docker 返回的宿主设置。

        Returns:
            隔离设置符合创建要求时返回 True。
        """
        if (
            host.get("ReadonlyRootfs") is not True
            or host.get("Privileged") is True
            or host.get("NetworkMode") != "none"
            or host.get("PidMode", "")
            or host.get("IpcMode") not in ("private", "")
        ):
            return False
        if (
            host.get("Init") is not True
            or host.get("CapAdd")
            or {str(cap).upper() for cap in host.get("CapDrop") or []} != {"ALL"}
        ):
            return False
        options = host.get("SecurityOpt") or []
        allowed = ("no-new-privileges", "no-new-privileges:true")
        if not options or any(option not in allowed for option in options):
            return False
        return not (host.get("Devices") or host.get("DeviceRequests") or host.get("PortBindings"))

    def _matches_mounts(self, mounts: list[_ReportedMount], bindings: list[_BindMount]) -> bool:
        """逐项核对仓库和 Git 隔离文件的绑定，拒绝额外挂载或重复目标。

        Args:
            mounts: Docker 报告的挂载。
            bindings: 当前授权产生的目标、来源和读写权限。

        Returns:
            除指定的 /tmp 外所有挂载都与预期一一对应时返回 True。
        """
        if any(mount.get("Type") == "tmpfs" and mount.get("Destination") != "/tmp" for mount in mounts):
            return False
        actual = [mount for mount in mounts if mount.get("Type") != "tmpfs"]
        if len(actual) != len(bindings):
            return False
        for expected in bindings:
            choices = [m for m in actual if m.get("Destination") == expected["target"]]
            if len(choices) != 1:
                return False
            mount = choices[0]
            if (
                mount.get("Type") != "bind"
                or not self._source_equal(mount.get("Source", ""), expected["source"])
                or mount.get("RW") != (expected["access"] == "write")
            ):
                return False
        return True

    @staticmethod
    def _tmpfs(profile: _ResourceProfile) -> str:
        """生成创建和复核容器共用的临时目录选项。

        Args:
            profile: 包含临时存储上限的环境配置。

        Returns:
            带容量和执行限制的 Docker tmpfs 选项。
        """
        return f"rw,nosuid,nodev,noexec,size={profile['tmpfs_mb']}m,mode=1777"

    def _remove(self, reference: str, task_id: str, environment_id: str) -> bool:
        info = self._inspect(reference)
        if info is None:
            return False
        if not self._owned(info, task_id, environment_id):
            raise BackendError("拒绝停止或移除归属不匹配的 Docker 容器")
        self._check(self._run(["container", "rm", "--force", info["Id"]]), "回收任务容器")
        return True

    def image_id(self, image: str) -> str:
        """解析本地镜像，不自动拉取。

        Args:
            image: 环境登记的镜像名。

        Returns:
            不可变的镜像 ID。

        Raises:
            BackendError: 本地镜像不可用。
        """
        image_result = self._run(["image", "inspect", "--format", "{{.Id}}", image])
        if image_result.code:
            raise BackendError(f"本机缺少或无法读取镜像 {image}；请先准备镜像并确认 Docker 正常，SA 不会自动拉取")
        image_id = self._check(image_result, "核对镜像")
        if not re.fullmatch(r"sha256:[a-f0-9]{64}", image_id):
            raise BackendError("无法取得固定的 Docker image ID")
        return image_id

    def _create_args(self, name: str, environment: Environment, spec: _ContainerSpec) -> list[str]:
        """将已核对的资源上限、隔离选项和挂载转换成容器创建参数。

        Args:
            name: 按任务和环境生成的容器名。
            environment: 本次使用的执行环境。
            spec: 用于核对实际容器的同一份配置快照。

        Returns:
            不含 Docker 可执行文件的参数列表。
        """
        profile = spec["profile"]
        args = [
            "container",
            "create",
            "--name",
            name,
            "--pull",
            "never",
            "--read-only",
            "--init",
            "--network",
            "none",
            "--ipc",
            "private",
            "--user",
            environment.user,
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--cpus",
            str(environment.cpus),
            "--memory",
            str(environment.memory_mb * 1024 * 1024),
            "--memory-swap",
            str(environment.memory_mb * 1024 * 1024),
            "--pids-limit",
            str(environment.pids_limit),
            "--tmpfs",
            "/tmp:" + self._tmpfs(profile),
            "--workdir",
            "/tmp",
            "--env",
            "HOME=/tmp",
            "--env",
            "TMPDIR=/tmp",
            "--env",
            "PYTHONDONTWRITEBYTECODE=1",
            "--label",
            "io.lazyhz.sa.owner=" + self._owner,
            "--label",
            "io.lazyhz.sa.task=" + spec["taskId"],
            "--label",
            "io.lazyhz.sa.environment=" + spec["environmentId"],
            "--label",
            "io.lazyhz.sa.spec=" + spec["fingerprint"],
        ]
        for mount in spec["mounts"]:
            value = f"type=bind,source={mount['source']},target={mount['target']}"
            if mount["access"] == "read":
                value += ",readonly"
            args.extend(("--mount", value))
        args += ["--entrypoint", environment.python, spec["imageId"], "-I", "-c", "import time; time.sleep(31536000)"]
        return args

    def _ensure(self, task_id: str, environment_id: str, mounts: list[WorkspaceMount]) -> tuple[str, Environment]:
        """复用匹配的任务容器，必要时重建并在启动核验后原子保存清单。

        Args:
            task_id: 容器所属任务。
            environment_id: 已登记的环境。
            mounts: 本次已获授权的挂载。

        Returns:
            确认运行中的容器 ID 和环境配置。

        Raises:
            BackendError: 名称冲突、创建失败或容器权限与请求不符。
        """
        environment = self.catalog.get(environment_id)
        checked = self._mounts(mounts)
        image_id = self.image_id(environment.image)
        settings = {
            "taskId": task_id,
            "environmentId": environment_id,
            "imageId": image_id,
            "profile": asdict(environment),
            "mounts": checked,
        }
        fingerprint = hashlib.sha256(json.dumps(settings, sort_keys=True).encode()).hexdigest()
        spec = _ContainerSpec(**settings, fingerprint=fingerprint)
        manifest_path = self._manifest_path(task_id, environment_id)
        name = "sa-" + self._owner[:10] + "-" + manifest_path.stem[:20]
        # The deterministic, owner-labelled name recovers a create/manifest crash.
        info = self._inspect(name)
        if info and not self._owned(info, task_id, environment_id):
            raise BackendError("任务容器名称被其他容器占用；未停止或删除该容器")
        if info and not self._matches(info, spec):
            self._remove(info["Id"], task_id, environment_id)
            info = None
        if info is None:
            args = self._create_args(name, environment, spec)
            self._check(self._run(args, timeout=60), "创建任务容器")
            info = self._inspect(name)
            if info is None or not self._matches(info, spec):
                if info and self._owned(info, task_id, environment_id):
                    self._remove(info["Id"], task_id, environment_id)
                raise BackendError("新容器的实际权限与请求不一致，已停止执行")
        if not info.get("State", {}).get("Running"):
            self._check(self._run(["container", "start", info["Id"]]), "启动任务容器")
            info = self._inspect(info["Id"])
            if not info or not self._matches(info, spec) or not info.get("State", {}).get("Running"):
                raise BackendError("无法确认任务容器已按要求运行")
            self._verify_git_masks(info["Id"], environment, task_id, mounts)
        spec.update(containerId=info["Id"], name=name)
        temporary = manifest_path.with_suffix(".tmp")
        temporary.write_text(json.dumps(spec, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(manifest_path)
        return info["Id"], environment

    def _verify_git_masks(
        self, container: str, environment: Environment, task_id: str, mounts: list[WorkspaceMount]
    ) -> None:
        """从容器内检查工作树管理入口是否已被遮蔽，无法确认时移除容器。

        Args:
            container: 已按归属校验的任务容器。
            environment: 容器当前使用的执行环境。
            task_id: 容器所属任务。
            mounts: 含有 Git 隔离要求的工作区挂载。

        Raises:
            BackendError: 隔离校验未通过或超时。
        """
        roots = ["/workspace/" + mount.repository_id for mount in mounts if mount.hide_git]
        if not roots:
            return
        names = _git_names()
        if os.name == "nt":
            names += [name + suffix for name in _git_names() for suffix in (".", " ", "::$DATA")]
        check = """import json, pathlib, sys
roots, names = json.loads(sys.argv[1])
for root in roots:
    for name in names:
        path = pathlib.Path(root) / name
        try:
            with path.open('rb') as stream:
                if stream.read(1):
                    raise SystemExit(1)
        except FileNotFoundError:
            if name == '.git':
                raise SystemExit(1)
"""
        result = self._run(
            ["container", "exec", container, environment.python, "-I", "-c", check, json.dumps([roots, names])],
            timeout=15,
        )
        if result.code or result.timed_out:
            self._remove(container, task_id, environment.id)
            raise BackendError("Docker 未能隔离 worktree 的 Git 管理入口，任务容器已停止")

    def ready(self, task_id: str, environment_id: str, mounts: list[WorkspaceMount]) -> ReadyEnvironment:
        """准备任务环境并复核取消版本，避免返回已停止的容器。

        Args:
            task_id: 容器所属任务或尝试。
            environment_id: 目标执行环境。
            mounts: 已获授权的工作区。

        Returns:
            容器编号、环境编号和仓库到容器内路径的映射。

        Raises:
            BackendError: 无法创建、核验或继续使用容器。
        """
        with self._lock(task_id):
            epoch = self._epochs.get(task_id, 0)
            container, environment = self._ensure(task_id, environment_id, mounts)
            if self._closed or self._epochs.get(task_id, 0) != epoch:
                self._remove(container, task_id, environment_id)
                raise BackendError("Task 环境已停止")
            return {
                "status": "ready",
                "containerId": container,
                "environmentId": environment.id,
                "paths": {m.repository_id: "/workspace/" + m.repository_id for m in mounts},
            }

    @staticmethod
    def _cwd(value: str, mounts: list[WorkspaceMount]) -> str:
        if not isinstance(value, str) or "\\" in value or "\x00" in value:
            raise ValueError("执行目录必须是容器内工作区路径")
        path = PurePosixPath(value)
        if not path.is_absolute() or ".." in path.parts:
            raise ValueError("执行目录不能越出工作区")
        if value != "/tmp" and not any(
            path == PurePosixPath("/workspace", m.repository_id)
            or PurePosixPath("/workspace", m.repository_id) in path.parents
            for m in mounts
        ):
            raise ValueError("执行目录不属于获准仓库")
        return str(path)

    def execute(
        self,
        task_id: str,
        environment_id: str,
        mounts: list[WorkspaceMount],
        argv: list[str],
        *,
        cwd: str,
        timeout: int = 60,
        _input: str | None = None,
        report: bool = False,
    ) -> ExecutionResult:
        """在任务锁内核对容器与挂载后执行命令，区分超时、取消和进程失败。

        Args:
            task_id: 所属任务或节点尝试。
            environment_id: 已配置的执行环境。
            mounts: 本次允许访问的工作区。
            argv: 直接传给容器的参数列表。
            cwd: 授权挂载内的工作目录。
            timeout: 调用方允许等待的秒数，仍受环境上限约束。
            _input: 仅供受信任的文件程序读取的标准输入。
            report: 是否允许较大的报告输出。

        Returns:
            包含执行状态、输出、截断标记和耗时的回执。

        Raises:
            ValueError: 参数、路径、超时或挂载无效。
            BackendError: 环境已停止或容器无法使用。
        """
        if (
            not isinstance(argv, list)
            or not argv
            or len(argv) > 128
            or any(not isinstance(a, str) or "\x00" in a or len(a) > 100000 for a in argv)
            or not argv[0]
            or sum(len(a) for a in argv) > 150000
        ):
            raise ValueError("命令需要有效参数数组")
        if isinstance(timeout, bool) or not isinstance(timeout, int) or timeout < 1:
            raise ValueError("超时需要正整数秒")
        cwd = self._cwd(cwd, mounts)
        with self._lock(task_id):
            epoch = self._epochs.get(task_id, 0)
            container, environment = self._ensure(task_id, environment_id, mounts)
            if self._closed or self._epochs.get(task_id, 0) != epoch:
                self._remove(container, task_id, environment_id)
                raise BackendError("Task 环境已停止")
            args = ["container", "exec"]
            if _input is not None:
                args.append("--interactive")
            args.extend(("--workdir", cwd, container, *argv))
            start = time.monotonic()
            result = self._run(
                args,
                input_text=_input,
                timeout=min(timeout, environment.timeout_seconds),
                **({"output_limit": 16 * 1024 * 1024} if report else {}),
            )
            if result.timed_out:
                self._remove(container, task_id, environment_id)
                status = "timed_out"
            elif self._epochs.get(task_id, 0) != epoch or self._closed:
                status = "cancelled"
            else:
                status = "completed" if result.code == 0 else "failed"
            return {
                "status": status,
                "exitCode": None if result.timed_out else result.code,
                "stdout": result.stdout,
                "stderr": result.stderr,
                "truncated": result.truncated,
                "durationSeconds": round(time.monotonic() - start, 3),
                "containerId": container,
            }

    def _file(
        self,
        task_id: str,
        environment_id: str,
        mounts: list[WorkspaceMount],
        repository_id: str,
        path: str,
        operation: dict[str, str | int],
    ) -> dict[str, object]:
        """在指定挂载内执行固定的文件程序，调用参数通过标准输入传入。

        Args:
            task_id: 归属任务或节点尝试。
            environment_id: 用于运行隔离解释器的环境。
            mounts: 已授权的工作区。
            repository_id: 目标仓库。
            path: 仓库相对路径，仓库范围的检索使用根目录。
            operation: 主机选定的读取、修改或建模操作及参数。

        Returns:
            文件程序的回执和容器 ID。

        Raises:
            ValueError: 挂载或路径不符合授权，或文件程序拒绝请求。
            BackendError: 容器操作失败或回执不完整。
        """
        selected = [m for m in mounts if m.repository_id == repository_id]
        if len(selected) != 1:
            raise ValueError("仓库不属于当前授权工作区")
        if operation["op"] == "patch" and selected[0].access != "write":
            raise ValueError("该仓库只有读取权限")
        if not isinstance(path, str) or not path or len(path) > 1024:
            raise ValueError("需要有效的仓库相对路径")
        data = dict(operation, root="/workspace/" + repository_id, path=path)
        environment = self.catalog.get(environment_id)
        # 隔离解释器不能加载仓库里的同名模块或 PYTHONPATH 指向的项目代码。
        program = FILE_PROGRAM
        if operation["op"] in {"search", "context", "digests", "explore"}:
            if selected[0].access != "read":
                raise ValueError("源码检索仅使用受测提交的只读导出")
            program = Path(__file__).with_name("source_search.py").read_text(encoding="utf-8")
        response = self.execute(
            task_id,
            environment_id,
            mounts,
            [environment.python, "-I", "-c", program],
            cwd="/workspace/" + repository_id,
            timeout=90 if operation["op"] == "search" or operation.get("snapshot") else 30,
            _input=json.dumps(data, ensure_ascii=False),
        )
        if operation.get("snapshot") and response["status"] == "timed_out":
            raise ValueError("只读搜索超时，请使用 path_filter 缩小文件范围")
        if response["status"] in ("timed_out", "cancelled") or response["truncated"]:
            raise BackendError("容器文件操作未正常结束，请核对现有文件后再继续")
        try:
            result = json.loads(response["stdout"])
        except ValueError:
            raise BackendError("容器没有返回可核对的文件操作结果") from None
        if not result.get("ok"):
            raise ValueError(result.get("error", "容器文件操作失败"))
        if response["exitCode"] != 0:
            raise BackendError("容器文件操作返回码异常")
        return dict(result["result"], containerId=response["containerId"])

    def read_file(
        self,
        task_id: str,
        environment_id: str,
        mounts: list[WorkspaceMount],
        repository_id: str,
        path: str,
        offset: int = 0,
        limit: int = 12000,
    ) -> dict[str, object]:
        """在授权仓库内按字符分页读取 UTF-8 文本。

        Args:
            task_id: 所属任务或节点尝试。
            environment_id: 已配置的执行环境。
            mounts: 本次允许访问的工作区。
            repository_id: 要读取的挂载仓库。
            path: 仓库相对路径。
            offset: 起始字符位置，从零计数。
            limit: 本次最多读取的字符数。

        Returns:
            文本片段、后续偏移、总字符数和容器标识。

        Raises:
            ValueError: 范围、路径或文件无效。
            BackendError: 容器未返回有效回执。
        """
        if (
            isinstance(offset, bool)
            or not isinstance(offset, int)
            or offset < 0
            or isinstance(limit, bool)
            or not isinstance(limit, int)
            or not 1 <= limit <= 24000
        ):
            raise ValueError("文件读取范围无效，每次最多读取 24000 字符")
        return self._file(
            task_id, environment_id, mounts, repository_id, path, {"op": "read", "offset": offset, "limit": limit}
        )

    def search_source(
        self,
        task_id: str,
        environment_id: str,
        mounts: list[WorkspaceMount],
        repository_id: str,
        query: str,
        path_filter: str,
        *,
        frozen: bool = False,
    ) -> dict[str, object]:
        """在只读容器内搜索项目符号或标识，调用方不能指定命令。

        Args:
            task_id: 节点尝试 ID。
            environment_id: 仓库的运行环境。
            mounts: 本次尝试允许访问的只读导出。
            repository_id: 要搜索的仓库。
            query: 单行搜索词。
            path_filter: 文件路径包含的字面量，可为空。
            frozen: 仅测试独占、无命令执行权的固定提交可复用临时盘快照。

        Returns:
            带文件摘要、行号及上下文的命中结果。
        """
        validate_query(query, path_filter)
        operation = {"op": "search", "query": query, "path_filter": path_filter}
        if frozen:
            operation["snapshot"] = task_id
        return self._file(task_id, environment_id, mounts, repository_id, ".", operation)

    def explore_source(
        self,
        task_id: str,
        environment_id: str,
        mounts: list[WorkspaceMount],
        repository_id: str,
        path_filter: str,
        offset: int,
        path: str,
    ) -> dict:
        """由固定容器程序分页列出仓库文件或读取代码行。"""
        validate_query("files", path_filter)
        if type(offset) is not int or not 0 <= offset <= 2**31 or not isinstance(path, str) or len(path) > 1024:
            raise ValueError("源码路径或偏移无效")
        return self._file(
            task_id,
            environment_id,
            mounts,
            repository_id,
            ".",
            {"op": "explore", "snapshot": task_id, "source_path": path, "path_filter": path_filter, "offset": offset},
        )

    def source_context(
        self,
        task_id: str,
        environment_id: str,
        mounts: list[WorkspaceMount],
        repository_id: str,
        location: dict,
    ) -> dict:
        """在只读容器内核对文件摘要并读取一个证据点附近的源码。

        Args:
            task_id: 此次建模身份。
            environment_id: 仓库执行环境。
            mounts: 已批准的只读挂载。
            repository_id: 本次唯一仓库。
            location: 本轮命中记录中的位置与文件摘要。

        Returns:
            可分配新证据编号的源码行和截断标志。
        """
        return self._file(task_id, environment_id, mounts, repository_id, ".", {"op": "context", "location": location})

    def source_digests(
        self,
        task_id: str,
        environment_id: str,
        mounts: list[WorkspaceMount],
        repository_id: str,
        paths: list[str],
    ) -> dict[str, str]:
        """复核历史本体依赖的文件，无需将整份源码交给模型。

        Args:
            task_id: 节点尝试 ID。
            environment_id: 仓库的运行环境。
            mounts: 本次允许访问的只读导出。
            repository_id: 受测仓库。
            paths: 本体标注的证据路径。

        Returns:
            本次仍能读取的文件摘要。
        """
        result = self._file(task_id, environment_id, mounts, repository_id, ".", {"op": "digests", "paths": paths})
        result.pop("containerId", None)
        return result

    def apply_patch(
        self,
        task_id: str,
        environment_id: str,
        mounts: list[WorkspaceMount],
        repository_id: str,
        path: str,
        old_text: str,
        new_text: str,
    ) -> dict[str, object]:
        """核对写权限后在容器内新建文件或替换唯一匹配的原文。

        Args:
            task_id: 所属任务或节点尝试。
            environment_id: 已配置的执行环境。
            mounts: 本次允许访问的工作区。
            repository_id: 目标仓库标识。
            path: 仓库内的相对路径。
            old_text: 要匹配的原文，空串表示只允许新建。
            new_text: 替换后的文本或新文件内容。

        Returns:
            文件路径、内容摘要、修改标记和容器标识。

        Raises:
            ValueError: 缺少写权限、文本超限或文件程序拒绝修改。
            BackendError: 无法核对容器执行结果。
        """
        if (
            not isinstance(old_text, str)
            or not isinstance(new_text, str)
            or len(old_text.encode("utf-8")) > 1024 * 1024
            or len(new_text.encode("utf-8")) > 1024 * 1024
        ):
            raise ValueError("替换文本必须是各不超过 1 MiB 的 UTF-8 文本")
        return self._file(
            task_id, environment_id, mounts, repository_id, path, {"op": "patch", "old": old_text, "new": new_text}
        )

    def stop_task(self, task_id: str) -> StopResult:
        """先推进任务取消版本，再清理经归属核对的容器。

        Args:
            task_id: 需要停止的任务或节点尝试。

        Returns:
            停止状态及处理的容器数量。
        """
        with self._guard:
            self._epochs[task_id] = self._epochs.get(task_id, 0) + 1
        stopped = 0
        for path in self.state_dir.glob("*.json"):
            try:
                record = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(record, dict) or record.get("taskId") != task_id:
                continue
            environment_id = record.get("environmentId")
            if not isinstance(environment_id, str) or path != self._manifest_path(task_id, environment_id):
                continue
            reference = record.get("containerId")
            if not isinstance(reference, str):
                continue
            stopped += int(self._remove(reference, task_id, environment_id))
        return {"status": "stopped", "containersStopped": stopped, "changesPreserved": True}

    def close(self) -> None:
        """阻止创建新容器，并尝试停止所有可识别的任务环境。

        Raises:
            BackendError: 清理完成后仍有任务容器未能确认停止。
        """
        with self._guard:
            if self._closed:
                return
            self._closed = True
        task_ids = set()
        for path in self.state_dir.glob("*.json"):
            try:
                value = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(value, dict) and isinstance(value.get("taskId"), str):
                    task_ids.add(value["taskId"])
            except (OSError, ValueError):
                pass
        errors = []
        for task_id in task_ids:
            try:
                self.stop_task(task_id)
            except BackendError as exc:
                errors.append(str(exc))
        if errors:
            raise BackendError("部分 Task 容器未能确认停止：" + "; ".join(errors))
