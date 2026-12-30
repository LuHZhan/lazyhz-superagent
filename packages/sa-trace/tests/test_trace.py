import json
import sqlite3
import tempfile
import threading
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from sa_trace import TraceRecorder
from sa_trace.redact import REDACTED, sanitize


class TraceTest(unittest.TestCase):
    def test_image_payload_is_omitted_and_all_editing_intervals_fit(self):
        original = {
            "input": [{"type": "image", "url": "data:image/png;base64," + "A" * 100_000}],
            "intervals": [{"startAt": 1_000_000 + i * 10, "endAt": 1_000_000 + i * 10 + 5} for i in range(128)],
        }
        result = sanitize(original)
        self.assertEqual(result.value["input"][0]["url"], "[IMAGE PAYLOAD OMITTED]")
        self.assertTrue(result.redacted)
        self.assertEqual(result.value["intervals"], original["intervals"])
        self.assertFalse(result.truncated)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.directory = Path(self.tmp.name) / "trace"

    def recorder(self, **kwargs):
        recorder = TraceRecorder(self.directory, **kwargs)
        self.addCleanup(recorder.close)
        return recorder

    def test_event_snapshot_is_detached_and_paginated_per_task(self):
        recorder = self.recorder()
        original = {"value": [1]}
        recorder.emit("task.started", task_id="a", run_id="run-a", data=original)
        original["value"].append(2)
        recorder.emit("task.started", task_id="b", data={"private": "other task"})
        recorder.emit("tool.completed", task_id="a", session_id="session", turn_id="turn", item_id="item")
        self.assertTrue(recorder.flush())
        first = recorder.query("a", limit=1)
        self.assertTrue(first["hasMore"])
        event = first["events"][0]
        self.assertEqual(event["data"], {"value": [1]})
        self.assertEqual(event["runId"], "run-a")
        self.assertTrue(event["at"].endswith("+00:00"))
        second = recorder.query("a", after=first["cursor"], limit=1)
        self.assertFalse(second["hasMore"])
        self.assertEqual(second["events"][0]["sessionId"], "session")
        self.assertEqual(recorder.query("missing")["events"], [])
        self.assertEqual(recorder.health()["persisted"], 3)

    def test_alias_queries_preserve_global_order_and_original_identity(self):
        recorder = self.recorder()
        for task in ("draft", "unrelated", "task", "draft"):
            recorder.emit("input.accepted", task_id=task)
        self.assertTrue(recorder.flush())
        first = recorder.query("task", limit=2, related_task_ids=["draft"])
        self.assertEqual([event["taskId"] for event in first["events"]], ["draft", "task"])
        self.assertTrue(first["hasMore"])
        second = recorder.query("task", after=first["cursor"], related_task_ids=["draft"])
        self.assertEqual([event["taskId"] for event in second["events"]], ["draft"])

    def test_history_survives_restart_without_reconstructing_missing_events(self):
        recorder = self.recorder()
        recorder.emit("turn.completed", task_id="a")
        self.assertTrue(recorder.flush())
        first_capture = recorder.capture_id
        recorder.close()
        restored = self.recorder()
        self.assertTrue(restored.flush())
        events = restored.query("a")["events"]
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["captureId"], first_capture)
        self.assertNotEqual(restored.capture_id, first_capture)
        self.assertEqual(restored.health()["persisted"], 0)
        self.assertEqual(restored.health()["coverage"], "observed_only")

    def test_secrets_removed_before_queue_and_disk_but_usage_kept(self):
        recorder = self.recorder()
        recorder.emit(
            "tool.completed",
            task_id="a",
            data={
                "headers": {"Authorization": "Bearer credential-a", "Cookie": "session=credential-b"},
                "result": {"access_token": "credential-c", "refreshToken": "credential-d"},
                "response": {"encrypted_content": "encrypted-sensitive", "sessionToken": "session-sensitive"},
                "environment": {"PATH": "/bin", "PASSWORD": "credential-e"},
                "stdout": "TOKEN=credential-f API_KEY='credential-g' Bearer credential-h "
                "https://host/auth/callback?code=credential-i&state=credential-j",
                "usage": {
                    "inputTokens": 100,
                    "cachedInputTokens": 25,
                    "outputTokens": 20,
                    "reasoningOutputTokens": 5,
                    "totalTokens": 120,
                },
            },
        )
        self.assertTrue(recorder.flush())
        event = recorder.query("a")["events"][0]
        serialized = json.dumps(event)
        for letter in "abcdefghij":
            self.assertNotIn("credential-" + letter, serialized)
        self.assertEqual(event["data"]["usage"]["inputTokens"], 100)
        self.assertEqual(event["data"]["usage"]["totalTokens"], 120)
        self.assertEqual(event["data"]["response"]["encrypted_content"], REDACTED)
        self.assertEqual(event["data"]["response"]["sessionToken"], REDACTED)
        self.assertTrue(event["retention"]["redacted"])
        with closing(sqlite3.connect(recorder.path)) as connection:
            payload = connection.execute("SELECT payload FROM trace_events").fetchone()[0]
        self.assertNotIn("credential-", payload)

    def test_auth_protocol_payload_is_not_recorded(self):
        sanitized = sanitize({"method": "account/read", "result": {"strangePrivateField": "secret-value"}})
        self.assertEqual(sanitized.value, {"method": "account/read", "payload": REDACTED})
        self.assertTrue(sanitized.redacted)

    def test_large_circular_and_non_json_values_are_bounded(self):
        loop = []
        loop.append(loop)
        payload = {"text": "A" * 2_000_000, "loop": loop, "unknown": object(), "nan": float("nan")}
        started = time.monotonic()
        result = sanitize(payload)
        self.assertLess(time.monotonic() - started, 0.5)
        self.assertTrue(result.truncated)
        self.assertLess(len(json.dumps(result.value)), 40_000)
        self.assertIn("[CIRCULAR VALUE]", result.value["loop"])
        self.assertEqual(result.value["unknown"], "[UNSUPPORTED VALUE]")
        self.assertIsNone(result.value["nan"])

    def test_invalid_event_cannot_escape_or_reveal_exception_message(self):
        recorder = self.recorder()
        with patch("sa_trace.recorder.sanitize", side_effect=RuntimeError("credential-private")):
            recorder.emit("bad", task_id="a")
        self.assertEqual(recorder.health()["lastError"], "event_capture_failed")
        self.assertNotIn("credential-private", json.dumps(recorder.health()))

    def test_queue_full_drops_observation_without_waiting(self):
        release = threading.Event()
        entered = threading.Event()
        original = TraceRecorder._open

        def blocked_open(recorder):
            entered.set()
            release.wait(3)
            return original(recorder)

        with patch.object(TraceRecorder, "_open", blocked_open):
            recorder = self.recorder(queue_capacity=1)
            self.assertTrue(entered.wait(1))
            started = time.monotonic()
            recorder.emit("one", task_id="a")
            recorder.emit("two", task_id="a")
            self.assertLess(time.monotonic() - started, 0.5)
            self.assertEqual(recorder.health()["dropped"], 1)
            self.assertEqual(recorder.health()["lastError"], "queue_full")
            release.set()
            self.assertTrue(recorder.flush())
        self.assertEqual(len(recorder.query("a")["events"]), 1)

    def test_invalid_storage_directory_does_not_stop_caller(self):
        self.directory.write_text("file instead of directory", encoding="utf-8")
        recorder = self.recorder()
        recorder.emit("one", task_id="a")
        self.assertFalse(recorder.flush())
        self.assertEqual(recorder.health()["state"], "unavailable")
        self.assertEqual(recorder.health()["dropped"], 1)

    def test_writer_start_failure_is_safe_to_close(self):
        with patch("sa_trace.recorder.threading.Thread.start", side_effect=RuntimeError("private detail")):
            recorder = self.recorder()
        self.assertEqual(recorder.health()["lastError"], "writer_start_failed")
        recorder.close()

    def test_write_failure_only_drops_trace_and_can_recover(self):
        recorder = self.recorder()
        self.assertTrue(recorder.flush())
        with patch.object(recorder, "_write", side_effect=OSError("secret disk path")):
            recorder.emit("failed", task_id="a")
            self.assertTrue(recorder.flush())
        self.assertEqual(recorder.health()["dropped"], 1)
        self.assertEqual(recorder.health()["lastError"], "storage_write_failed")
        recorder.emit("works", task_id="a")
        self.assertTrue(recorder.flush())
        self.assertEqual([event["kind"] for event in recorder.query("a")["events"]], ["works"])

    def test_read_failure_is_explicit_but_does_not_escape(self):
        recorder = self.recorder()
        self.assertTrue(recorder.flush())
        with patch("sa_trace.recorder.sqlite3.connect", side_effect=OSError("private detail")):
            result = recorder.query("a")
        self.assertEqual(result["error"], "storage_read_failed")
        self.assertEqual(result["events"], [])

    def test_shutdown_is_bounded_and_does_not_accept_more_work(self):
        recorder = self.recorder()
        self.assertTrue(recorder.flush())
        release, entered = threading.Event(), threading.Event()
        original = recorder._write

        def blocked_write(*args):
            entered.set()
            release.wait(3)
            return original(*args)

        with patch.object(recorder, "_write", blocked_write):
            recorder.emit("one", task_id="a")
            self.assertTrue(entered.wait(1))
            recorder.emit("two", task_id="a")
            started = time.monotonic()
            recorder.close()
            self.assertLess(time.monotonic() - started, 1.5)
            self.assertEqual(recorder.health()["lastError"], "shutdown_timeout")
            self.assertEqual(recorder.health()["dropped"], 1)
            release.set()
            self.assertTrue(recorder.flush())
        recorder.emit("after.close", task_id="a")
        self.assertEqual(recorder.health()["dropped"], 2)


if __name__ == "__main__":
    unittest.main()
