"""Independent task repositories use remote baselines and preserve interrupted work."""

import hashlib
import json
import os
import subprocess
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from sa.repositories import Repository, RepositoryCatalog, prepare_clone
from sa.repositories import clones


def git(directory: Path, *args: str) -> str:
    # Keep external credential/config overrides out of temporary-repository tests.
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    result = subprocess.run(
        [
            "git",
            "-c",
            "user.name=SA Acceptance",
            "-c",
            "user.email=test@example.invalid",
            "-c",
            "commit.gpgSign=false",
            "-c",
            "core.hooksPath=/dev/null",
            "-C",
            str(directory),
            *args,
        ],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        timeout=30,
    )
    if result.returncode:
        raise AssertionError(f"git {args} failed in {directory}: {result.stderr}")
    return result.stdout.strip()


class IndependentClones(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.workspace = self.root / "workspaces"
        self.repositories = []
        self.bases = {}
        for name in ("web", "agent"):
            remote = self.root / f"{name}.git"
            seed = self.root / f"{name}-seed"
            git(self.root, "init", "--bare", "--initial-branch", "dev/personal", str(remote))
            git(self.root, "clone", str(remote), str(seed))
            (seed / "README.md").write_text(name, encoding="utf-8")
            git(seed, "add", "README.md")
            git(seed, "commit", "-m", "Initial project")
            git(seed, "push", "origin", "dev/personal")
            self.bases[name] = git(remote, "rev-parse", "dev/personal")
            git(seed, "commit", "--allow-empty", "-m", "Unpublished seed change")
            self.repositories.append(Repository(name, name, name, seed, str(remote), "dev/personal", True))

    def prepare(self, index=0, task="task-1"):
        return prepare_clone(self.repositories[index], task, "4624", self.workspace)

    def test_two_repositories_have_independent_metadata_and_remote_baselines(self):
        results = [self.prepare(index) for index in range(2)]
        self.assertEqual(results[0].branch, results[1].branch)
        self.assertNotEqual(results[0].path, results[1].path)
        for repo, result in zip(self.repositories, results):
            self.assertTrue(result.path.is_relative_to(self.workspace))
            self.assertFalse(result.path.is_relative_to(repo.clone_path))
            self.assertTrue((result.path / ".git").is_dir())
            self.assertFalse((result.path / ".git" / "objects" / "info" / "alternates").exists())
            self.assertEqual(
                Path(git(result.path, "rev-parse", "--path-format=absolute", "--git-common-dir")).resolve(),
                result.path / ".git",
            )
            self.assertEqual(git(result.path, "worktree", "list", "--porcelain").count("worktree "), 1)
            self.assertEqual(result.base_sha, self.bases[repo.id])
            self.assertEqual(git(result.path, "rev-parse", "HEAD"), result.base_sha)
            self.assertNotEqual(git(repo.clone_path, "rev-parse", "HEAD"), result.base_sha)
            self.assertEqual(git(result.path, "branch", "--show-current"), result.branch)
            for item in (result.path / ".git" / "objects").rglob("*"):
                if item.is_file():
                    self.assertEqual(item.stat().st_nlink, 1, item)

    def test_tasks_do_not_share_files_or_refs_and_restore_preserves_dirty_changes(self):
        first, second = self.prepare(), self.prepare(task="task-2")
        self.assertNotEqual(first.path, second.path)
        self.assertNotEqual(first.branch, second.branch)
        (first.path / "README.md").write_text("task-1 change", encoding="utf-8")
        git(first.path, "add", "README.md")
        git(first.path, "commit", "-m", "Task-1 repair")
        changed_head = git(first.path, "rev-parse", "HEAD")
        (first.path / "README.md").write_text("unfinished repair", encoding="utf-8")
        (first.path / "untracked.txt").write_text("keep", encoding="utf-8")
        # Upstream advancement must not reset an existing task during restoration.
        repo = self.repositories[0]
        git(repo.clone_path, "push", "origin", "dev/personal")
        restored = self.prepare()
        self.assertEqual(restored, first)
        self.assertEqual(git(first.path, "rev-parse", "HEAD"), changed_head)
        self.assertEqual((first.path / "README.md").read_text(), "unfinished repair")
        self.assertTrue((first.path / "untracked.txt").exists())
        self.assertEqual((second.path / "README.md").read_text(), "web")
        self.assertEqual(git(second.path, "rev-parse", "HEAD"), self.bases["web"])
        self.assertNotIn(first.branch, git(second.path, "branch", "--list"))
        self.assertNotIn(first.branch, git(repo.clone_path, "branch", "--list"))
        third = self.prepare(task="task-3")
        self.assertEqual(third.base_sha, git(Path(repo.remote_url), "rev-parse", "dev/personal"))

    def test_restore_after_checkout_before_ready_record_keeps_dirty_files(self):
        save = clones._save

        def interrupted_save(path, state):
            if state["status"] == "ready":
                raise OSError("simulated interruption after checkout")
            save(path, state)

        with patch.object(clones, "_save", side_effect=interrupted_save):
            with self.assertRaisesRegex(OSError, "simulated interruption"):
                self.prepare()
        repository = next(self.workspace.glob("*/*/repository"))
        (repository / "README.md").write_text("preserved after interruption", encoding="utf-8")
        restored = self.prepare()
        self.assertEqual(restored.path, repository)
        self.assertEqual((repository / "README.md").read_text(), "preserved after interruption")

    def test_origin_config_or_branch_changes_refuse_restore(self):
        result = self.prepare()
        changed = replace(self.repositories[0], base_branch="dev/other")
        with self.assertRaisesRegex(ValueError, "配置或任务归属已变更"):
            prepare_clone(changed, "task-1", "4624", self.workspace)
        git(result.path, "remote", "set-url", "origin", self.repositories[1].remote_url)
        with self.assertRaisesRegex(ValueError, "origin 已变更"):
            self.prepare()
        git(result.path, "remote", "set-url", "origin", self.repositories[0].remote_url)
        git(result.path, "switch", "-c", "manual-branch")
        with self.assertRaisesRegex(ValueError, "当前分支已变更"):
            self.prepare()

    def test_unknown_directory_is_preserved(self):
        task = hashlib.sha256(b"task-1").hexdigest()[:32]
        repo = hashlib.sha256(b"web").hexdigest()[:32]
        directory = self.workspace / task / repo
        directory.mkdir(parents=True)
        marker = directory / "personal.txt"
        marker.write_text("keep", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "没有可核对的归属记录"):
            self.prepare()
        self.assertEqual(marker.read_text(), "keep")

    def test_relative_seed_remote_is_resolved_before_creating_clone(self):
        repo = replace(self.repositories[0], remote_url="../web.git")
        git(repo.clone_path, "remote", "set-url", "origin", "../web.git")
        result = prepare_clone(repo, "task-1", "4624", self.workspace)
        self.assertEqual(result.base_sha, self.bases["web"])

    def test_host_hooks_and_checkout_filters_are_not_executed(self):
        seed = self.repositories[0].clone_path
        (seed / ".gitattributes").write_text("README.md filter=attack\n", encoding="utf-8")
        git(seed, "add", ".gitattributes")
        git(seed, "commit", "-m", "A repository may request an installed filter")
        git(seed, "push", "origin", "dev/personal")
        home = self.root / "isolated-home"
        home.mkdir()
        hook_dir = home / "hooks"
        hook_dir.mkdir()
        hook_marker = self.root / "hook-ran"
        filter_marker = self.root / "filter-ran"
        (hook_dir / "post-checkout").write_text(f"#!/bin/sh\ntouch '{hook_marker.as_posix()}'\n")
        git(home, "config", "--file", str(home / ".gitconfig"), "core.hooksPath", str(hook_dir))
        git(
            home,
            "config",
            "--file",
            str(home / ".gitconfig"),
            "filter.attack.smudge",
            f"touch '{filter_marker.as_posix()}'; cat",
        )
        previous_home = os.environ.get("HOME")
        try:
            os.environ["HOME"] = str(home)
            with self.assertRaisesRegex(ValueError, "外部 Git 过滤器"):
                self.prepare()
        finally:
            if previous_home is None:
                os.environ.pop("HOME", None)
            else:
                os.environ["HOME"] = previous_home
        self.assertFalse(filter_marker.exists())
        self.assertFalse(hook_marker.exists())


class RepositoryEnvironmentConfig(unittest.TestCase):
    def test_read_defaults_explicit_denial_and_environment(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            path = root / "repositories.toml"
            body = (
                "[projects.demo]\nauto_repair = ['web']\n{read}\n"
                "[projects.demo.repositories.web]\ndescription = 'front'\nrole = 'frontend'\n"
                f"clone_path = {json.dumps(str(root / 'seed'))}\n"
                "remote_url = 'https://example.invalid/repo.git'\nbase_branch = 'dev/me'\n"
                "environment = 'python-linux'\n"
            )
            path.write_text(body.replace("{read}", ""), encoding="utf-8")
            repo = RepositoryCatalog.load(path).for_project("demo")["web"]
            self.assertTrue(repo.auto_read)
            self.assertTrue(repo.auto_repair)
            self.assertEqual(repo.environment, "python-linux")
            path.write_text(body.replace("{read}", "auto_read = []"), encoding="utf-8")
            self.assertFalse(RepositoryCatalog.load(path).for_project("demo")["web"].auto_read)
            path.write_text(body.replace("{read}", "auto_read = ['missing']"), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "auto_read 只能"):
                RepositoryCatalog.load(path)
            path.write_text(
                body.replace("{read}", "").replace("repositories.web", "repositories.'../web'"), encoding="utf-8"
            )
            with self.assertRaises(ValueError):
                RepositoryCatalog.load(path)


if __name__ == "__main__":
    unittest.main()
