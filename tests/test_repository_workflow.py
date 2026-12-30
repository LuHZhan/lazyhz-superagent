"""Repository acceptance through the localhost API using two local Git remotes."""

import json
import os
import subprocess
import tempfile
import threading
import time
import unittest
from contextlib import contextmanager
from pathlib import Path

from sa.app import Application
from sa.web import Workbench
from tests.test_workbench import request


FRONT = "editor-web"
BACK = "novel-agent"
EVIDENCE = {FRONT: "编辑器需要显示生成进度", BACK: "生成接口遗漏完成事件"}


def git(directory, *args):
    result = subprocess.run(
        [
            "git",
            "-c",
            "user.name=SA Acceptance",
            "-c",
            "user.email=test@example.invalid",
            "-c",
            "commit.gpgSign=false",
            "-C",
            str(directory),
            *args,
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        timeout=30,
        env={key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_")},
    )
    if result.returncode:
        raise AssertionError(f"git {args} failed in {directory}: {result.stderr}")
    return result.stdout.strip()


@contextmanager
def workbench(root):
    app = Application("demo", root / "state", {}, project_root=root)
    try:
        with Workbench(app, 0) as server:
            app.start()
            thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.03})
            thread.start()
            try:
                yield server
            finally:
                server.shutdown()
                thread.join()
    finally:
        app.close()


class RepositoryWorkflow(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.clones = {}
        self.bases = {}
        self.remotes = {}
        for repo in (FRONT, BACK):
            remote = self.root / f"{repo}.git"
            clone = self.root / f"{repo}-bugs"
            branch = f"dev/{repo}"
            git(self.root, "init", "--bare", "--initial-branch", branch, str(remote))
            git(self.root, "clone", str(remote), str(clone))
            (clone / "README.md").write_text(repo, encoding="utf-8")
            git(clone, "add", "README.md")
            git(clone, "commit", "-m", "Initial project")
            git(clone, "push", "origin", branch)
            self.bases[repo] = git(remote, "rev-parse", branch)
            git(clone, "commit", "--allow-empty", "-m", "Unpublished local commit")
            self.clones[repo] = clone
            self.remotes[repo] = remote
        (self.root / ".sa").mkdir()

    def configure(self, allowed):
        lines = ["[projects.demo]", f"auto_repair = {json.dumps(allowed)}"]
        for repo, role in ((FRONT, "frontend"), (BACK, "backend")):
            lines.extend(
                [
                    "",
                    f"[projects.demo.repositories.{repo}]",
                    f'description = "{role}"',
                    f'role = "{role}"',
                    f"clone_path = {json.dumps(str(self.clones[repo]), ensure_ascii=False)}",
                    f"remote_url = {json.dumps(str(self.remotes[repo]), ensure_ascii=False)}",
                    f'base_branch = "dev/{repo}"',
                ]
            )
        (self.root / ".sa" / "repositories.toml").write_text("\n".join(lines), encoding="utf-8")

    def submit(self, server, issue, instruction="修这张 BUG"):
        status, result = request(
            server,
            "/api/demo",
            {
                "issue": issue,
                "eventId": f"event-{issue}",
                "title": "Editor 一直等待生成完成",
                "instruction": instruction,
                "description": "\n".join(f"repo:{repo} {evidence}" for repo, evidence in EVIDENCE.items()),
            },
        )
        self.assertEqual(status, 200, result)
        return result["taskId"]

    def wait(self, server, task_id, status):
        deadline = time.monotonic() + 20
        task = None
        while time.monotonic() < deadline:
            code, data = request(server, "/api/state")
            self.assertEqual(code, 200, data)
            task = next((t for t in data["tasks"] if t["id"] == task_id), None)
            if task and task["status"] in ("failed", "uncertain"):
                self.fail(f"任务异常结束：{task}")
            if task and task["status"] == status:
                return task
            time.sleep(0.03)
        self.fail(f"未达到 {status}：{task}")

    def assert_ready(self, task, repo):
        record = next(r for r in task["repositories"] if r["repoId"] == repo)
        self.assertEqual(record["status"], "ready")
        self.assertIn(EVIDENCE[repo], record["reason"])
        path = Path(record["worktreePath"])
        self.assertTrue(path.is_relative_to(self.clones[repo]))
        self.assertEqual(record["baseSha"], self.bases[repo])
        self.assertEqual(git(path, "rev-parse", "HEAD"), self.bases[repo])
        self.assertEqual(git(path, "branch", "--show-current"), record["branch"])
        self.assertEqual((path / "README.md").read_text(encoding="utf-8"), repo)
        return record

    def assert_pending(self, task):
        self.assert_ready(task, FRONT)
        self.assertEqual(task["questionKind"], "repository")
        record = next(r for r in task["repositories"] if r["repoId"] == BACK)
        self.assertEqual((record["status"], record["questionId"]), ("pending", task["questionId"]))
        self.assertIn(EVIDENCE[BACK], record["reason"])
        self.assertFalse(record.get("worktreePath"))
        return task["questionId"]

    def worktree_count(self, repo):
        return sum(
            line.startswith("worktree ")
            for line in git(self.clones[repo], "worktree", "list", "--porcelain").splitlines()
        )

    def decide(self, server, task_id, question, decision):
        return request(
            server, f"/api/tasks/{task_id}/repository-decision", {"questionId": question, "decision": decision}
        )

    def test_both_allowed_create_same_named_worktrees_and_keep_reasons_after_restart(self):
        self.configure([FRONT, BACK])
        with workbench(self.root) as server:
            task_id = self.submit(server, "101")
            task = self.wait(server, task_id, "completed")
            front = self.assert_ready(task, FRONT)
            back = self.assert_ready(task, BACK)
            self.assertEqual(front["branch"], back["branch"])
            self.assertIsNone(task["questionId"])
            self.assertEqual(self.submit(server, "101"), task_id)
        with workbench(self.root) as server:
            restored = self.wait(server, task_id, "completed")
            self.assertEqual(self.assert_ready(restored, FRONT), front)
            self.assertEqual(self.assert_ready(restored, BACK), back)
            self.assertEqual([self.worktree_count(repo) for repo in (FRONT, BACK)], [2, 2])

    def test_outside_project_list_asks_once_then_grants_only_for_this_task(self):
        self.configure([FRONT])
        with workbench(self.root) as server:
            task_id = self.submit(server, "102")
            pending = self.wait(server, task_id, "waiting")
            question = self.assert_pending(pending)
            self.assertEqual(self.worktree_count(BACK), 1)
            self.assertEqual(self.submit(server, "102"), task_id)
        with workbench(self.root) as server:
            restored = self.wait(server, task_id, "waiting")
            self.assertEqual(self.assert_pending(restored), question)
            self.assertEqual(restored["messages"], pending["messages"])
            self.assertEqual(self.decide(server, task_id, question, "approve")[0], 200)
            self.assertEqual(self.decide(server, task_id, question, "approve")[0], 200)
            self.assert_ready(self.wait(server, task_id, "completed"), BACK)
            next_id = self.submit(server, "103")
            self.assert_pending(self.wait(server, next_id, "waiting"))
            self.assertEqual(self.worktree_count(BACK), 2)

    def test_frontend_only_instruction_blocks_backend_even_if_project_allows_it(self):
        self.configure([FRONT, BACK])
        with workbench(self.root) as server:
            task_id = self.submit(server, "104", "修这张 BUG，只改前端")
            pending = self.wait(server, task_id, "waiting")
            question = self.assert_pending(pending)
            code, _ = request(server, f"/api/tasks/{task_id}/reply", {"questionId": question, "text": "好的"})
            self.assertGreaterEqual(code, 400)
            self.assertEqual(self.worktree_count(BACK), 1)
            self.assertEqual(self.decide(server, task_id, question, "deny")[0], 200)
            done = self.wait(server, task_id, "completed")
            backend = next(r for r in done["repositories"] if r["repoId"] == BACK)
            self.assertEqual(backend["status"], "denied")
            self.assertFalse(backend.get("worktreePath"))
            self.assertEqual(self.worktree_count(BACK), 1)
            self.assert_ready(done, FRONT)


if __name__ == "__main__":
    unittest.main()
