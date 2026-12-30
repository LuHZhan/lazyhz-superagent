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
    return {
        "id": "task-" + name,
        "workerId": "worker-" + name,
        "assignmentId": "assignment-" + name,
        "runId": "run-" + name,
        "threadId": session,
    }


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

    def test_cached_worker_and_tools_reject_changed_type_config_or_disabled_binding(self) -> None:
        guard = Mock()
        self.workers.ensure_active = guard
        view = task() | {"workerTypeId": "claude", "workerConfigId": "first"}
        worker = self.workers.get(view)
        runtime, tools = self.created[0]
        for changed in (task(), view | {"workerTypeId": "other"}, view | {"workerConfigId": "new"}):
            with self.assertRaisesRegex(BackendError, "不匹配"):
                self.workers.get(changed)
            with self.assertRaisesRegex(BackendError, "不匹配"):
                worker.execute(changed, "continue", Mock())
        guard.side_effect = BackendError("已禁用")
        with self.assertRaisesRegex(BackendError, "禁用"):
            self.workers.get(view)
        with self.assertRaisesRegex(BackendError, "禁用"):
            worker.execute(view, "continue", Mock())
        with self.assertRaisesRegex(BackendError, "禁用"):
            tools.call(view, "read", {}, "call")
        runtime.run_turn.assert_not_called()
        self.host.call.assert_not_called()
        guard.side_effect = None
        self.assertIs(self.workers.get(view), worker)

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

    def test_permission_recovery_checks_configuration_but_exposes_only_task_identity(self) -> None:
        """权限调用复核原执行配置，后端只看到委派标识。"""
        view = task(session="execution") | {"workerTypeId": "claude", "workerConfigId": "original"}
        worker = self.workers.get(view)
        runtime = self.created[0][0]
        assignment = worker.identity.as_assignment()
        self.assertIs(worker, self.workers.get(assignment))
        self.assertNotIn("threadId", assignment)
        changed = assignment | {"workerConfigId": "changed"}
        with self.assertRaisesRegex(BackendError, "不匹配"):
            worker.interpret_permissions(changed, {}, Mock())
        with self.assertRaisesRegex(BackendError, "不匹配"):
            worker.read_permissions(changed, "session", "turn")
        runtime.interpret_permissions.assert_not_called()
        runtime.read_permissions.assert_not_called()

        worker.interpret_permissions(assignment, {}, Mock())
        worker.read_permissions(assignment, "session", "turn")
        expected = {key: view[key] for key in ("id", "workerId", "assignmentId")}
        self.assertEqual(runtime.interpret_permissions.call_args.args[0], expected)
        runtime.read_permissions.assert_called_once_with(expected, "session", "turn")

    def test_shutdown_attempts_all_runtimes_even_if_one_close_fails(self):
        self.workers.get(task())
        self.workers.get(task("b"))
        self.created[0][0].close.side_effect = RuntimeError("close failed")
        with self.assertRaisesRegex(RuntimeError, "close failed"):
            self.workers.close()
        self.created[1][0].close.assert_called_once()
        with self.assertRaisesRegex(BackendError, "已关闭"):
            self.workers.get(task("c"))

    def test_acp_available_when_codex_missing_but_cannot_share_codex_or_siwc_login(self) -> None:
        from sa.app import Application

        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        binary = root / "agent.exe"
        binary.touch()
        protected = root / "custom-codex"
        config = root / ".sa" / "workers.toml"
        config.parent.mkdir()
        entry = f'[types.other]\nname="Other"\nruntime="acp"\nisolation_verified=true\ncommand=\'{binary}\'\n'
        config.write_text(entry, encoding="utf-8")
        env = {"SA_CODEX_HOME": str(protected), "DEEPSEEK_API_KEY": "test"}
        with patch("sa.app.probe_acp") as probe, patch("sa.app.state_root", return_value=root / "app"):
            app = Application("live", root / "state", env, project_root=root)
            self.addCleanup(app.close)
            codex, other = app.snapshot()["workerTypes"]
            self.assertFalse(codex["available"])
            self.assertTrue(other["available"])
            for home in (protected / ".config", root / "app" / "auth-siwc", root / "state" / "worker"):
                config.write_text(entry + f"home='{home}'\n", encoding="utf-8")
                self.assertIn("重叠", app.reload_worker_types()["workerTypes"][1]["reason"])
            probe.assert_called_once()

    def test_application_factory_creates_distinct_codex_runtimes_lazily(self):
        from sa.app import Application

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            binary = root / "codex.exe"
            binary.touch()
            env = {
                "SA_CODEX_BIN": str(binary),
                "SA_CODEX_HOME": str(root / "home"),
                "SA_CODEX_AUTH_MODE": "cli",
                "SA_WORKSPACE_EXECUTION": "disabled",
                "DEEPSEEK_API_KEY": "test",
            }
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
