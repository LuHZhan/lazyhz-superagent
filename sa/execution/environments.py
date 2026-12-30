"""Validated SA execution profiles. Credentials never belong in a profile."""

from __future__ import annotations

import math
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Environment:
    id: str
    image: str
    cpus: float = 1.0
    memory_mb: int = 512
    pids_limit: int = 128
    tmpfs_mb: int = 128
    timeout_seconds: int = 120
    user: str = "1000:1000"
    network: str = "none"
    python: str = "python3"


def _integer(data: dict[str, object], name: str, default: int, low: int, high: int) -> int:
    value = data.get(name, default)
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ValueError(f"环境 {name} 必须是 {low}–{high} 的整数")
    return value


def _parse_environment(key: str, data: object) -> Environment | None:
    """逐项检查容器配置，禁用的环境同样需要通过校验。

    Args:
        key: 环境 ID。
        data: TOML 中的单个环境声明。

    Returns:
        可启用的环境，显式禁用时返回 None。

    Raises:
        ValueError: 环境标识、镜像、资源限制或隔离选项不符合要求。
    """
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", key) or not isinstance(data, dict):
        raise ValueError("执行环境 ID 或配置表无效")
    unknown = set(data) - {
        "image",
        "cpus",
        "memory_mb",
        "pids_limit",
        "tmpfs_mb",
        "timeout_seconds",
        "user",
        "network",
        "python",
        "enabled",
    }
    if unknown:
        raise ValueError(f"环境 {key} 含未支持的配置字段：{', '.join(sorted(unknown))}")
    enabled = data.get("enabled", True)
    if enabled is not True and enabled is not False:
        raise ValueError(f"环境 {key}.enabled 需要布尔值")
    image = data.get("image")
    if not isinstance(image, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/:@-]{0,240}", image):
        raise ValueError(f"环境 {key}.image 需要有效镜像名称或 digest")
    cpus = data.get("cpus", 1.0)
    if isinstance(cpus, bool) or not isinstance(cpus, (int, float)) or not math.isfinite(cpus) or not 0.1 <= cpus <= 64:
        raise ValueError(f"环境 {key}.cpus 需要 0.1–64 的有限数字")
    user = data.get("user", "1000:1000")
    if not isinstance(user, str) or not re.fullmatch(r"[1-9][0-9]{0,8}:[1-9][0-9]{0,8}", user):
        raise ValueError(f"环境 {key}.user 必须指定非 root 的数字 UID:GID")
    if data.get("network", "none") != "none":
        raise ValueError("首版执行环境仅支持 network='none'；联网环境需另行实现并验证")
    python = data.get("python", "python3")
    if not isinstance(python, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", python):
        raise ValueError("环境 python 需要镜像内 Python 3 命令名")
    profile = Environment(
        id=key,
        image=image,
        cpus=float(cpus),
        memory_mb=_integer(data, "memory_mb", 512, 64, 65536),
        pids_limit=_integer(data, "pids_limit", 128, 8, 4096),
        tmpfs_mb=_integer(data, "tmpfs_mb", 128, 8, 4096),
        timeout_seconds=_integer(data, "timeout_seconds", 120, 1, 3600),
        user=user,
        network="none",
        python=python,
    )
    return profile if enabled else None


class EnvironmentCatalog:
    def __init__(self, environments: dict[str, Environment | None]) -> None:
        self._environments = dict(environments)

    @classmethod
    def load(cls, path: Path) -> EnvironmentCatalog:
        """读取执行环境登记表，保留已禁用环境的 ID。

        Args:
            path: 环境配置文件。

        Returns:
            经过校验的环境登记表，文件缺失时为空。

        Raises:
            ValueError: 配置格式或环境参数无效。
        """
        try:
            config = tomllib.loads(Path(path).read_text(encoding="utf-8-sig"))
        except FileNotFoundError:
            return cls({})
        except (tomllib.TOMLDecodeError, UnicodeError) as exc:
            raise ValueError(f"无法读取执行环境配置：{exc}") from None
        records = config.get("environments")
        if not isinstance(records, dict):
            # 配置内容无效，保留 CLI 统一捕获的 ValueError；不是调用参数类型错误。
            raise ValueError("执行环境配置需要 environments 表")  # noqa: TRY004
        return cls({key: _parse_environment(key, data) for key, data in records.items()})

    def update_one(self, key: str, validated: EnvironmentCatalog) -> None:
        """只发布刚保存的测试环境，保留其余环境在启动时加载的配置。

        Args:
            key: 本次保存的环境 ID。
            validated: 写入前已校验的配置。
        """
        self._environments[key] = validated._environments[key]

    def get(self, environment_id: str) -> Environment:
        try:
            environment = self._environments[environment_id]
        except KeyError:
            raise ValueError(f"未配置执行环境 {environment_id}，请检查 .sa/environments.toml") from None
        if environment is None:
            raise ValueError(f"Docker 环境 {environment_id} 已停用，请更换环境或重新启用")
        return environment
