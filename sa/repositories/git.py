"""Prepare a linked worktree from the configured, pushed development branch."""

from __future__ import annotations

import errno
import hashlib
import os
import re
import subprocess
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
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


def _git(directory: Path, *args: str, input_text: str | None = None,
         missing_ok: bool = False) -> str:
    env = {key: os.environ[key] for key in (
        "PATH", "SystemRoot", "WINDIR", "COMSPEC", "HOME", "USERPROFILE", "APPDATA",
        "LOCALAPPDATA", "TMP", "TEMP", "TMPDIR", "SSH_AUTH_SOCK", "PROGRAMFILES",
        "PROGRAMFILES(X86)", "PROGRAMDATA"
    ) if key in os.environ}
    env.update(GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="Never",
               GIT_ALLOW_PROTOCOL="file:https:ssh", LC_ALL="C")
    command = ["git", "-C", str(directory), "-c", "core.hooksPath=/dev/null",
               "-c", "core.fsmonitor=false", "-c", "submodule.recurse=false",
               "-c", "gc.auto=0", "-c", "maintenance.auto=false", *args]
    try:
        # update-ref is a line protocol. Keep LF bytes on Windows as well.
        proc = subprocess.run(command, input=(input_text or "").encode("utf-8"),
                              capture_output=True, env=env, timeout=90)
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
    operation = next((arg for arg in args if arg in {
        "fetch", "worktree", "show-ref", "remote", "rev-parse", "check-ref-format",
        "config", "update-ref", "symbolic-ref", "ls-files"
    }), "git")
    raise ValueError(f"准备工作区时 git {operation} 失败（退出码 {proc.returncode}），"
                     "请核对专用 clone、远端开发分支和当前工作区状态")


def _remote_identity(location: str, directory: Path) -> str:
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
def _clone_lock(git_dir: Path, *, blocking: bool = True):
    # An OS lock is released if SA exits between reserving the branch and checking it out.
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
    keys = _git(clone, "config", "-z", "--name-only", "--get-regexp",
                r"^filter\..*\.(process|smudge|clean)$", missing_ok=True)
    filters = {key.rsplit(".", 1)[0] for key in keys.split("\0") if key}
    return [arg for name in sorted(filters)
            for setting in ("process=", "smudge=", "clean=", "required=true")
            for arg in ("-c", f"{name}.{setting}")]


def inspect_changes(path: Path, branch: str, action: str) -> dict:
    """Inspect only the bound checkout using a fixed, read-only Git command."""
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
    _git(clone, "fetch", "--no-tags", "--no-recurse-submodules", "--no-write-fetch-head",
         "--", repo.remote_url, f"+{source}:{tracking}")
    base_sha = _git(clone, "rev-parse", "--verify", tracking + "^{commit}")
    # Reserve the source SHA and the task branch together, including across process restarts.
    _git(clone, "update-ref", "--stdin",
         input_text=f"create {base_ref} {base_sha}\ncreate {branch_ref} {base_sha}\n")
    return base_sha


def prepare_worktree(repo: Repository, task_id: str, issue: str, *,
                     on_locked: Callable[[], None] | None = None) -> Worktree:
    """Create or verify this task's worktree. The caller must have checked task authorization."""
    clone = repo.clone_path.resolve()
    git_dir = clone / ".git"
    if not clone.is_dir() or not git_dir.is_dir() or git_dir.resolve() != git_dir:
        raise ValueError(f"{repo.id} 的 clone_path 需要指向独立的本地非 bare clone")
    if not task_id or not issue:
        raise ValueError("创建 worktree 需要明确的任务 ID 和事项 ID")

    # One task gets identical branch names in each repo and a separate name from other
    # tasks in the same BUG. External issue text never becomes a path or Git argument.
    token = hashlib.sha256(task_id.encode("utf-8")).hexdigest()
    label = re.sub(r"[^a-zA-Z0-9]+", "-", str(issue)).strip("-")[:32] or "issue"
    name = f"bug-{label}-{token[:12]}"
    branch = f"sa/{name}"
    with _clone_lock(git_dir, blocking=False):
        if on_locked is not None:
            on_locked()
        if (Path(_git(clone, "rev-parse", "--show-toplevel")).resolve() != clone
                or Path(_git(clone, "rev-parse", "--absolute-git-dir")).resolve() != git_dir):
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
            if (Path(root).resolve() != path or Path(common).resolve() != git_dir
                    or linked_git_dir.parent != git_dir / "worktrees"
                    or actual != f"refs/heads/{branch}"):
                raise ValueError(f"任务目录、仓库或分支归属不符：{branch}")
            lock = linked_git_dir / "locked"
            if lock.exists() and lock.read_bytes().strip() == b"initializing":
                raise ValueError("Git 正在初始化这个 worktree，若上一次准备已中断，请核对后重试")
        else:
            _git(clone, *_checkout_options(clone), "worktree", "add", "--", str(path), branch)
        return Worktree(path=path, branch=branch, base_sha=base_sha)
