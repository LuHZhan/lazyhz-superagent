"""Facade identity, per-Worker lifetime and host tool isolation."""

import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch

from sa.errors import BackendError
from sa.workers.runtime import WorkerOutput
from sa.workers.worker import Workers


def task(name="a", session=None):
    return {"id": "task-" + name, "workerId": "worker-" + name,
            "assignmentId": "assignment-" + name, "runId": "run-" + name, "threadId": session}


class WorkerTests(unittest.TestCase):
    def setUp(self):
        self.created = []
        self.host = Mock()
        self.host.definitions.return_value = [{"name": "read"}]
        def factory(identity, tools):
            runtime = Mock()
            runtime.run_turn.return_value = WorkerOutput("result", identity.worker_id)
            self.created.append((runtime, tools))
            return runtime
        self.workers = Workers(factory, self.host)
        self.addCleanup(self.workers.close)

    def test_distinct_runtimes_and_repeated_lookup_keeps_owner(self):
        a, b = self.workers.get(task()), self.workers.get(task("b"))
        self.assertIs(a, self.workers.get(task()))
        self.assertIsNot(self.created[0][0], self.created[1][0])
        a.close()
        self.created[0][0].close.assert_called_once()
        self.created[1][0].close.assert_not_called()
        self.assertEqual(b.execute(task("b"), "continue", Mock()).text, "worker-b")
        with self.assertRaisesRegex(BackendError, "已关闭"):
            a.execute(task(), "continue", Mock())

    def test_tools_cannot_cross_assignment_and_permissions_remain_live(self):
        self.workers.get(task())
        tools = self.created[0][1]
        with self.assertRaisesRegex(BackendError, "不匹配"):
            tools.call(task("b"), "read", {}, "call")
        self.host.call.assert_not_called()
        tools.call(task(), "read", {}, "call-1")
        self.host.call.side_effect = ValueError("授权已撤销")
        with self.assertRaisesRegex(ValueError, "撤销"):
            tools.call(task(), "read", {}, "call-2")
        changed = task() | {"assignmentId": "another"}
        with self.assertRaisesRegex(BackendError, "不匹配"):
            self.workers.get(changed)

    def test_runtime_factory_cannot_share_an_instance(self):
        runtime = Mock()
        workers = Workers(lambda identity, tools: runtime)
        self.addCleanup(workers.close)
        workers.get(task())
        with self.assertRaisesRegex(BackendError, "共享"):
            workers.get(task("b"))

    def test_resume_and_mismatched_session_never_accepted(self):
        view = task(session="session-a")
        worker = self.workers.get(view)
        runtime = self.created[0][0]
        def execute(snapshot, text, session, record):
            self.assertEqual(session, "session-a")
            record("wrong-session")
        runtime.run_turn.side_effect = execute
        saved = Mock()
        with self.assertRaisesRegex(BackendError, "不一致"):
            worker.execute(view, "continue", saved)
        saved.assert_not_called()
        with self.assertRaisesRegex(BackendError, "不一致"):
            worker.recover(view, "wrong", "turn")
        runtime.read_turn.assert_not_called()
        worker.recover(view, "session-a", "turn-a")
        runtime.read_turn.assert_called_once_with(view, "session-a", "turn-a")

    def test_concurrent_workers_are_independent_and_close_interrupts(self):
        a, b = self.workers.get(task()), self.workers.get(task("b"))
        started, stop = threading.Event(), threading.Event()
        def execute(*args):
            started.set()
            if not stop.wait(5):
                raise AssertionError("runtime was not closed")
            return WorkerOutput("result", "stopped")
        runtime = self.created[0][0]
        runtime.run_turn.side_effect = execute
        runtime.close.side_effect = stop.set
        with ThreadPoolExecutor() as pool:
            running = pool.submit(a.execute, task(), "work", Mock())
            try:
                self.assertTrue(started.wait(2))
                with self.assertRaisesRegex(BackendError, "进行中"):
                    a.execute(task(), "duplicate", Mock())
                b.execute(task("b"), "work", Mock())
            finally:
                a.close()
            running.result(timeout=2)

    def test_permissions_receive_only_identity_and_do_not_bind_execution_session(self):
        view = task(session="execution") | {"description": "untrusted", "permissions": []}
        worker = self.workers.get(view)
        runtime = self.created[0][0]
        def interpret(identity, context, record):
            self.assertEqual(set(identity), {"id", "workerId", "assignmentId"})
            record("permission", "permission-turn")
            return {"decisions": []}
        runtime.interpret_permissions.side_effect = interpret
        saved = Mock()
        worker.interpret_permissions(view, {"messages": []}, saved)
        saved.assert_called_once_with("permission", "permission-turn")
        worker.execute(view, "continue", Mock())
        self.assertEqual(runtime.run_turn.call_args.args[2], "execution")

    def test_shutdown_attempts_all_runtimes_even_if_one_close_fails(self):
        self.workers.get(task())
        self.workers.get(task("b"))
        self.created[0][0].close.side_effect = RuntimeError("close failed")
        with self.assertRaisesRegex(RuntimeError, "close failed"):
            self.workers.close()
        self.created[1][0].close.assert_called_once()
        with self.assertRaisesRegex(BackendError, "已关闭"):
            self.workers.get(task("c"))

    def test_application_factory_creates_distinct_codex_runtimes_lazily(self):
        from sa.app import Application
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            binary = root / "codex.exe"
            binary.touch()
            env = {"SA_CODEX_BIN": str(binary), "SA_CODEX_HOME": str(root / "home"),
                   "SA_CODEX_AUTH_MODE": "cli", "SA_WORKSPACE_EXECUTION": "disabled",
                   "DEEPSEEK_API_KEY": "test"}
            instances = []
            def create(*args, **kwargs):
                runtime = Mock()
                instances.append(runtime)
                return runtime
            with patch("sa.app.CodexWorkerRuntime", side_effect=create) as constructor:
                app = Application("live", root / "state", env, project_root=root)
                try:
                    constructor.assert_not_called()
                    a, b = app.workers.get(task()), app.workers.get(task("b"))
                    self.assertIs(a, app.workers.get(task()))
                    self.assertEqual(constructor.call_count, 2)
                    calls = constructor.call_args_list
                    self.assertEqual(calls[0].args[1], calls[1].args[1])
                    self.assertNotEqual(calls[0].args[2], calls[1].args[2])
                    a.close()
                    instances[0].close.assert_called_once()
                    instances[1].close.assert_not_called()
                    b.execute(task("b"), "continue", Mock())
                finally:
                    app.close()
                instances[0].close.assert_called_once()
                instances[1].close.assert_called_once()
