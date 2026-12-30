"""交接开发分支，向隔离容器提供受测提交的只读文件。"""

import fnmatch
import os
import re
import tempfile
from collections.abc import Collection
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from sqlite3 import Connection, Row
from typing import TYPE_CHECKING, TypedDict

from ..db.verification_dao import ready_repositories
from ..errors import FatalToolError
from ..repositories.git import _checkout_options, _git, inspect_changes
from .protocol import check

if TYPE_CHECKING:
    from ..tasks.workspace_tools import WorkspaceTools


class TestPaths(TypedDict):
    """展示仓库配置的测试目录和本次任务实际可写的范围。"""

    id: str
    patterns: list[str]
    directories: list[str]
    writeDenied: bool
    writable: bool


def allowed_path(path: str, patterns: Collection[str]) -> None:
    """按目录段匹配 glob，** 可以跨零至多个目录。

    Args:
        path: 请求写入的仓库相对路径。
        patterns: 当前节点生效的测试路径白名单。

    Raises:
        ValueError: 路径无效或没有命中任何授权规则。
    """
    check(isinstance(path, str) and path and not any(c in path for c in "\\:\0*?[]\n\r"), "测试路径无效")
    parts = path.split("/")
    check(
        len(parts) <= 64
        and all(
            p
            and p == p.strip()
            and not p.endswith(".")
            and p.lower() != ".git"
            and "~" not in p
            and not re.match(r"(?i)^(?:con|prn|aux|nul|com\d|lpt\d)(?:\.|$)", p)
            for p in parts
        ),
        "测试路径无效",
    )

    @cache
    def matches(i: int, rest: tuple[str, ...]) -> bool:
        if not rest:
            return i == len(parts)
        if rest[0] == "**":
            return matches(i, rest[1:]) or i < len(parts) and matches(i + 1, rest)
        return i < len(parts) and fnmatch.fnmatchcase(parts[i], rest[0]) and matches(i + 1, rest[1:])

    check(any(matches(0, tuple(pattern.split("/"))) for pattern in patterns), "测试文件超出 test_paths")


@dataclass(frozen=True)
class Candidate:
    path: Path
    branch: str
    base: str
    environment: str
    test_paths: tuple[str, ...]
    write_denied: bool

    @property
    def patterns(self) -> tuple[str, ...]:
        """按任务权限限制测试写入，节点开关不能覆盖明确的写入禁止。

        Returns:
            已授权的路径模式，禁止写入时为空。
        """
        return () if self.write_denied else self.test_paths

    def head(self) -> str:
        """核对任务分支及工作区状态。

        Returns:
            当前任务分支的 HEAD 提交。

        Raises:
            ValueError: 分支不属于任务、工作区不干净或无法读取提交。
        """
        check(re.fullmatch(r"sa/bug-[A-Za-z0-9-]+-[a-f0-9]{12}", self.branch), "仅接受 SA 任务分支")
        check(not inspect_changes(self.path, self.branch, "status")["stdout"], "请先在开发环节提交任务分支改动")
        return _git(self.path, "rev-parse", "--verify", "HEAD^{commit}")

    def diff(self, commit: str) -> str:
        """读取基线与指定提交间的差异，不调用外部 diff 或文本转换工具。

        Args:
            commit: 要核对的受测提交。

        Returns:
            包含二进制变更的 Git 差异。
        """
        return _git(self.path, "diff", "--no-ext-diff", "--no-textconv", "--binary", self.base, commit, "--")

    def export(self, destination: Path) -> None:
        """只导出 Git 索引内文件，不暴露管理目录和被忽略的本地文件。

        Args:
            destination: 当前验证尝试使用的导出目录。
        """
        destination.mkdir(parents=True, exist_ok=True)
        _git(
            self.path,
            *_checkout_options(self.path),
            "checkout-index",
            "--all",
            "--force",
            "--prefix=" + destination.as_posix() + "/",
        )

    def write_test(self, path: str, text: str, expected: str) -> str:
        """核对版本后仅替换并提交一个获准的测试文件，不向远端推送。

        Args:
            path: 需匹配测试写入范围的仓库相对路径。
            text: 测试文件完整正文。
            expected: 本次执行授权绑定的提交。

        Returns:
            重新核实的 HEAD，内容不变时仍为原提交。

        Raises:
            ValueError: 路径、版本、授权或工作区不符合写入条件。
            FatalToolError: 暂存或提交失败，只有 HEAD 未变化时才尝试还原。
        """
        allowed_path(path, self.patterns)
        check(isinstance(text, str) and len(text) <= 256_000, "需要测试文件内容，最多 256000 字符")
        check(self.head() == expected, "开发版本已变化")
        target = self.path / path
        self_path = self.path
        for part in path.split("/"):
            child = self_path / part
            check(
                not child.is_symlink()
                and child.resolve() == child
                and (not child.exists() or part in os.listdir(self_path)),
                "拒绝链接或路径别名",
            )
            self_path = child
        check(not target.exists() or target.is_file() and target.stat().st_nlink == 1, "不支持此文件类型")
        args = [*_checkout_options(self.path), "--literal-pathspecs"]
        check(not _git(self.path, "check-ignore", "--", path, missing_ok=True), "拒绝写入被忽略文件")
        old = target.read_bytes() if target.exists() else None
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as temp:
            temp.write(text.encode())
        os.replace(temp.name, target)
        try:
            _git(self.path, *args, "add", "--", path)
            if _git(self.path, *args, "diff", "--cached", "--name-only", "--", path):
                _git(
                    self.path,
                    *args,
                    "-c",
                    "commit.gpgSign=false",
                    "commit",
                    "--only",
                    "-m",
                    "test: 补充任务验收回归",
                    "--",
                    path,
                )
        except (ValueError, OSError) as error:
            if _git(self.path, "rev-parse", "HEAD") == expected:
                _git(self.path, *args, "restore", "--staged", "--", path)
                if old is None:
                    target.unlink(missing_ok=True)
                else:
                    target.write_bytes(old)
            raise FatalToolError(str(error)) from error
        return self.head()


def describe_paths(repos: dict[str, Candidate], write: bool) -> list[TestPaths]:
    """列出已有测试目录及配置的写入规则，目录存在不授予写权限。

    Args:
        repos: 已核准读取的任务仓库。
        write: 编码测试节点是否开启测试写入。

    Returns:
        各仓库相对路径、规则与本节点的有效写入状态。
    """
    result = []
    for key, repo in repos.items():
        folders = (repo.path / name for name in ("__tests__", "tests", "test"))
        directories = [p.name + "/" for p in folders if p.is_dir() and p.resolve() == p]
        result.append(
            {
                "id": key,
                "patterns": list(repo.test_paths),
                "directories": directories,
                "writeDenied": repo.write_denied,
                "writable": write and bool(repo.patterns),
            }
        )
    return result


def candidates(
    workspace: "WorkspaceTools | None",
    db: Connection,
    task: Row,
    selected: Collection[str] | None = None,
) -> dict[str, Candidate]:
    """复用有效读取授权，独立核对测试写入范围。

    Args:
        workspace: 工作区工具。
        db: 当前数据库连接。
        task: 验证所属任务。
        selected: 本轮所选仓库 ID，旧计划省略时使用全部已交接仓库。

    Returns:
        按仓库 ID 索引的受测工作区。

    Raises:
        ValueError: 开发未交接或所选仓库授权已变化。
    """
    check(workspace is not None, "请先启用 Docker 工作区")
    check(
        task["status"] == "completed" and not task["hold_reason"] and not task["run_id"], "请先结束编码并完成开发交接"
    )
    catalog = workspace.workspaces._repositories(task)
    requests = ready_repositories(db, task)
    if selected is not None:
        check(requests.keys() >= set(selected), "任务仓库已变化，请重新选择")
        requests = {key: requests[key] for key in selected}
    check(requests and requests.keys() <= catalog.keys(), "缺少已交接的任务仓库")
    result = {}
    for env in {catalog[key].environment for key in requests}:
        for mount in workspace._mounts(db, task, env, repository_ids=requests):
            key = mount.repository_id
            if key not in requests:
                continue
            request, repo = requests[key], catalog[key]
            check(request["branch"] != repo.base_branch, "禁止在基线分支测试写入")
            # 开发 Worker 只申请读取不代表用户禁止写入。测试另由节点开关和 test_paths 授权。
            effects = workspace.workspaces.permissions.effects(db, task, repo)
            result[key] = Candidate(
                mount.path,
                request["branch"],
                request["base_sha"],
                env,
                repo.test_paths,
                write_denied=effects["write"] == "deny",
            )
    check(requests.keys() == result.keys(), "请先核对所有仓库的读取权限")
    return result
