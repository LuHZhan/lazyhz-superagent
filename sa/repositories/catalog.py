"""Project-scoped repository configuration for this installation."""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import TypedDict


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


class ProjectRepository(TypedDict):
    """工作台可见的仓库摘要，不含路径或远端地址。"""

    id: str
    role: str
    description: str


class LocalProject(TypedDict):
    """工作台可选的本地项目。"""

    id: str
    description: str
    repositories: list[ProjectRepository]


def _table(value: object, location: str) -> dict[str, object]:
    if not isinstance(value, dict):
        # Invalid external configuration is a startup validation failure.
        raise ValueError(f"仓库配置 {location} 必须是 TOML 表")  # noqa: TRY004
    return value


def _string(record: dict[str, object], key: str, location: str) -> str:
    value = record.get(key)
    if (not isinstance(value, str) or not value.strip()
            or any(ord(char) < 32 for char in value)):
        raise ValueError(f"仓库配置 {location}.{key} 需要单行非空字符串")
    return value.strip()


def _repository_ids(value: object, repositories: dict[str, object], field: str) -> list[str]:
    """核对自动授权列表中的仓库是否全部属于当前项目。

    Args:
        value: 配置中的候选 ID 列表。
        repositories: 本项目登记的仓库表。
        field: 配置项的完整路径。

    Returns:
        已核对的原始 ID 列表。

    Raises:
        ValueError: 配置不是列表或引用了未登记的仓库。
    """
    if not isinstance(value, list) or any(
        not isinstance(key, str) or key not in repositories for key in value
    ):
        raise ValueError(f"{field} 只能包含本项目已登记的仓库 ID")
    return value


def _test_paths(value: object, entry: str) -> tuple[str, ...]:
    """仅允许限定测试文件范围的仓库内相对路径模式。

    Args:
        value: 配置中的 test_paths。
        entry: 当前仓库的配置路径。

    Returns:
        不可变的路径模式，未配置时为空。

    Raises:
        ValueError: 含非法路径、Git 元数据路径或覆盖全仓库的通配符。
    """
    if not isinstance(value, list) or any(
        not isinstance(p, str) or not p.strip() or any(c in p for c in "\\:\x00")
        or any(part.lower() in ("", ".", "..", ".git") for part in p.split("/"))
        or p in ("*", "**", "**/*") for p in value
    ):
        raise ValueError(f"{entry}.test_paths 需要限定测试文件的相对路径 glob 数组")
    return tuple(value)


def _project_repositories(project: str, raw: object) -> dict[str, Repository]:
    """按项目校验配置，确保本地 clone 互不共用。

    Args:
        project: 项目 ID。
        raw: TOML 中未经校验的项目表。

    Returns:
        按仓库 ID 索引的配置。

    Raises:
        ValueError: 访问范围、目录或仓库字段无效。
    """
    location = f"projects.{project}"
    record = _table(raw, location)
    repositories = _table(record.get("repositories"), f"{location}.repositories")
    allowed = _repository_ids(record.get("auto_repair", []), repositories, f"{location}.auto_repair")
    # 未声明 auto_read 时继承 auto_repair，显式空列表则不继承。
    readable = _repository_ids(record.get("auto_read", allowed), repositories, f"{location}.auto_read")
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
        entries[key] = Repository(
            test_paths=_test_paths(values.get("test_paths", []), entry),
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
    return entries


class RepositoryCatalog:
    def __init__(self, projects: dict[str, dict[str, Repository]]) -> None:
        self._projects = projects

    @classmethod
    def load(cls, path: Path) -> RepositoryCatalog:
        """加载所有项目的仓库配置。

        Args:
            path: 本机仓库配置文件。

        Returns:
            已校验的登记表，文件不存在时返回空表。

        Raises:
            ValueError: TOML 解析或项目配置校验失败。
        """
        try:
            with Path(path).open("rb") as handle:
                config = tomllib.load(handle)
        except FileNotFoundError:
            return cls({})
        except (tomllib.TOMLDecodeError, UnicodeError) as exc:
            raise ValueError(f"无法读取仓库配置 {path}: {exc}") from None

        projects = _table(config.get("projects"), "projects")
        return cls({key: _project_repositories(key, raw) for key, raw in projects.items()})

    def for_project(self, project: str) -> dict[str, Repository]:
        return self._projects.get(project, {}).copy()

    def local_projects(self) -> list[LocalProject]:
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
