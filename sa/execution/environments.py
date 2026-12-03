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


def _integer(data: dict, name: str, default: int, low: int, high: int) -> int:
    value = data.get(name, default)
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ValueError(f"环境 {name} 必须是 {low}–{high} 的整数")
    return value


class EnvironmentCatalog:
    def __init__(self, environments: dict[str, Environment]):
        self._environments = dict(environments)

    @classmethod
    def load(cls, path: Path) -> EnvironmentCatalog:
        try:
            with Path(path).open("rb") as handle:
                config = tomllib.load(handle)
        except FileNotFoundError:
            return cls({})
        except (tomllib.TOMLDecodeError, UnicodeError) as exc:
            raise ValueError(f"无法读取执行环境配置：{exc}") from None
        records = config.get("environments")
        if not isinstance(records, dict):
            # 配置内容无效，保留 CLI 统一捕获的 ValueError；不是调用参数类型错误。
            raise ValueError("执行环境配置需要 environments 表")  # noqa: TRY004
        environments = {}
        for key, data in records.items():
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", key) or not isinstance(data, dict):
                raise ValueError("执行环境 ID 或配置表无效")
            unknown = set(data) - {"image", "cpus", "memory_mb", "pids_limit", "tmpfs_mb",
                                   "timeout_seconds", "user", "network", "python"}
            if unknown:
                raise ValueError(f"环境 {key} 含未支持的配置字段：{', '.join(sorted(unknown))}")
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
            environments[key] = Environment(key, image, float(cpus),
                _integer(data, "memory_mb", 512, 64, 65536),
                _integer(data, "pids_limit", 128, 8, 4096),
                _integer(data, "tmpfs_mb", 128, 8, 4096),
                _integer(data, "timeout_seconds", 120, 1, 3600), user, "none", python)
        return cls(environments)

    def get(self, environment_id: str) -> Environment:
        try:
            return self._environments[environment_id]
        except KeyError:
            raise ValueError(f"未配置执行环境 {environment_id}，请检查 .sa/environments.toml") from None
