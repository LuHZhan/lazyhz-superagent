"""Opt-in acceptance against a real Linux Docker engine; never calls an LLM."""

import os
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

from sa.execution.docker import DockerExecutor, WorkspaceMount
from sa.execution.environments import Environment, EnvironmentCatalog
from sa.repositories import prepare_worktree
from sa.web import Workbench
from sa.workers.runtime import WorkerOutput
from tests import test_permission_workflow as permission_fixtures
from tests import test_workspace_tools as fixtures
from tests.test_repository_workflow import git
from tests.test_service import command
from tests.test_workbench import request


@unittest.skipUnless(os.environ.get("SA_DOCKER_TESTS") == "1", "设置 SA_DOCKER_TESTS=1 才启动真实 Docker 验收")
class DockerAcceptance(unittest.TestCase):
    def test_linked_worktree_isolated_git_marker_and_task_files(self):
        fixture = fixtures.WorkspaceToolsTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        executor = DockerExecutor(
            fixture.root / "containers",
            EnvironmentCatalog(
                {
                    "default": Environment("default", "python:3.13-slim"),
                }
            ),
        )
        self.addCleanup(executor.close)
        fixture.tools.executor = executor
        fixture.tools.worktree_enabled = True
        seed = fixture.root / "web"
        baseline = git(seed, "rev-parse", "origin/dev")
        git(seed, "commit", "--allow-empty", "-m", "unpublished")
        original = git(seed, "rev-parse", "HEAD")
        task_id = fixture.service.accept(replace(command(text="修这张 BUG"), workspace_kind="worktree"))
        fixture.service.route_next()
        fixture.request("web", "read")
        fixture.prepare()
        (task,) = fixture.store.tasks()
        (workspace,) = task["repositories"]
        self.assertEqual((workspace["workspaceKind"], workspace["baseSha"]), ("worktree", baseline))
        path = Path(workspace["worktreePath"])
        marker = (path / ".git").read_bytes()
        with fixture.store.transaction() as db:
            row = db.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
            repo = fixture.service.workspaces._repositories(row)["web"]
            mounts = fixture.tools._mounts(db, row, "default")
        cwd = "/workspace/web"
        readonly = executor.execute(
            task_id,
            "default",
            mounts,
            [
                "python3",
                "-c",
                "from pathlib import Path; Path('app.txt').write_text('bad')",
            ],
            cwd=cwd,
        )
        self.assertNotEqual(readonly["exitCode"], 0)
        fixture.request("web", "write")
        fixture.prepare()
        run = fixture.claim_tools()
        with fixture.store.transaction() as db:
            row = db.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
            mounts = fixture.tools._mounts(db, row, "default")
        self.assertEqual(mounts[0].access, "write")
        second = prepare_worktree(repo, "test-worktree-b", "other")
        verify_a = """from pathlib import Path
dotgit = Path('.git')
assert dotgit.read_bytes() == b''
for name in ('.GIT', '.Git', '.git::$DATA'):
    alias = Path(name)
    if alias.exists():
        assert alias.read_bytes() == b'', name
        try: alias.write_text('bad')
        except OSError: pass
        else: raise AssertionError('Git marker alias was writable: ' + name)
for action in (lambda: dotgit.write_text('bad'), dotgit.unlink, lambda: dotgit.rename('moved')):
    try: action()
    except OSError: continue
    raise AssertionError('Git marker was changed')
Path('app.txt').write_text('task A')
"""
        with ThreadPoolExecutor(max_workers=2) as pool:
            a = pool.submit(executor.execute, task_id, "default", mounts, ["python3", "-c", verify_a], cwd=cwd)
            b = pool.submit(
                executor.execute,
                "test-worktree-b",
                "default",
                [
                    fixture.tools._mount(repo, second.path, "write", "worktree", second.branch),
                ],
                ["python3", "-c", "from pathlib import Path; assert Path('app.txt').read_text() == 'before'"],
                cwd=cwd,
            )
            for result in (a.result(), b.result()):
                self.assertEqual(result["exitCode"], 0, result)
        self.assertEqual((path / ".git").read_bytes(), marker)
        self.assertEqual((path / "app.txt").read_text(), "task A")
        self.assertEqual((second.path / "app.txt").read_text(), "before")
        self.assertEqual((seed / "app.txt").read_text(), "before")
        self.assertEqual(git(seed, "rev-parse", "HEAD"), original)
        self.assertEqual(git(seed, "branch", "--show-current"), "dev")
        status = fixture.tools.call(
            run.task, "workspace_git", {"repository_id": "web", "action": "status"}, "git-status"
        )
        self.assertEqual(status["status"], "completed", status)
        self.assertIn(" M app.txt", status["result"]["stdout"])
        restored = prepare_worktree(repo, task_id, str(task["issue"]))
        self.assertEqual((restored.path, restored.base_sha), (path, baseline))

    def test_independent_read_write_denial_and_approval_resume(self):
        # Model interpretation is explicit fixture data; all repository files,
        # permission checks, Docker mounts and commands below are real.
        fixture = permission_fixtures.PermissionWorkflow()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        executor = DockerExecutor(
            fixture.root / "containers", EnvironmentCatalog({"default": Environment("default", "python:3.13-slim")})
        )
        self.addCleanup(executor.close)
        fixture.executor = executor
        fixture.tools.executor = executor
        fixture.ready_both()
        before = fixture.service.list_tasks()[0]
        fixture.later("前端已有修改保持不动")
        run = fixture.claim_tools()
        read = fixture.tools.call(run.task, "workspace_read", {"repository_id": "web", "path": "app.txt"}, "read")
        self.assertEqual(read["result"]["text"], "before")
        with self.assertRaisesRegex(ValueError, "读取权限"):
            fixture.tools.call(
                run.task,
                "workspace_apply_patch",
                {"repository_id": "web", "path": "app.txt", "old_text": "before", "new_text": "bad"},
                "patch",
            )
        probe = "from pathlib import Path\nassert Path('app.txt').read_text()=='before'\ntry:\n Path('bad').write_text('x')\nexcept OSError:\n print('READ_OK_WRITE_DENIED')\nelse:\n raise AssertionError('write allowed')"
        result = fixture.tools.call(
            run.task, "workspace_exec", {"repository_id": "web", "argv": ["python3", "-c", probe]}, "ro"
        )
        self.assertEqual(result["result"]["exitCode"], 0, result)
        self.assertIn("READ_OK_WRITE_DENIED", result["result"]["stdout"])
        fixture.service.execute(run)
        fixture.later("禁止读取后端")
        run = fixture.claim_tools()
        with self.assertRaisesRegex(ValueError, "有效权限"):
            fixture.tools.call(run.task, "workspace_read", {"repository_id": "api", "path": "app.txt"}, "denied")
        result = fixture.tools.call(
            run.task,
            "workspace_exec",
            {
                "repository_id": "web",
                "argv": [
                    "python3",
                    "-c",
                    "from pathlib import Path; assert not Path('/workspace/api').exists(); print('API_NOT_MOUNTED')",
                ],
            },
            "none",
        )
        self.assertEqual(result["result"]["exitCode"], 0, result)
        fixture.service.execute(run)
        fixture.later("申请修改后端，等待我批准")
        fixture.request("api", "write")
        waiting = fixture.service.list_tasks()[0]
        self.assertEqual(waiting["status"], "waiting")
        question = waiting["questionId"]
        fixture.reopen()
        fixture.service.apply_repository_decision(waiting["id"], question, "approve")
        fixture.prepare()
        run = fixture.claim_tools()
        result = fixture.tools.call(
            run.task,
            "workspace_apply_patch",
            {"repository_id": "api", "path": "app.txt", "old_text": "before", "new_text": "after"},
            "approved",
        )
        self.assertTrue(result["result"]["changed"])
        result = fixture.tools.call(
            run.task,
            "workspace_exec",
            {
                "repository_id": "api",
                "argv": [
                    "python3",
                    "-c",
                    "from pathlib import Path; assert Path('app.txt').read_text()=='after'; assert Path('/workspace/web/app.txt').read_text()=='before'; print('RESUMED')",
                ],
            },
            "verify",
        )
        self.assertEqual(result["result"]["exitCode"], 0, result)
        fixture.worker.run_turn.side_effect = fixture.finish_worker
        fixture.service.execute(run)
        after = fixture.service.list_tasks()[0]
        for key in ("id", "workerId", "assignmentId", "threadId"):
            self.assertEqual(after[key], before[key])
        self.assertEqual(fixture.effects("web"), {"read": "allow", "write": "deny"})
        self.assertEqual(fixture.effects("api"), {"read": "allow", "write": "allow"})
        self.assertEqual(len([m for m in after["messages"] if "是否允许" in m["text"]]), 1)
        self.assertEqual(Path(fixture.root, "web", "app.txt").read_text(), "before")
        self.assertEqual(Path(fixture.root, "api", "app.txt").read_text(), "before")

    def test_workspace_to_actual_output_and_isolation(self):
        fixture = fixtures.WorkspaceToolsTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        catalog = EnvironmentCatalog({"default": Environment("default", "python:3.13-slim")})
        executor = DockerExecutor(fixture.root / "containers", catalog)
        self.addCleanup(executor.close)
        fixture.executor = executor
        fixture.tools.executor = executor
        fixture.accept()
        fixture.request("web", "write")
        fixture.prepare()
        fixture.request("api", "read")
        fixture.prepare()
        run = fixture.service.claim(True)
        tools = fixture.tools

        def call(name, args, call_id):
            result = tools.call(run.task, name, args, call_id)
            self.assertEqual(result["status"], "completed", result)
            return result["result"]

        self.assertEqual(call("workspace_read", {"repository_id": "web", "path": "app.txt"}, "read")["text"], "before")
        call(
            "workspace_apply_patch",
            {"repository_id": "web", "path": "app.txt", "old_text": "before", "new_text": "after"},
            "patch",
        )
        check = """import os, pathlib, socket, subprocess
assert os.getuid() != 0
assert pathlib.Path('/workspace/web/app.txt').read_text() == 'after'
assert pathlib.Path('/workspace/api/app.txt').read_text() == 'before'
assert not pathlib.Path('/var/run/docker.sock').exists()
assert not pathlib.Path('/workspace/sa/.env.local').exists()
assert not pathlib.Path('/workspace/task-b/secret').exists()
for target in ['/workspace/api/forbidden', '/etc/sa-forbidden']:
    try: pathlib.Path(target).write_text('x')
    except OSError: pass
    else: raise AssertionError('write escaped: '+target)
s=socket.socket(); s.settimeout(1)
try: s.connect(('1.1.1.1', 443))
except OSError: pass
else: raise AssertionError('network escaped')
print('verified: source change, readonly dependency, nonroot, readonly rootfs, no external network, no socket or other task')
"""
        result = call("workspace_exec", {"repository_id": "web", "argv": ["python3", "-c", check]}, "check")
        self.assertEqual(result["exitCode"], 0, result)
        self.assertIn("verified:", result["stdout"])
        container_a = result["containerId"]
        # An independent Task mounts its own source under the same container path.
        separate = fixture.root / "task-b"
        separate.mkdir()
        (separate / "secret").write_text("private-task-b")
        bmounts = [WorkspaceMount("web", separate, "write")]
        b = executor.execute(
            "task-b",
            "default",
            bmounts,
            [
                "python3",
                "-c",
                "from pathlib import Path; assert not Path('/workspace/web/app.txt').exists(); print(Path('secret').read_text())",
            ],
            cwd="/workspace/web",
        )
        self.assertEqual(b["exitCode"], 0, b)
        self.assertNotEqual(container_a, b["containerId"])
        # Path traversal, symlink escape, and readonly patch all fail in actual helper/container execution.
        with fixture.store.transaction() as db:
            row = db.execute("SELECT * FROM tasks WHERE id=?", (run.task["id"],)).fetchone()
            mounts = tools._mounts(db, row, "default")
        with self.assertRaises(ValueError):
            executor.read_file(run.task["id"], "default", mounts, "web", "../api/app.txt")
        executor.execute(
            run.task["id"],
            "default",
            mounts,
            ["python3", "-c", "import os; os.symlink('/etc/passwd', 'outside')"],
            cwd="/workspace/web",
        )
        with self.assertRaises(ValueError):
            executor.read_file(run.task["id"], "default", mounts, "web", "outside")
        with self.assertRaises(ValueError):
            executor.apply_patch(run.task["id"], "default", mounts, "api", "app.txt", "before", "evil")
        # Kill the actual container, including a child process that would otherwise write later.
        sleepy = "import subprocess,time; subprocess.Popen(['python3','-c',\"import time,pathlib; time.sleep(3); pathlib.Path('late').write_text('escaped')\"]); time.sleep(10)"
        timed = tools.call(
            run.task,
            "workspace_exec",
            {"repository_id": "web", "argv": ["python3", "-c", sleepy], "timeout": 1},
            "timeout",
        )
        self.assertEqual(timed["status"], "timed_out", timed)
        web = next(r for r in fixture.store.tasks()[0]["repositories"] if r["repoId"] == "web")
        time.sleep(3.2)
        self.assertFalse(Path(web["worktreePath"], "late").exists())
        self.assertEqual(Path(web["worktreePath"], "app.txt").read_text(), "after")
        # Executor restart rechecks a retained instance and source changes survive container replacement.
        restarted = DockerExecutor(fixture.root / "containers", catalog)
        self.addCleanup(restarted.close)
        reused = restarted.execute(
            "task-b", "default", bmounts, ["python3", "-c", "print('restored')"], cwd="/workspace/web"
        )
        self.assertEqual(reused["containerId"], b["containerId"])
        downgraded = restarted.execute(
            "task-b",
            "default",
            [WorkspaceMount("web", separate, "read")],
            ["python3", "-c", "from pathlib import Path; Path('no').write_text('x')"],
            cwd="/workspace/web",
        )
        self.assertNotEqual(downgraded["containerId"], b["containerId"])
        self.assertNotEqual(downgraded["exitCode"], 0)
        operations = fixture.store.tasks()[0]["workspaceOperations"]
        self.assertTrue(any(o["state"] == "timed_out" for o in operations))
        self.assertTrue(any(o["result"] and o["result"].get("exitCode") == 0 for o in operations))
        fixture.worker.run_turn.side_effect = lambda *args: WorkerOutput(
            "result", "前端文件已修改；容器验证退出码为 0。超时测试已终止子进程，改动保留；未推送或创建 MR。"
        )
        fixture.service.execute(run)
        tools.finish_turn(run.task)
        app = SimpleNamespace(snapshot=lambda: {"tasks": fixture.store.tasks()}, mode="demo")
        with Workbench(app, 0) as server:
            thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
            thread.start()
            try:
                code, data = request(server, "/api/state")
                self.assertEqual(code, 200)
                delivered = data["tasks"][0]
                self.assertEqual(delivered["status"], "completed")
                self.assertIn("退出码为 0", delivered["messages"][-1]["text"])
                self.assertTrue(delivered["workspaceOperations"])
            finally:
                server.shutdown()
                thread.join()
