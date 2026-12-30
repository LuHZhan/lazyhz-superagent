"""Pinned native fixtures; no real CLI login, requests or user's trace files."""

import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from sa_trace.rollout import TraceRolloutDiagnostics


class Observer:
    def __init__(self):
        self.events = []

    def emit(self, kind, **kwargs):
        self.events.append({"kind": kind, **kwargs})


class RolloutTraceTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.observer = Observer()
        self.diagnostics = TraceRolloutDiagnostics(self.root / "trace", "codex.exe", self.observer)
        self.addCleanup(self.diagnostics.close)
        self.scope = {
            "task_id": "task-a",
            "run_id": "run-a",
            "component": "worker",
            "session_id": "session-a",
            "turn_id": "turn-a",
        }

    def prepare(self, version="codex-cli 0.166.0"):
        result = subprocess.CompletedProcess([], 0, stdout=version.encode())
        with patch("sa_trace.rollout.subprocess.run", return_value=result):
            return self.diagnostics.prepare({"PATH": "test", "ACCESS_TOKEN": "not-inherited"})

    def bundle(self, capture, *, schema=2, session="session-a", request=None):
        bundle = capture / "session-bundle"
        payloads = bundle / "payloads"
        payloads.mkdir(parents=True)
        (bundle / "manifest.json").write_text(
            json.dumps(
                {
                    "schema_version": schema,
                    "trace_id": "trace-a",
                    "rollout_id": "rollout-a",
                    "root_thread_id": session,
                    "started_at_unix_ms": 1000,
                    "raw_event_log": "trace.jsonl",
                    "payloads_dir": "payloads",
                }
            ),
            encoding="utf-8",
        )
        request = request or {
            "model": "test-model",
            "instructions": "system instructions",
            "input": [{"role": "user", "content": [{"type": "input_text", "text": "inspect this"}]}],
            "tools": [{"type": "function", "name": "workspace_read"}],
            "headers": {"Authorization": "not-exported"},
            "unknown_internal": "not-exported",
        }
        response = {
            "response_id": "response-a",
            "token_usage": {"input_tokens": 120, "output_tokens": 8},
            "output_items": [{"type": "message", "content": [{"type": "output_text", "text": "done"}]}],
        }
        (payloads / "1.json").write_text(json.dumps(request), encoding="utf-8")
        (payloads / "2.json").write_text(json.dumps(response), encoding="utf-8")
        base = {
            "schema_version": 2,
            "rollout_id": "rollout-a",
            "thread_id": session,
            "codex_turn_id": "turn-a",
            "wall_time_unix_ms": 1000,
        }
        events = [
            base
            | {
                "seq": 1,
                "payload": {
                    "type": "inference_started",
                    "inference_call_id": "infer-a",
                    "thread_id": session,
                    "codex_turn_id": "turn-a",
                    "model": "test-model",
                    "provider_name": "test",
                    "request_payload": {
                        "raw_payload_id": "raw_payload:1",
                        "kind": {"type": "inference_request"},
                        "path": "payloads/1.json",
                    },
                },
            },
            base
            | {
                "seq": 2,
                "payload": {
                    "type": "inference_completed",
                    "inference_call_id": "infer-a",
                    "response_id": "response-a",
                    "response_payload": {
                        "raw_payload_id": "raw_payload:2",
                        "kind": {"type": "inference_response"},
                        "path": "payloads/2.json",
                    },
                },
            },
        ]
        self.write_events(bundle, events)
        return bundle, events

    @staticmethod
    def write_events(bundle, events):
        (bundle / "trace.jsonl").write_text("".join(json.dumps(event) + "\n" for event in events), encoding="utf-8")

    def test_imports_actual_request_and_response_with_native_correlation(self):
        capture = self.prepare()
        self.bundle(capture)
        self.diagnostics.submit(capture, self.scope)
        self.assertTrue(self.diagnostics.flush())
        requests = [event for event in self.observer.events if event["kind"] == "model.request"]
        responses = [event for event in self.observer.events if event["kind"] == "model.response"]
        self.assertEqual(len(requests), 1)
        self.assertEqual(len(responses), 1)
        self.assertEqual(requests[0]["data"]["request"]["instructions"], "system instructions")
        self.assertEqual(requests[0]["data"]["inferenceCallId"], responses[0]["data"]["inferenceCallId"])
        self.assertEqual(requests[0]["task_id"], "task-a")
        self.assertEqual(requests[0]["source"], "codex_rollout")
        self.assertNotIn("not-exported", str(self.observer.events))
        self.assertEqual(responses[0]["data"]["response"]["token_usage"]["input_tokens"], 120)

    def test_unsupported_version_disables_capture_without_model_or_auth(self):
        result = subprocess.CompletedProcess([], 0, stdout=b"codex-cli 0.167.0")
        with patch("sa_trace.rollout.subprocess.run", return_value=result) as run:
            self.assertIsNone(self.diagnostics.prepare({"PATH": "test", "ACCESS_TOKEN": "secret"}))
        self.assertEqual(run.call_args.args[0], ["codex.exe", "--version"])
        self.assertNotIn("ACCESS_TOKEN", run.call_args.kwargs["env"])
        self.assertEqual(self.observer.events[-1]["data"]["reason"], "unsupported_cli_version")
        self.assertFalse(self.diagnostics.root.exists())

    def test_version_check_failure_is_not_raised(self):
        with patch("sa_trace.rollout.subprocess.run", side_effect=OSError("private details")):
            self.assertIsNone(self.diagnostics.prepare({}))
        self.assertNotIn("private details", str(self.observer.events))

    def test_schema_or_session_mismatch_is_not_attached_to_task(self):
        capture = self.prepare()
        self.bundle(capture, schema=3)
        self.assertEqual(self.diagnostics.import_capture(capture, self.scope), 0)
        capture = self.prepare()
        self.bundle(capture, session="other-session")
        self.assertEqual(self.diagnostics.import_capture(capture, self.scope), 0)
        self.assertFalse(any(event["kind"] == "model.request" for event in self.observer.events))

    def test_traversal_reference_is_rejected_without_reading_external_file(self):
        capture = self.prepare()
        bundle, events = self.bundle(capture)
        outside = self.root / "secret.json"
        outside.write_text('{"instructions":"MUST-NOT-READ"}', encoding="utf-8")
        events[0]["payload"]["request_payload"]["path"] = "../../secret.json"
        self.write_events(bundle, events)
        self.diagnostics.import_capture(capture, self.scope)
        request = next(event for event in self.observer.events if event["kind"] == "model.request")
        self.assertTrue(request["data"]["truncated"])
        self.assertNotIn("MUST-NOT-READ", str(self.observer.events))

    def test_large_payload_is_explicitly_omitted(self):
        capture = self.prepare()
        self.bundle(capture, request={"instructions": "x" * 1000})
        with patch("sa_trace.rollout.MAX_PAYLOAD_BYTES", 500):
            self.diagnostics.import_capture(capture, self.scope)
        request = next(event for event in self.observer.events if event["kind"] == "model.request")
        self.assertTrue(request["data"]["truncated"])
        self.assertNotIn("request", request["data"])

    def test_truncated_log_and_upstream_error_are_safe(self):
        capture = self.prepare()
        bundle, events = self.bundle(capture)
        events[1]["payload"] = {
            "type": "inference_failed",
            "inference_call_id": "infer-a",
            "error": "private upstream error access_token=SECRET",
        }
        self.write_events(bundle, events)
        with (bundle / "trace.jsonl").open("ab") as stream:
            stream.write(b'{"partial":')
        self.diagnostics.import_capture(capture, self.scope)
        self.assertNotIn("SECRET", str(self.observer.events))
        self.assertTrue(any(event["kind"] == "model.failed" for event in self.observer.events))
        self.assertTrue(any(event["data"].get("reason") == "incomplete_log" for event in self.observer.events))

    def test_import_queue_full_is_diagnostic_only(self):
        capture = self.prepare()
        with patch.object(self.diagnostics._queue, "put_nowait", side_effect=__import__("queue").Full):
            self.diagnostics.submit(capture, self.scope)
        self.assertEqual(self.observer.events[-1]["data"]["reason"], "import_queue_full")

    def test_diagnostics_root_must_be_outside_credentials_and_workspaces(self):
        for path in (self.root / "home" / "trace", self.root / "work", self.root):
            with self.subTest(path=path), self.assertRaises(ValueError):
                TraceRolloutDiagnostics(
                    path, "codex.exe", self.observer, forbidden_roots=(self.root / "home", self.root / "work")
                )
