"""Prepare durable task clones with independent Git metadata and remote baselines."""

from __future__ import annotations

import hashlib
import json
import os
import re
import uuid
from pathlib import Path
from typing import Literal, TypedDict

from .catalog import Repository
from .git import Worktree, _checkout_options, _clone_lock, _git, _remote_identity


def _child(parent: Path, name: str) -> Path:
    path = parent / name
    if path.resolve() != path or path.is_symlink():
        raise ValueError("任务 clone 目录不能链接到其他位置")
    return path


class _CloneIdentity(TypedDict):
    """任务与仓库的固定归属，恢复时必须与当前配置完全一致。"""

    version: int
    task_id: str
    repository_id: str
    issue: str
    seed: str
    remote: str
    base_branch: str
    branch: str


class _CloneState(TypedDict):
    """挂载目录外的恢复记录，取得远端基线后才有 base_sha。"""

    identity: _CloneIdentity
    status: Literal["initializing", "cloned", "ready"]
    base_sha: str | None


def _save(path: Path, record: _CloneState) -> None:
    """以临时文件原子替换当前记录。

    Args:
        path: 归属记录路径。
        record: 准备完成的最新阶段及其基线。
    """
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    temporary.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
    os.replace(temporary, path)


def _independent_git(path: Path, repo_id: str) -> None:
    """验证任务 clone 独占 Git 管理目录和对象库，禁止共享工作树或外部对象引用。

    Args:
        path: 待复核的 clone 根目录。
        repo_id: 用于定位配置问题的仓库标识。

    Raises:
        ValueError: 路径并非独立 clone 或对象依赖其他仓库。
    """
    git_dir = path / ".git"
    if not path.is_dir() or not git_dir.is_dir() or git_dir.is_symlink() or git_dir.resolve() != git_dir:
        raise ValueError(f"{repo_id} 需要独立的非 bare clone，不能使用 linked worktree")
    if (
        Path(_git(path, "rev-parse", "--show-toplevel")).resolve() != path
        or Path(_git(path, "rev-parse", "--absolute-git-dir")).resolve() != git_dir
        or Path(_git(path, "rev-parse", "--path-format=absolute", "--git-common-dir")).resolve() != git_dir
    ):
        raise ValueError(f"{repo_id} 的 clone 或 Git 元数据归属不符")
    if (git_dir / "objects" / "info" / "alternates").exists():
        raise ValueError(f"{repo_id} 的任务 clone 不能依赖其他仓库的对象库")


def _load_or_create_state(manifest: Path, path: Path, identity: _CloneIdentity) -> _CloneState:
    """在仓库锁内核对归属，仅为空目录创建初始化记录。

    Args:
        manifest: 归属记录路径。
        path: 任务仓库目录。
        identity: 本次请求期望的任务和仓库配置。

    Returns:
        可以继续恢复的准备状态。

    Raises:
        ValueError: 记录无效、归属变更或已有目录缺少记录。
    """
    if not manifest.exists():
        if path.exists() or any(manifest.parent.iterdir()):
            raise ValueError("已有任务目录但没有可核对的归属记录，保留原内容")
        initial: _CloneState = {"identity": identity, "status": "initializing", "base_sha": None}
        _save(manifest, initial)
        return initial
    try:
        state = json.loads(manifest.read_text(encoding="utf-8"))
    except (ValueError, UnicodeError, OSError):
        raise ValueError("任务 clone 的归属记录无法读取，请核对原目录") from None
    if not isinstance(state, dict) or state.get("identity") != identity:
        raise ValueError("任务 clone 的仓库配置或任务归属已变更，请核对原目录")
    if state.get("status") not in ("initializing", "cloned", "ready"):
        raise ValueError("任务 clone 的准备状态无效")
    return state


def _clone_remote(path: Path, identity: _CloneIdentity) -> None:
    """从配置的远端获取基线，只把本地仓库用作对象缓存。

    Args:
        path: 待创建的独立仓库目录。
        identity: 已核对的远端、分支和本地缓存位置。

    Raises:
        ValueError: 空模板被修改或 Git 操作失败。
    """
    slot = path.parent
    template = _child(slot, "empty-template")
    template.mkdir(exist_ok=True)
    if any(template.iterdir()):
        raise ValueError("任务 clone 的空模板目录被改动")
    # 解除对象库依赖并避免硬链接，让任务 clone 不受缓存目录生命周期影响。
    _git(
        slot,
        "clone",
        "--no-checkout",
        "--no-tags",
        "--single-branch",
        "--no-hardlinks",
        "--reference",
        identity["seed"],
        "--dissociate",
        "--template=" + str(template),
        "--branch",
        identity["base_branch"],
        "--",
        identity["remote"],
        str(path),
    )


def _restore_checkout(path: Path, manifest: Path, state: _CloneState) -> Worktree:
    """在仓库锁内核对基线并检出任务分支，逐阶段更新 state 和磁盘记录。

    Args:
        path: 已核对归属的任务仓库。
        manifest: 恢复记录路径。
        state: 当前准备状态，首次取得基线和检出成功后原地更新。

    Returns:
        已核验任务分支和原始基线的工作区。

    Raises:
        ValueError: 基线或分支不符，或首次检出可能覆盖已有文件。
    """
    branch = state["identity"]["branch"]
    base_branch = state["identity"]["base_branch"]
    if state["status"] == "initializing":
        state["base_sha"] = _git(path, "rev-parse", "--verify", f"refs/remotes/origin/{base_branch}^{{commit}}")
        state["status"] = "cloned"
        _save(manifest, state)
    base = state.get("base_sha")
    if not isinstance(base, str) or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", base):
        raise ValueError("任务 clone 的原始基线 SHA 无效")
    if _git(path, "rev-parse", "--verify", base + "^{commit}") != base:
        raise ValueError("任务 clone 的原始基线对象无法核对")
    head = _git(path, "symbolic-ref", "--quiet", "HEAD", missing_ok=True)
    if state["status"] == "cloned" and head != f"refs/heads/{branch}":
        # 中断后可能已经存在用户改动，首次检出也不能覆盖它们。
        if any(item.name != ".git" for item in path.iterdir()):
            raise ValueError("初始化中的任务 clone 已有文件，保留内容并停止检出")
        _git(path, *_checkout_options(path), "checkout", "-b", branch, base)
        head = _git(path, "symbolic-ref", "--quiet", "HEAD", missing_ok=True)
    if head != f"refs/heads/{branch}":
        raise ValueError("任务 clone 的当前分支已变更，请核对原任务工作区")
    if state["status"] != "ready":
        state["status"] = "ready"
        _save(manifest, state)
    return Worktree(path=path, branch=branch, base_sha=base)


def prepare_clone(repo: Repository, task_id: str, issue: str, root: Path) -> Worktree:
    """创建或恢复已授权任务的独立 clone，保留原任务的分支和本地改动。

    Args:
        repo: 已由调用方核对访问权限的仓库。
        task_id: 工作区所属任务。
        issue: 用于任务分支命名的事项编号。
        root: 存放任务 clone 和归属记录的根目录。

    Returns:
        已准备好的任务工作区。

    Raises:
        ValueError: 归属、远端、基线或分支无法核对，或 Git 操作失败。
    """
    if not isinstance(task_id, str) or not task_id or not str(issue):
        raise ValueError("创建任务 clone 需要明确的任务 ID 和事项 ID")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", repo.id):
        raise ValueError("仓库 ID 无效")
    seed = repo.clone_path.resolve()
    _independent_git(seed, repo.id)
    expected_remote = _remote_identity(repo.remote_url, seed)
    if _remote_identity(_git(seed, "remote", "get-url", "origin"), seed) != expected_remote:
        raise ValueError(f"{repo.id} 的 origin 与项目配置的远端身份不符")
    _git(seed, "check-ref-format", f"refs/heads/{repo.base_branch}")
    # 与 prepare_worktree 保持相同命名，同一任务在各仓库使用同一分支名。
    token = hashlib.sha256(task_id.encode("utf-8")).hexdigest()
    label = re.sub(r"[^a-zA-Z0-9]+", "-", str(issue)).strip("-")[:32] or "issue"
    branch = f"sa/bug-{label}-{token[:12]}"
    root = Path(root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    task_root = _child(root, token[:32])
    task_root.mkdir(exist_ok=True)
    key = hashlib.sha256(repo.id.encode("utf-8")).hexdigest()[:32]
    locks = _child(task_root, "locks")
    locks.mkdir(exist_ok=True)
    lock = _child(locks, key)
    lock.mkdir(exist_ok=True)
    identity: _CloneIdentity = {
        "version": 1,
        "task_id": task_id,
        "repository_id": repo.id,
        "issue": str(issue),
        "seed": str(seed),
        "remote": expected_remote,
        "base_branch": repo.base_branch,
        "branch": branch,
    }
    with _clone_lock(lock):
        slot = _child(task_root, key)
        slot.mkdir(exist_ok=True)
        path = _child(slot, "repository")
        manifest = _child(slot, "manifest.json")
        state = _load_or_create_state(manifest, path, identity)
        if not path.exists():
            if state["status"] != "initializing":
                raise ValueError("任务 clone 已丢失，不能自动重建并丢弃原任务改动")
            _clone_remote(path, identity)

        _independent_git(path, repo.id)
        if _remote_identity(_git(path, "remote", "get-url", "origin"), path) != expected_remote:
            raise ValueError("任务 clone 的 origin 已变更，保留代码并停止自动复用")
        if (path / ".git" / "index.lock").exists():
            raise ValueError("任务 clone 的 Git 索引仍被锁定，请核对中断的 Git 操作")

        return _restore_checkout(path, manifest, state)
