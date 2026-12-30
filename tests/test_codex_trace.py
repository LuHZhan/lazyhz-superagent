"""Observe the real stdio boundary without network, credentials or inference."""

import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from sa.workers.codex import CodexWorkerRuntime
from sa.workers.codex_protocol import AccessBlocked
from sa.workers.codex_session import StdioSession
from tests.test_codex_tools import PEER, Tools


class Observer:
    def __init__(self, broken=False):
        self.events = []
        self.broken = broken

    def emit(self, kind, **kwargs):
        if self.broken:
            raise RuntimeError("diagnostic storage failed")
        self.events.append({"kind": kind, **kwargs})


class ProtocolTraceTests(unittest.TestCase):
    def session(self, messages=(), *, observer=None, on_auth_error=None):
        process = Mock()
        process.stdin.drain = AsyncMock()
        process.stdout.readline = AsyncMock(side_effect=[json.dumps(item).encode() + b"\n" for item in messages])
        rpc = StdioSession(process, on_auth_error)
        rpc.trace_bind(observer or Observer(), {"id": "task-a", "runId": "run-1"}, "worker")
        return rpc

    def test_early_delta_is_observed_even_before_turn_start_response(self):
        rpc = self.session(
            [
                {
                    "method": "item/agentMessage/delta",
                    "params": {"threadId": "session-a", "turnId": "turn-a", "itemId": "item-1", "delta": "正在读取"},
                },
                {"id": 1, "result": {"turn": {"id": "turn-a"}}},
            ]
        )
        result = asyncio.run(rpc.rpc("turn/start", {"threadId": "session-a", "input": []}))
        self.assertEqual(result["turn"]["id"], "turn-a")
        event = rpc.trace.events[1]
        self.assertEqual(event["data"]["params"]["delta"], "正在读取")
        self.assertEqual(
            (event["task_id"], event["session_id"], event["turn_id"], event["item_id"]),
            ("task-a", "session-a", "turn-a", "item-1"),
        )
        self.assertEqual(rpc.trace.events[-1]["kind"], "turn.accepted")

    def test_authentication_rpc_and_unknown_notifications_are_not_recorded(self):
        rpc = self.session(
            [
                {"id": 1, "result": {"account": {"email": "private@example.test", "access_token": "secret"}}},
                {"method": "account/login/completed", "params": {"access_token": "secret"}},
            ]
        )
        asyncio.run(rpc.rpc("account/read", {"refreshToken": False}))
        asyncio.run(rpc.receive())
        asyncio.run(rpc.send({"id": 2, "method": "account/login/start", "params": {"token": "secret"}}))
        self.assertEqual(rpc.trace.events, [])

    def test_provider_error_is_classified_without_body_before_auth_stop(self):
        stopped = []
        rpc = self.session(
            [
                {
                    "method": "error",
                    "params": {
                        "threadId": "session-a",
                        "reason": "raw-secret",
                        "error": {
                            "httpStatusCode": 429,
                            "message": "private provider body",
                            "details": "bearer-secret",
                        },
                    },
                }
            ],
            on_auth_error=stopped.append,
        )
        with self.assertRaises(AccessBlocked):
            asyncio.run(rpc.receive())
        self.assertEqual(stopped, ["rate_limited"])
        self.assertEqual(rpc.trace.events[0]["data"]["params"]["error"], {"category": "rate_limited"})
        self.assertNotIn("private provider body", str(rpc.trace.events))
        self.assertNotIn("bearer-secret", str(rpc.trace.events))
        self.assertNotIn("raw-secret", str(rpc.trace.events))

    def test_tool_response_keeps_call_and_session_correlation(self):
        rpc = self.session(
            [
                {
                    "id": 700,
                    "method": "item/tool/call",
                    "params": {
                        "threadId": "session-a",
                        "turnId": "turn-a",
                        "callId": "call-a",
                        "tool": "workspace_read",
                        "arguments": {"path": "README.md"},
                    },
                }
            ]
        )
        asyncio.run(rpc.receive())
        asyncio.run(
            rpc.send(
                {
                    "id": 700,
                    "result": {"success": True, "contentItems": [{"type": "inputText", "text": "file contents"}]},
                }
            )
        )
        event = rpc.trace.events[-1]
        self.assertEqual(event["kind"], "tool.result")
        self.assertEqual(event["data"]["callId"], "call-a")
        self.assertEqual(event["session_id"], "session-a")

    def test_history_is_marked_as_history_instead_of_replayed_execution(self):
        rpc = self.session(
            [
                {
                    "id": 1,
                    "result": {
                        "thread": {
                            "id": "session-a",
                            "turns": [{"id": "old-turn", "items": [{"type": "agentMessage", "text": "past result"}]}],
                        }
                    },
                }
            ]
        )
        asyncio.run(rpc.rpc("thread/read", {"threadId": "session-a", "includeTurns": True}))
        self.assertEqual(rpc.trace.events[-1]["kind"], "session.history")
        self.assertNotIn("past result", str(rpc.trace.events))


class WorkerTraceTests(unittest.TestCase):
    def test_unsupported_diagnostics_do_not_stop_worker_and_are_visible_on_its_task(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            diagnostic = Mock()
            diagnostic.prepare.return_value = None
            diagnostic.status.return_value = {"reason": "unsupported_cli_version", "cliVersion": "0.167.0"}
            observer = Observer()
            observer.create_rollout = Mock(return_value=diagnostic)
            worker = CodexWorkerRuntime(
                sys.executable, root / "home", root / "work", Tools(), trace=observer, rollout_root=root / "trace"
            )
            try:
                peer = "import os\nassert 'CODEX_ROLLOUT_TRACE_ROOT' not in os.environ\n" + PEER
                command = [sys.executable, "-u", "-c", peer, "ok", str(root / "signal")]
                task = {"id": "task-a", "runId": "run-a", "issue": "123", "title": "BUG"}
                with patch.object(worker, "_argv", return_value=command):
                    self.assertEqual(worker.run_turn(task, "排查", None, lambda *args: None).kind, "result")
                events = [event for event in observer.events if event["kind"] == "diagnostic.status"]
                self.assertEqual(len(events), 1)
                self.assertEqual(events[0]["task_id"], "task-a")
                self.assertEqual(events[0]["data"]["reason"], "unsupported_cli_version")
                diagnostic.submit.assert_not_called()
            finally:
                worker.close()

    def test_diagnostic_factory_only_changes_child_environment_and_receives_bound_scope(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            capture = root / "capture"
            capture.mkdir()
            diagnostic = Mock()
            diagnostic.prepare.return_value = capture
            observer = Observer()
            observer.create_rollout = Mock(return_value=diagnostic)
            worker = CodexWorkerRuntime(
                sys.executable, root / "home", root / "work", Tools(), trace=observer, rollout_root=root / "trace"
            )
            try:
                before = os.environ.get("CODEX_ROLLOUT_TRACE_ROOT")
                peer = (
                    "import os\nassert os.environ.get('CODEX_ROLLOUT_TRACE_ROOT') == "
                    + repr(str(capture))
                    + "\n"
                    + PEER
                )
                command = [sys.executable, "-u", "-c", peer, "ok", str(root / "signal")]
                task = {"id": "task-a", "runId": "run-a", "issue": "123", "title": "BUG"}
                with patch.object(worker, "_argv", return_value=command):
                    self.assertEqual(worker.run_turn(task, "排查", None, lambda *args: None).kind, "result")
                self.assertEqual(os.environ.get("CODEX_ROLLOUT_TRACE_ROOT"), before)
                scope = diagnostic.submit.call_args.args[1]
                self.assertEqual(
                    (scope["task_id"], scope["session_id"], scope["turn_id"]), ("task-a", "tool-session", "tool-turn")
                )
                self.assertNotIn("ACCESS_TOKEN", diagnostic.prepare.call_args.args[0])
            finally:
                worker.close()

    def test_observer_failure_does_not_change_tools_or_worker_output(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            tools = Tools()
            task = {"id": "task-a", "issue": "123", "title": "BUG", "runId": "run-a"}
            for observer in (None, Observer(), Observer(broken=True)):
                worker = CodexWorkerRuntime(sys.executable, root / "home", root / "work", tools, trace=observer)
                try:
                    command = [sys.executable, "-u", "-c", PEER, "early", str(root / "signal")]
                    with patch.object(worker, "_argv", return_value=command):
                        output = worker.run_turn(task, "排查", None, lambda *args: None)
                    self.assertEqual(output.kind, "result")
                    self.assertTrue(json.loads(output.text)[0]["success"])
                    if observer is not None and not observer.broken:
                        self.assertTrue(any(row["kind"] == "tool.result" for row in observer.events))
                        self.assertTrue(all(row["task_id"] == "task-a" for row in observer.events))
                finally:
                    worker.close()
            self.assertEqual(len(tools.calls), 3)

    def test_global_rollout_environment_is_not_inherited(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            worker = CodexWorkerRuntime(sys.executable, root / "home", root / "work")
            try:
                with patch.dict(os.environ, {"CODEX_ROLLOUT_TRACE_ROOT": "private-desktop-path"}):
                    self.assertNotIn("CODEX_ROLLOUT_TRACE_ROOT", worker._process._environment())
                self.assertIsNone(worker._process.trace_rollout)
            finally:
                worker.close()

    def test_permission_interpreter_has_separate_scope(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            observer = Observer()
            worker = CodexWorkerRuntime(sys.executable, root / "home", root / "work", trace=observer)
            try:
                rpc = StdioSession(Mock())
                worker._trace_bind(rpc, {"id": "task-a", "runId": "permission-run"}, permission=True)
                rpc._trace_observe(
                    {
                        "method": "turn/started",
                        "params": {
                            "threadId": "permission-session",
                            "turn": {"id": "permission-turn", "status": "inProgress"},
                        },
                    },
                    outgoing=False,
                )
                self.assertEqual(observer.events[0]["component"], "permission_interpreter")
                self.assertEqual(observer.events[0]["session_id"], "permission-session")
                self.assertEqual(observer.events[0]["turn_id"], "permission-turn")
            finally:
                worker.close()
