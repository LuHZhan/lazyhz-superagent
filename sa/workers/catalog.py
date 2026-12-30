"""本机 Worker 类型目录及工作台可见的选项。"""

import hashlib
import json
import re
import tomllib
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Literal, NotRequired, Self, TypedDict, TypeGuard

from ..errors import BackendError

DEFAULT_WORKER_TYPE_ID = "codex"


class WorkerTypeOption(TypedDict):
    """工作台仅接收展示信息，不接收启动配置。"""

    id: str
    name: str
    available: bool
    reason: NotRequired[str]


class WorkerTypeState(TypedDict):
    """同一版本的默认值和可选项。"""

    defaultWorkerTypeId: str
    workerTypes: list[WorkerTypeOption]


@dataclass(frozen=True)
class WorkerType:
    """本机登记的只读配置，不包含具体 Worker 实例的状态。"""

    id: str
    name: str
    runtime: Literal["codex", "acp", "demo"]
    command: Path | None = field(default=None, repr=False)
    args: tuple[str, ...] = field(default=(), repr=False)
    enabled: bool = True
    isolation_verified: bool = False
    env: tuple[str, ...] = field(default=(), repr=False)
    home: Path | None = field(default=None, repr=False)
    account_ref: str = field(default="", repr=False)
    model: str | None = None
    reasoning_effort: str | None = None

    @property
    def config_id(self) -> str:
        """指纹绑定执行配置，改展示名或暂时禁用不改变原委派。"""
        settings = (
            self.id,
            self.runtime,
            str(self.command),
            self.args,
            self.env,
            str(self.home),
            self.account_ref,
            self.model,
        )
        # 未指定推理强度时保留已保存委派的配置指纹。
        if self.reasoning_effort:
            settings += (self.reasoning_effort,)
        return hashlib.sha256(json.dumps(settings, ensure_ascii=False).encode()).hexdigest()


def _is_text(value: object) -> TypeGuard[str]:
    return isinstance(value, str) and bool(value.strip()) and value.isprintable()


def homes_overlap(first: Path, second: Path) -> bool:
    """登录目录已经解析到真实路径，父子目录也会共享部分配置。"""
    return first.is_relative_to(second) or second.is_relative_to(first)


def _credential_names(location: str, names: object) -> tuple[str, ...]:
    """只放行本类型声明的认证变量名，拒绝启动选项、搜索路径和 SA 的凭据。"""
    if not isinstance(names, list):
        raise ValueError(f"{location}.env 需要凭据变量名数组")  # noqa: TRY004 - TOML 配置错误统一返回 ValueError。
    for name in names:
        if (
            not isinstance(name, str)
            or not re.fullmatch(r"[A-Z][A-Z0-9_]*_(?:API_KEY|API_TOKEN|AUTH_TOKEN|ACCESS_TOKEN)", name)
            or name.startswith(("SA_", "CODING_", "CODEX_", "DEEPSEEK_", "OPENAI_"))
        ):
            raise ValueError(f"{location}.env 包含无效或保留的凭据变量名")
    return tuple(sorted(set(names)))


def _parse_type(type_id: str, data: object) -> WorkerType:
    """校验附加类型，错误信息只定位字段，不回显命令或参数。"""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", type_id):
        raise ValueError("Worker 类型 ID 需要 1–64 位字母、数字、下划线、点或连字符，首位为字母或数字")
    if type_id.lower() in {"codex", "demo"}:
        raise ValueError("不能重定义内置 Worker 类型 codex 或 demo")
    location = f"types.{type_id}"
    if not isinstance(data, dict) or not data:
        raise ValueError(f"{location} 需要非空的 TOML 表")
    if data.keys() - {
        "name",
        "runtime",
        "command",
        "args",
        "enabled",
        "isolation_verified",
        "home",
        "env",
        "account_ref",
    }:
        raise ValueError(f"{location} 包含未支持的字段，请检查 workers.toml")
    name = data.get("name")
    if not _is_text(name):
        raise ValueError(f"{location}.name 需要单行非空字符串")
    if data.get("runtime") != "acp":
        raise ValueError(f"{location}.runtime 只支持 acp")
    command = data.get("command")
    if not _is_text(command) or not Path(command).is_absolute():
        raise ValueError(f"{location}.command 需要程序的绝对路径")
    args = data.get("args", [])
    if not isinstance(args, list) or not all(_is_text(arg) for arg in args):
        raise ValueError(f"{location}.args 需要由单行非空字符串组成的数组")
    enabled = data.get("enabled", True)
    if enabled is not True and enabled is not False:
        raise ValueError(f"{location}.enabled 需要布尔值")
    isolated = data.get("isolation_verified", False)
    if isolated is not True and isolated is not False:
        raise ValueError(f"{location}.isolation_verified 需要布尔值")
    home = None
    if "home" in data:
        if not _is_text(data["home"]) or not Path(data["home"]).is_absolute():
            raise ValueError(f"{location}.home 需要独立目录的绝对路径")
        try:
            home = Path(data["home"]).resolve()
        except (OSError, RuntimeError):
            raise ValueError(f"{location}.home 无法解析为独立目录") from None
        if home == Path(home.anchor) or homes_overlap(home, (Path.home() / ".codex").resolve()):
            raise ValueError(f"{location}.home 需要专用目录")
    credentials = _credential_names(location, data.get("env", []))
    if ("account_ref" in data or credentials) and not _is_text(data.get("account_ref")):
        raise ValueError(f"{location}.account_ref 需要非敏感的账号标识")
    return WorkerType(
        type_id,
        name.strip(),
        "acp",
        Path(command),
        tuple(args),
        enabled,
        isolation_verified=isolated,
        env=credentials,
        home=home,
        account_ref=data.get("account_ref", ""),
    )


@dataclass(frozen=True)
class WorkerTypeCatalog:
    """启动时加载的只读目录，内置类型排在首位并作为默认值。"""

    _types: tuple[WorkerType, ...]
    _codex_reason: str | None = field(default=None, repr=False)
    _probes: tuple[tuple[str, str | None], ...] = ()

    @classmethod
    def codex(cls) -> Self:
        """返回仅包含内置 Codex 类型的目录。"""
        return cls((WorkerType(DEFAULT_WORKER_TYPE_ID, "Codex", "codex"),))

    @classmethod
    def load(cls, path: Path) -> Self:
        """加载真实模式的本机配置，不启动或探测任何程序。

        Args:
            path: 本机 workers.toml 路径。

        Returns:
            以 Codex 为默认类型的目录，文件不存在时只有 Codex。

        Raises:
            ValueError: 文件无法读取或任一类型配置无效。
        """
        builtin = cls.codex()
        try:
            config = tomllib.loads(path.read_text(encoding="utf-8-sig"))
        except FileNotFoundError:
            return builtin
        except (UnicodeError, tomllib.TOMLDecodeError):
            raise ValueError("workers.toml 需要有效的 UTF-8 TOML，不能重复定义类型或字段") from None
        except OSError:
            raise ValueError("无法读取 workers.toml") from None

        types = config.get("types")
        if config.keys() != {"types"} or not isinstance(types, dict) or not types:
            raise ValueError("workers.toml 顶层只允许非空的 types 表")
        extra = tuple(_parse_type(key, value) for key, value in types.items())
        homes = [item.home for item in extra if item.home is not None]
        if any(homes_overlap(home, other) for index, home in enumerate(homes) for other in homes[:index]):
            raise ValueError("不同 Worker 类型的 home 目录不能重叠")
        return cls(builtin._types + extra)

    @classmethod
    def demo(cls) -> Self:
        """返回与本机配置隔离的演示目录。"""
        return cls((WorkerType("demo", "Demo", "demo"),))

    @property
    def default_id(self) -> str:
        """返回当前模式下新任务的默认类型 ID。"""
        return self._types[0].id

    @property
    def acp_types(self) -> tuple[WorkerType, ...]:
        """列出已启用且经本机确认隔离的 ACP 配置。"""
        return tuple(item for item in self._types if item.runtime == "acp" and item.enabled and item.isolation_verified)

    def configured(self, codex: WorkerType, probes: dict[str, str | None]) -> Self:
        """合并应用的 Codex 配置和本次握手结果，保留已登记的其他类型。"""
        return replace(self, _types=(codex, *self._types[1:]), _probes=tuple(probes.items()))

    def with_codex_status(self, reason: str | None) -> Self:
        """将应用核验的 Codex 状态用于新的只读快照。

        Args:
            reason: 可展示的不可用原因，传入 None 表示恢复可用。

        Returns:
            与原目录共享类型定义的新快照，演示模式直接返回原目录。
        """
        if self.default_id != "codex":
            return self
        return replace(self, _codex_reason=reason)

    def _unavailable_reason(self, worker_type: WorkerType) -> str | None:
        """工作台展示和任务受理共享同一个可用性判断。"""
        if not worker_type.enabled:
            return "该 Worker 类型已禁用"
        if worker_type.runtime == "acp":
            if not worker_type.isolation_verified:
                return "尚未确认 ACP Agent 的原生工具隔离"
            return dict(self._probes).get(worker_type.id, "尚未验证 ACP 连接")
        if worker_type.runtime == "codex":
            return self._codex_reason
        return None

    def get(self, type_id: str) -> WorkerType:
        """按 ID 查找已登记类型，包含已禁用的类型。

        Args:
            type_id: 任务指定的类型 ID。

        Returns:
            对应的本机配置。

        Raises:
            ValueError: ID 未登记。
        """
        for worker_type in self._types:
            if worker_type.id == type_id:
                return worker_type
        raise ValueError("未知的 Worker 类型")

    def get_bound(self, type_id: str, config_id: str | None) -> WorkerType:
        """仅使用当前仍受信任的相同配置，旧内置任务允许缺少历史指纹。"""
        try:
            self.ensure_available(type_id)
        except ValueError as error:
            raise BackendError(f"{type_id} 不可用，恢复原配置后重试。{error}") from error
        worker_type = self.get(type_id)
        if config_id is None and worker_type.runtime in ("codex", "demo"):
            return worker_type
        if config_id != worker_type.config_id:
            raise BackendError(f"{type_id} 的执行配置已变更，请恢复原配置后重试")
        return worker_type

    def options(self) -> list[WorkerTypeOption]:
        """按登记顺序生成工作台选项，调用方可独立补充动态状态。"""
        options: list[WorkerTypeOption] = []
        for worker_type in self._types:
            reason = self._unavailable_reason(worker_type)
            option: WorkerTypeOption = {
                "id": worker_type.id,
                "name": worker_type.name,
                "available": reason is None,
            }
            if reason is not None:
                option["reason"] = reason
            options.append(option)
        return options

    def state(self) -> WorkerTypeState:
        """生成工作台状态与手动重载接口共用的响应。"""
        return {"defaultWorkerTypeId": self.default_id, "workerTypes": self.options()}

    def ensure_available(self, type_id: str | None) -> str:
        """核对本机配置与运行时，返回新任务应记录的类型。

        Args:
            type_id: 显式选择的类型 ID，省略时传入 None。

        Returns:
            已确认可用的类型 ID。

        Raises:
            ValueError: 类型未知、已禁用或尚未接入运行时。
        """
        if type_id is None:
            type_id = self.default_id
        reason = self._unavailable_reason(self.get(type_id))
        if reason is not None:
            raise ValueError(reason)
        return type_id
