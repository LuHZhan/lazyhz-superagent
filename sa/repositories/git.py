"""从配置的远端开发分支准备并核对任务工作树。"""

from __future__ import annotations

import errno
import hashlib
import os
import re
import subprocess
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TypedDict
from urllib.parse import urlsplit
from urllib.request import url2pathname

from .catalog import Repository


@dataclass(frozen=True)
class Worktree:
    path: Path
    branch: str
    base_sha: str


class WorktreeLockBusy(RuntimeError):
    """Another preparation currently owns the base clone's file lock."""


def _git(directory: Path, *args: str, input_text: str | None = None, missing_ok: bool = False) -> str:
    """在限定环境中执行 Git，不向工作台转发可能包含凭据的诊断正文。

    Args:
        directory: 命令执行目录。
        args: 传给 Git 的固定选项与命令参数。
        input_text: 可选的标准输入。
        missing_ok: 允许查询未命中时以退出码 1 返回空字符串。

    Returns:
        去掉末尾换行的标准输出。

    Raises:
        ValueError: 执行超时或返回未允许的退出码。
    """
    env = {
        key: os.environ[key]
        for key in (
            "PATH",
            "SystemRoot",
            "WINDIR",
            "COMSPEC",
            "HOME",
            "USERPROFILE",
            "APPDATA",
            "LOCALAPPDATA",
            "TMP",
            "TEMP",
            "TMPDIR",
            "SSH_AUTH_SOCK",
            "PROGRAMFILES",
            "PROGRAMFILES(X86)",
            "PROGRAMDATA",
        )
        if key in os.environ
    }
    env.update(GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="Never", GIT_ALLOW_PROTOCOL="file:https:ssh", LC_ALL="C")
    command = [
        "git",
        "-C",
        str(directory),
        "-c",
        "core.hooksPath=/dev/null",
        "-c",
        "core.fsmonitor=false",
        "-c",
        "submodule.recurse=false",
        "-c",
        "gc.auto=0",
        "-c",
        "maintenance.auto=false",
        *args,
    ]
    try:
        # update-ref is a line protocol. Keep LF bytes on Windows as well.
        proc = subprocess.run(
            command, input=(input_text or "").encode("utf-8"), capture_output=True, env=env, timeout=90, check=False
        )
    except subprocess.TimeoutExpired:
        raise ValueError("准备工作区时 Git 超时，请核对网络和仓库状态后重试") from None
    if proc.returncode == 0:
        return proc.stdout.decode("utf-8", errors="replace").rstrip("\r\n")
    if missing_ok and proc.returncode == 1:
        return ""
    # Avoid putting remote helper diagnostics (which may include credentials) in the panel.
    error = proc.stderr.lower()
    if b"smudge filter" in error or b"clean filter" in error:
        raise ValueError("该仓库的文件需要外部 Git 过滤器，SA 无法在本机安全地准备完整工作区")
    if b"couldn't find remote ref" in error:
        raise ValueError("远端缺少已配置的开发分支，请核对分支名称或先推送该分支")
    operation = next(
        (
            arg
            for arg in args
            if arg
            in {
                "fetch",
                "worktree",
                "show-ref",
                "remote",
                "rev-parse",
                "check-ref-format",
                "config",
                "update-ref",
                "symbolic-ref",
                "ls-files",
            }
        ),
        "git",
    )
    raise ValueError(
        f"准备工作区时 git {operation} 失败（退出码 {proc.returncode}），请核对专用 clone、远端开发分支和当前工作区状态"
    )


def _remote_identity(location: str, directory: Path) -> str:
    """规范化仓库位置以核对本机 clone 绑定的远端。

    Args:
        location: 仓库配置或 Git 返回的地址。
        directory: 解析本地相对路径时的基准目录。

    Returns:
        可比较的远端地址或本地绝对路径。

    Raises:
        ValueError: 地址不受支持或含不允许的凭据信息。
    """
    if location.startswith("-") or "::" in location or any(ord(c) < 32 for c in location):
        raise ValueError("仓库远端需要 HTTPS、SSH 或本地 Git 路径")
    if Path(location).is_absolute():
        return os.path.normcase(str(Path(location).resolve()))
    url = urlsplit(location)
    if url.scheme == "file" and url.netloc in ("", "localhost"):
        return os.path.normcase(str(Path(url2pathname(url.path)).resolve()))
    if url.scheme in ("ssh", "https") and url.hostname and url.path and not url.password:
        return location.rstrip("/")
    if re.fullmatch(r"(?:[A-Za-z0-9_.-]+@)?[A-Za-z0-9_.-]+:[^:\s]+", location):
        return location
    if location.startswith(("./", "../", ".\\", "..\\")):
        return os.path.normcase(str((directory / location).resolve()))
    raise ValueError("仓库远端需要 HTTPS、SSH 或本地 Git 路径，凭据由本机 Git 管理")


@contextmanager
def _clone_lock(git_dir: Path, *, blocking: bool = True) -> Iterator[None]:
    """按仓库互斥准备分支，进程中断后由操作系统释放文件锁。

    Args:
        git_dir: 共享的 Git 管理目录。
        blocking: 是否等待其他准备操作释放锁。

    Yields:
        可独占准备工作区的时间段。

    Raises:
        WorktreeLockBusy: 非阻塞申请时已有其他操作占用锁。
    """
    with (git_dir / "sa-worktrees.lock").open("a+b") as handle:
        if os.name == "nt":
            import msvcrt

            # Byte-range locks can extend past EOF, so no lock-file write is needed.
            handle.seek(0)
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK if blocking else msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                if not blocking and exc.errno == errno.EACCES:
                    raise WorktreeLockBusy from exc
                raise
        else:
            import fcntl

            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX if blocking else fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise WorktreeLockBusy from exc
        yield


def _checkout_options(clone: Path) -> list[str]:
    # gitattributes may select locally installed filters. These would otherwise execute on
    # the SA host during checkout. A repository that really uses one must fail explicitly.
    keys = _git(
        clone, "config", "-z", "--name-only", "--get-regexp", r"^filter\..*\.(process|smudge|clean)$", missing_ok=True
    )
    filters = {key.rsplit(".", 1)[0] for key in keys.split("\0") if key}
    return [
        arg
        for name in sorted(filters)
        for setting in ("process=", "smudge=", "clean=", "required=true")
        for arg in ("-c", f"{name}.{setting}")
    ]


class ChangeReport(TypedDict):
    exitCode: int
    stdout: str
    truncated: bool


def inspect_changes(path: Path, branch: str, action: str) -> ChangeReport:
    """核对绑定分支后执行固定的只读 Git 查询。

    Args:
        path: 当前任务的工作区路径。
        branch: 任务登记的分支名。
        action: status 查询工作区状态，diff 查询相对 HEAD 的变更统计。

    Returns:
        截断到 12000 字符的输出、退出码和截断标记。

    Raises:
        ValueError: 分支不匹配、命令不受支持或 Git 查询失败。
    """
    prefix = ["--no-pager", "--no-optional-locks", *_checkout_options(path)]
    if _git(path, *prefix, "symbolic-ref", "--quiet", "HEAD", missing_ok=True) != f"refs/heads/{branch}":
        raise ValueError("工作区当前分支与任务登记不符")
    if action == "status":
        args = ["status", "--porcelain=v1", "--ignore-submodules=all", "--untracked-files=normal"]
    elif action == "diff":
        args = ["diff", "--no-ext-diff", "--no-textconv", "--ignore-submodules=all", "--stat", "HEAD", "--"]
    else:
        raise ValueError("Git 查询只支持 status 或 diff")
    text = _git(path, *prefix, *args)
    return {"exitCode": 0, "stdout": text[:12000], "truncated": len(text) > 12000}


def _worktree_parent(clone: Path, git_dir: Path) -> Path:
    """创建本地工作树父目录并加入该 clone 的 Git 排除列表。

    Args:
        clone: 已核验的专用 clone 根目录。
        git_dir: 该 clone 的 Git 管理目录。

    Returns:
        供任务工作树使用的本地目录。

    Raises:
        ValueError: 目标是路径别名或已纳入版本管理。
    """
    parent = clone / ".sa-worktrees"
    if parent.resolve() != parent or _git(clone, "ls-files", "--", ".sa-worktrees"):
        raise ValueError("专用 clone 的 .sa-worktrees 必须是未纳入版本管理的本地目录")
    parent.mkdir(exist_ok=True)
    exclude = git_dir / "info" / "exclude"
    exclude.parent.mkdir(exist_ok=True)
    with exclude.open("a+b") as file:
        file.seek(0)
        if b"/.sa-worktrees/" not in file.read().splitlines():
            file.write(b"\n/.sa-worktrees/\n")
    return parent


def _reserve_branch(repo: Repository, branch: str, base_ref: str, path: Path) -> str:
    """同时创建任务分支和基线引用，重启时优先复用已保留的基线。

    Args:
        repo: 提供专用 clone 和开发分支的仓库配置。
        branch: 当前任务的修复分支。
        base_ref: 保存原始基线提交的引用。
        path: 准备创建的任务工作树目录。

    Returns:
        供任务后续核对差异的基线提交。

    Raises:
        ValueError: 已有分支或目录归属不明、保留引用丢失或 Git 操作失败。
    """
    clone = repo.clone_path
    branch_ref = f"refs/heads/{branch}"
    base_sha = _git(clone, "rev-parse", "--verify", "--quiet", base_ref, missing_ok=True)
    current = _git(clone, "rev-parse", "--verify", "--quiet", branch_ref, missing_ok=True)
    if base_sha:
        if not current:
            raise ValueError(f"任务保留的修复分支 {branch} 已丢失，请核对该任务的原工作区")
        return base_sha
    if current or path.exists():
        raise ValueError(f"已有同名修复分支或目录，无法核对归属：{branch}")
    source = f"refs/heads/{repo.base_branch}"
    tracking = f"refs/remotes/origin/{repo.base_branch}"
    _git(
        clone,
        "fetch",
        "--no-tags",
        "--no-recurse-submodules",
        "--no-write-fetch-head",
        "--",
        repo.remote_url,
        f"+{source}:{tracking}",
    )
    base_sha = _git(clone, "rev-parse", "--verify", tracking + "^{commit}")
    _git(clone, "update-ref", "--stdin", input_text=f"create {base_ref} {base_sha}\ncreate {branch_ref} {base_sha}\n")
    return base_sha


def prepare_worktree(
    repo: Repository, task_id: str, issue: str, *, on_locked: Callable[[], None] | None = None
) -> Worktree:
    """在专用 clone 中创建或核验当前任务的工作树，调用前由任务服务核对权限。

    Args:
        repo: 本机已登记的仓库配置。
        task_id: 用于隔离同一工单不同任务的标识。
        issue: 用于生成分支名的工单编号。
        on_locked: 取得 clone 锁后执行的回调，用于再次检查准备条件。

    Returns:
        任务工作树路径、分支和基线提交。

    Raises:
        WorktreeLockBusy: 已有其他操作独占该 clone。
        ValueError: 仓库、分支或工作树归属不符，或 Git 准备失败。
    """
    clone = repo.clone_path.resolve()
    git_dir = clone / ".git"
    if not clone.is_dir() or not git_dir.is_dir() or git_dir.resolve() != git_dir:
        raise ValueError(f"{repo.id} 的 clone_path 需要指向独立的本地非 bare clone")
    if not task_id or not issue:
        raise ValueError("创建 worktree 需要明确的任务 ID 和事项 ID")

    # 同一任务在不同仓库使用同名分支，同一工单的不同任务通过任务摘要隔离。
    token = hashlib.sha256(task_id.encode("utf-8")).hexdigest()
    label = re.sub(r"[^a-zA-Z0-9]+", "-", str(issue)).strip("-")[:32] or "issue"
    name = f"bug-{label}-{token[:12]}"
    branch = f"sa/{name}"
    with _clone_lock(git_dir, blocking=False):
        if on_locked is not None:
            on_locked()
        if (
            Path(_git(clone, "rev-parse", "--show-toplevel")).resolve() != clone
            or Path(_git(clone, "rev-parse", "--absolute-git-dir")).resolve() != git_dir
        ):
            raise ValueError(f"{repo.id} 的 clone_path 未指向预期的专用 clone 根目录")
        _git(clone, "check-ref-format", f"refs/heads/{repo.base_branch}")
        origin = _git(clone, "remote", "get-url", "origin")
        if _remote_identity(origin, clone) != _remote_identity(repo.remote_url, clone):
            raise ValueError(f"{repo.id} 的 origin 与项目配置的远端身份不符")
        path = _worktree_parent(clone, git_dir) / name
        if path.resolve() != path:
            raise ValueError(f"{repo.id} 的任务目录不能链接到其他位置")
        base_sha = _reserve_branch(repo, branch, f"refs/sa/worktree-bases/{token}", path)
        if path.exists():
            root = _git(path, "rev-parse", "--show-toplevel")
            common = _git(path, "rev-parse", "--path-format=absolute", "--git-common-dir")
            linked_git_dir = Path(_git(path, "rev-parse", "--absolute-git-dir")).resolve()
            actual = _git(path, "symbolic-ref", "--quiet", "HEAD", missing_ok=True)
            if (
                Path(root).resolve() != path
                or Path(common).resolve() != git_dir
                or linked_git_dir.parent != git_dir / "worktrees"
                or actual != f"refs/heads/{branch}"
            ):
                raise ValueError(f"任务目录、仓库或分支归属不符：{branch}")
            lock = linked_git_dir / "locked"
            if lock.exists() and lock.read_bytes().strip() == b"initializing":
                raise ValueError("Git 正在初始化这个 worktree，若上一次准备已中断，请核对后重试")
        else:
            _git(clone, *_checkout_options(clone), "worktree", "add", "--", str(path), branch)
        return Worktree(path=path, branch=branch, base_sha=base_sha)
