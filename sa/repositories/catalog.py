"""Project-scoped repository configuration for this installation."""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Repository:
    id: str
    description: str
    role: str
    clone_path: Path
    remote_url: str
    base_branch: str
    auto_repair: bool
    environment: str = "default"
    auto_read: bool = False
    test_paths: tuple[str, ...] = ()


def _table(value: object, location: str) -> dict:
    if not isinstance(value, dict):
        # Invalid external configuration is a startup validation failure.
        raise ValueError(f"仓库配置 {location} 必须是 TOML 表")  # noqa: TRY004
    return value


def _string(record: dict, key: str, location: str) -> str:
    value = record.get(key)
    if (not isinstance(value, str) or not value.strip()
            or any(ord(char) < 32 for char in value)):
        raise ValueError(f"仓库配置 {location}.{key} 需要单行非空字符串")
    return value.strip()


class RepositoryCatalog:
    def __init__(self, projects: dict[str, dict[str, Repository]]):
        self._projects = projects

    @classmethod
    def load(cls, path: Path) -> RepositoryCatalog:
        try:
            with Path(path).open("rb") as handle:
                config = tomllib.load(handle)
        except FileNotFoundError:
            return cls({})
        except (tomllib.TOMLDecodeError, UnicodeError) as exc:
            raise ValueError(f"无法读取仓库配置 {path}: {exc}") from None

        projects = {}
        for project, raw in _table(config.get("projects"), "projects").items():
            location = f"projects.{project}"
            record = _table(raw, location)
            repositories = _table(record.get("repositories"), f"{location}.repositories")
            allowed = record.get("auto_repair", [])
            if not isinstance(allowed, list) or any(
                not isinstance(key, str) or key not in repositories for key in allowed
            ):
                raise ValueError(f"{location}.auto_repair 只能包含本项目已登记的仓库 ID")
            readable = record.get("auto_read", allowed)
            if not isinstance(readable, list) or any(
                not isinstance(key, str) or key not in repositories for key in readable
            ):
                raise ValueError(f"{location}.auto_read 只能包含本项目已登记的仓库 ID")

            entries = {}
            clone_paths = set()
            for key, data in repositories.items():
                entry = f"{location}.repositories.{key}"
                if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", key):
                    raise ValueError(f"{entry} 的仓库 ID 需要 1–64 位英文字母、数字、下划线、点或连字符，首位为字母或数字")
                values = _table(data, entry)
                environment = values.get("environment", "default")
                if (not isinstance(environment, str)
                        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", environment)):
                    raise ValueError(f"{entry}.environment 需要有效的环境 ID")
                directory = Path(_string(values, "clone_path", entry))
                if not directory.is_absolute():
                    raise ValueError(f"{entry}.clone_path 需要 BUG 专用 clone 的绝对路径")
                directory = directory.resolve()
                if directory in clone_paths:
                    raise ValueError(f"{entry}.clone_path 已由本项目的另一个仓库使用")
                clone_paths.add(directory)
                patterns = values.get("test_paths", [])
                if not isinstance(patterns, list) or any(
                    not isinstance(p, str) or not p.strip() or any(c in p for c in "\\:\x00")
                    or any(part.lower() in ("", ".", "..", ".git") for part in p.split("/"))
                    or p in ("*", "**", "**/*") for p in patterns
                ):
                    raise ValueError(f"{entry}.test_paths 需要限定测试文件的相对路径 glob 数组")
                entries[key] = Repository(
                    test_paths=tuple(patterns),
                    id=key,
                    description=_string(values, "description", entry),
                    role=_string(values, "role", entry),
                    clone_path=directory,
                    remote_url=_string(values, "remote_url", entry),
                    base_branch=_string(values, "base_branch", entry),
                    auto_repair=key in allowed,
                    environment=environment,
                    auto_read=key in readable,
                )
            projects[project] = entries
        return cls(projects)

    def for_project(self, project: str) -> dict[str, Repository]:
        return self._projects.get(project, {}).copy()

    def local_projects(self) -> list[dict]:
        """列出创建本地任务时可选的项目及仓库职责。

        Returns:
            非空项目及其仓库的公开说明，不包含本机路径、远端地址或授权。
        """
        return [
            {
                "id": project,
                "description": "；".join(f"{repo.id}：{repo.description}" for repo in repositories.values()),
                "repositories": [
                    {"id": repo.id, "role": repo.role, "description": repo.description}
                    for repo in repositories.values()
                ],
            }
            for project, repositories in sorted(self._projects.items()) if repositories
        ]
