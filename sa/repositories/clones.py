"""Prepare durable task clones with independent Git metadata and remote baselines."""

from __future__ import annotations

import hashlib
import json
import os
import re
import uuid
from pathlib import Path

from .catalog import Repository
from .git import Worktree, _checkout_options, _clone_lock, _git, _remote_identity


def _child(parent: Path, name: str) -> Path:
    path = parent / name
    if path.resolve() != path or path.is_symlink():
        raise ValueError("任务 clone 目录不能链接到其他位置")
    return path


def _save(path: Path, record: dict) -> None:
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    temporary.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
    os.replace(temporary, path)


def _independent_git(path: Path, repo_id: str) -> None:
    git_dir = path / ".git"
    if (not path.is_dir() or not git_dir.is_dir() or git_dir.is_symlink()
            or git_dir.resolve() != git_dir):
        raise ValueError(f"{repo_id} 需要独立的非 bare clone，不能使用 linked worktree")
    if (Path(_git(path, "rev-parse", "--show-toplevel")).resolve() != path
            or Path(_git(path, "rev-parse", "--absolute-git-dir")).resolve() != git_dir
            or Path(_git(path, "rev-parse", "--path-format=absolute", "--git-common-dir")).resolve() != git_dir):
        raise ValueError(f"{repo_id} 的 clone 或 Git 元数据归属不符")
    if (git_dir / "objects" / "info" / "alternates").exists():
        raise ValueError(f"{repo_id} 的任务 clone 不能依赖其他仓库的对象库")


def prepare_clone(repo: Repository, task_id: str, issue: str, root: Path) -> Worktree:
    """Create/restore one task's clone; task authorization is checked by the caller.

    A manifest outside the mounted repository records ownership and the original SHA.
    Existing worktrees and their branches are never migrated or overwritten here.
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
    # Match prepare_worktree's branch naming: one Task uses the same name in every repo.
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
    identity = {
        "version": 1, "task_id": task_id, "repository_id": repo.id, "issue": str(issue),
        "seed": str(seed), "remote": expected_remote, "base_branch": repo.base_branch,
        "branch": branch,
    }
    with _clone_lock(lock):
        slot = _child(task_root, key)
        slot.mkdir(exist_ok=True)
        path = _child(slot, "repository")
        manifest = _child(slot, "manifest.json")
        if manifest.exists():
            try:
                state = json.loads(manifest.read_text(encoding="utf-8"))
            except (ValueError, UnicodeError, OSError):
                raise ValueError("任务 clone 的归属记录无法读取，请核对原目录") from None
            if not isinstance(state, dict) or state.get("identity") != identity:
                raise ValueError("任务 clone 的仓库配置或任务归属已变更，请核对原目录")
            if state.get("status") not in ("initializing", "cloned", "ready"):
                raise ValueError("任务 clone 的准备状态无效")
        else:
            if path.exists() or any(slot.iterdir()):
                raise ValueError("已有任务目录但没有可核对的归属记录，保留原内容")
            state = {"identity": identity, "status": "initializing", "base_sha": None}
            _save(manifest, state)

        if not path.exists():
            if state["status"] != "initializing":
                raise ValueError("任务 clone 已丢失，不能自动重建并丢弃原任务改动")
            template = _child(slot, "empty-template")
            template.mkdir(exist_ok=True)
            if any(template.iterdir()):
                raise ValueError("任务 clone 的空模板目录被改动")
            # Clone the configured remote branch. The trusted seed is only an object cache.
            # --dissociate and --no-hardlinks keep the final object database independent.
            _git(slot, "clone", "--no-checkout", "--no-tags", "--single-branch",
                 "--no-hardlinks", "--reference", str(seed), "--dissociate",
                 "--template=" + str(template), "--branch", repo.base_branch,
                 "--", expected_remote, str(path))

        _independent_git(path, repo.id)
        if _remote_identity(_git(path, "remote", "get-url", "origin"), path) != expected_remote:
            raise ValueError("任务 clone 的 origin 已变更，保留代码并停止自动复用")
        if (path / ".git" / "index.lock").exists():
            raise ValueError("任务 clone 的 Git 索引仍被锁定，请核对中断的 Git 操作")

        if state["status"] == "initializing":
            state["base_sha"] = _git(path, "rev-parse", "--verify",
                                     f"refs/remotes/origin/{repo.base_branch}^{{commit}}")
            state["status"] = "cloned"
            _save(manifest, state)
        base = state.get("base_sha")
        if not isinstance(base, str) or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", base):
            raise ValueError("任务 clone 的原始基线 SHA 无效")
        if _git(path, "rev-parse", "--verify", base + "^{commit}") != base:
            raise ValueError("任务 clone 的原始基线对象无法核对")
        head = _git(path, "symbolic-ref", "--quiet", "HEAD", missing_ok=True)
        if state["status"] == "cloned" and head != f"refs/heads/{branch}":
            # Initial checkout must never overwrite pre-existing user files.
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
