"""Business authorization and durable tool results without a model or Docker daemon."""

import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock

from sa.db.store import Store
from sa.repositories import Repository, RepositoryCatalog
from sa.routing.router import RoutingDecision
from sa.tasks.service import TaskService
from sa.tasks.workspace_tools import WorkspaceTools
from sa.workers.demo import DemoWorkerRuntime
from sa.workers.runtime import WorkerOutput, WorkerToolDeferred
from sa.workers.worker import Workers
from tests.test_repository_workflow import git
from tests.test_service import command


class WorkspaceToolValidationTest(unittest.TestCase):
    def test_exec_timeout_description_and_bounds(self):
        executor = Mock()
        tools = WorkspaceTools(Mock(), executor)
        task = {"id": "task", "runId": "run"}
        definition = next(tool for tool in tools.definitions(task) if tool["name"] == "workspace_exec")
        self.assertIn("单位为秒，允许 1–300，默认 60", definition["description"])
        for timeout in (0, 10000):
            with (
                self.subTest(timeout=timeout),
                self.assertRaisesRegex(
                    ValueError,
                    f"timeout.*实际值 {timeout} 秒.*允许范围 1–300 秒",
                ),
            ):
                tools.call(
                    task,
                    "workspace_exec",
                    {"repository_id": "web", "argv": ["rg", "-n", "Chapter Details", "."], "timeout": timeout},
                    "invalid-timeout",
                )
        executor.execute.assert_not_called()


class WorkspaceToolsTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.addCleanup(self.temp.cleanup)
        repos = {}
        for name, role in (("web", "frontend"), ("api", "backend")):
            remote, clone = self.root / f"{name}.git", self.root / name
            git(self.root, "init", "--bare", "--initial-branch=dev", str(remote))
            git(self.root, "clone", str(remote), str(clone))
            (clone / "app.txt").write_text("before", encoding="utf-8")
            git(clone, "add", ".")
            git(clone, "commit", "-m", "fixture")
            git(clone, "push", "origin", "dev")
            repos[name] = Repository(name, name, role, clone, str(remote), "dev", True, auto_read=True)
        self.store = Store(self.root / "state")
        self.addCleanup(self.store.close)
        self.router = Mock()
        self.router.route.return_value = RoutingDecision("new", None, "新任务")
        self.worker = Mock()
        permission_worker = DemoWorkerRuntime()
        self.worker.interpret_permissions.side_effect = permission_worker.interpret_permissions
        self.worker.read_permissions.side_effect = permission_worker.read_permissions
        self.service = TaskService(
            self.store,
            self.router,
            Workers(lambda identity, tools: Mock(wraps=self.worker)),
            RepositoryCatalog({"project": repos}),
        )
        self.service.workspaces.source_projects["coding:team/project"] = "project"
        self.service.workspaces.clone_root = self.root / "workspaces"
        self.executor = Mock()
        self.executor.read_file.return_value = {"text": "before"}
        self.executor.apply_patch.return_value = {"changed": True}
        self.executor.execute.return_value = {"status": "completed", "exitCode": 0, "stdout": "ok"}
        self.tools = WorkspaceTools(self.service.workspaces, self.executor)

    def accept(self, text="修这张 BUG"):
        self.service.accept(command(text=text))
        while self.service.route_next():
            pass

    def request(self, repo, access="write"):
        def respond(task, text, session, save):
            try:
                self.tools.call(
                    task,
                    "workspace_request",
                    {"repository_id": repo, "access": access, "reason": "需要检查相关逻辑"},
                    "request-" + repo + access,
                )
            except WorkerToolDeferred as deferred:
                return deferred.output
            return WorkerOutput("result", "已就绪")

        self.worker.run_turn.side_effect = respond
        run = self.service.claim(True)
        self.assertIsNotNone(run)
        self.service.execute(run)

    def prepare(self):
        run = self.service.claim(True)
        self.assertIsNotNone(run)
        self.assertEqual(run.event.source_instance, "sa:prepare")
        self.service.execute(run)
        task = self.store.tasks()[0]
        self.assertEqual(task["repositories"][-1]["status"], "ready", task)

    def claim_tools(self):
        """Direct tool tests still pass the same permission step as service.execute."""
        run = self.service.claim(True)
        self.assertIsNotNone(run)
        self.assertTrue(self.service.resolve_permissions(run))
        return run

    def test_two_authorized_repositories_are_independent_and_same_branch(self):
        self.accept()
        self.request("web")
        self.prepare()
        self.request("api")
        self.prepare()
        entries = self.store.tasks()[0]["repositories"]
        self.assertEqual(entries[0]["branch"], entries[1]["branch"])
        self.assertTrue(all(r["workspaceKind"] == "clone" for r in entries))
        self.assertTrue(all(Path(r["worktreePath"], ".git").is_dir() for r in entries))
        run = self.claim_tools()
        response = self.tools.call(
            run.task, "workspace_exec", {"repository_id": "web", "argv": ["python3", "-V"]}, "exec-1"
        )
        self.assertEqual(response["result"]["exitCode"], 0)
        self.assertEqual(self.executor.execute.call_args.kwargs["timeout"], 60)
        mounts = self.executor.execute.call_args.args[2]
        self.assertEqual({m.repository_id for m in mounts}, {"web", "api"})
        self.tools.call(run.task, "workspace_exec", {"repository_id": "web", "argv": ["python3", "-V"]}, "exec-1")
        self.assertEqual(self.executor.execute.call_count, 1)
        with self.assertRaisesRegex(ValueError, "不同操作"):
            self.tools.call(run.task, "workspace_exec", {"repository_id": "web", "argv": ["python3"]}, "exec-1")

    def test_read_then_write_upgrade_requires_one_question_under_frontend_scope(self):
        self.accept("只改前端")
        self.request("api", "read")
        self.prepare()
        run = self.claim_tools()
        self.tools.call(run.task, "workspace_read", {"repository_id": "api", "path": "app.txt"}, "read")
        with self.assertRaisesRegex(ValueError, "读取权限"):
            self.tools.call(
                run.task,
                "workspace_apply_patch",
                {"repository_id": "api", "path": "app.txt", "old_text": "before", "new_text": "after"},
                "patch",
            )
        # Return this test's current Turn to the queue, then exercise the normal deferred publish path.
        with self.store.transaction() as db:
            db.execute("UPDATE tasks SET status='queued',run_id=NULL")
            db.execute("UPDATE events SET state='ready' WHERE run_id=?", (run.id,))
        self.request("api", "write")
        task = self.store.tasks()[0]
        self.assertEqual(task["status"], "waiting")
        question = task["questionId"]
        with self.store.transaction() as db:
            self.service.workspaces.request(db, task["id"], "api", "相同申请", "write")
        self.assertEqual(self.store.tasks()[0]["questionId"], question)
        self.service.apply_repository_decision(task["id"], question, "deny")
        run = self.claim_tools()
        self.tools.call(run.task, "workspace_read", {"repository_id": "api", "path": "app.txt"}, "after-deny")
        result = self.tools.call(
            run.task, "workspace_request", {"repository_id": "api", "access": "write", "reason": "再申请"}, "again"
        )
        self.assertEqual(result["status"], "denied")
        self.assertEqual(len([m for m in self.store.tasks()[0]["messages"] if "是否允许" in m["text"]]), 1)

    def test_unknown_repo_stale_turn_and_host_path_are_rejected(self):
        self.accept()
        self.request("web")
        self.prepare()
        run = self.claim_tools()
        with self.assertRaisesRegex(ValueError, "未登记"):
            self.tools.call(
                run.task, "workspace_request", {"repository_id": "unknown", "access": "read", "reason": "x"}, "a"
            )
        result = self.tools.call(
            run.task, "workspace_exec", {"repository_id": "web", "argv": ["ls"], "cwd": "C:/Users"}, "b"
        )
        self.assertEqual(result["status"], "failed")
        self.executor.execute.assert_not_called()
        with self.assertRaisesRegex(ValueError, "Turn 已结束"):
            self.tools.call(run.task | {"runId": "another-run"}, "workspace_list", {}, "c")

    def test_pausing_task_stops_inflight_command_and_persists_result(self):
        self.accept()
        self.request("web")
        self.prepare()
        run = self.claim_tools()
        entered, stopped = threading.Event(), threading.Event()

        def execute(*args, **kwargs):
            entered.set()
            self.assertTrue(stopped.wait(5))
            return {"status": "cancelled", "exitCode": 137, "stdout": ""}

        self.executor.execute.side_effect = execute
        self.executor.stop_task.side_effect = lambda _: stopped.set()
        thread = threading.Thread(
            target=lambda: self.tools.call(
                run.task, "workspace_exec", {"repository_id": "web", "argv": ["sleep", "10"]}, "slow"
            )
        )
        thread.start()
        self.assertTrue(entered.wait(5))
        with self.store.transaction() as db:
            db.execute("UPDATE tasks SET status='paused',hold_reason='暂停'")
        thread.join(10)
        self.assertFalse(thread.is_alive())
        self.assertEqual(self.store.tasks()[0]["workspaceOperations"][0]["state"], "cancelled")

    def test_recovery_retains_uncertain_tool_without_reexecuting(self):
        self.accept()
        self.request("web")
        self.prepare()
        run = self.claim_tools()
        self.tools.call(run.task, "workspace_exec", {"repository_id": "web", "argv": ["python3", "-V"]}, "recover")
        with self.store.transaction() as db:
            db.execute("UPDATE workspace_operations SET state='running',result=NULL")
            db.execute("PRAGMA user_version=2")
        self.store.close()
        reopened = Store(self.root / "state")
        try:
            op = reopened.tasks()[0]["workspaceOperations"][0]
            self.assertEqual(op["state"], "uncertain")
        finally:
            reopened.close()

    def test_finished_turn_cannot_start_a_delayed_tool(self):
        self.accept()
        run = self.claim_tools()
        self.tools.finish_turn(run.task)
        self.tools.finish_turn(run.task)
        with self.assertRaisesRegex(ValueError, "Turn 已结束"):
            self.tools.call(run.task, "workspace_list", {}, "delayed")
        self.executor.execute.assert_not_called()

    def test_deferred_request_survives_disconnect_and_matches_native_turn(self):
        self.accept()
        run = self.claim_tools()
        with self.store.transaction() as db:
            db.execute("UPDATE tasks SET session_id='native'")
            db.execute("UPDATE events SET native_session='native',native_turn='turn-1' WHERE run_id=?", (run.id,))
        with self.assertRaises(WorkerToolDeferred):
            self.tools.call(
                run.task,
                "workspace_request",
                {"repository_id": "web", "access": "write", "reason": "需修复前端"},
                "deferred",
            )
        self.store.close()
        reopened = Store(self.root / "state")
        try:
            self.tools.store = reopened
            output = self.tools.recover_deferred(run.task, "native", "turn-1")
            self.assertEqual(output, WorkerOutput("repository_request", "需修复前端", "web", "write"))
            self.assertIsNone(self.tools.recover_deferred(run.task, "native", "other-turn"))
            self.assertEqual(reopened.tasks()[0]["status"], "uncertain")
            self.executor.execute.assert_not_called()
        finally:
            reopened.close()
