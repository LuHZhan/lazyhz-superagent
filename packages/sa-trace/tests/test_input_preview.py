"""Trace 输入预览的边界、历史和任务隔离。"""

import json
import tempfile
import unittest
from pathlib import Path

from sa_trace import TraceRecorder
from sa_trace.context import INDEX, build_preview
from sa_trace.rollout import TraceRolloutDiagnostics


class PreviewTests(unittest.TestCase):
    def test_redacted_items(self) -> None:
        """输入体积有界，隐藏图片、指令、推理内容、密码与工具正文。"""
        tool = {"result": {"text": "NO_FILE", "error": "limit 24000", "exitCode": 1}}
        items = [
            {"role": "developer", "type": "message", "content": [{"type": "input_text", "text": "NO_DEVELOPER"}]},
            {"type": "reasoning", "encrypted_content": "NO_REASONING"},
            {
                "role": "user",
                "type": "message",
                "content": [
                    {"type": "input_image", "image_url": "data:image/png;base64,NO_IMAGE"},
                    {"type": "input_text", "text": json.dumps({"instruction": "inspect", "secret": "NO_SECRET"})},
                ],
            },
            {"type": "custom_tool_call", "input": "read(password='NO_PASSWORD')"},
            {"type": "custom_tool_call_output", "output": [{"text": json.dumps(tool)}]},
        ]
        preview = build_preview({"input": items})
        self.assertNotIn("NO_", str(preview))
        self.assertIn("inspect", str(preview))
        self.assertIn("24000", str(preview))
        self.assertEqual(preview["count"], 5)
        large = build_preview({"input": items * 50})
        self.assertEqual(large["count"], 250)
        self.assertEqual(len(large["items"]), 128)

    def test_large_request_preview(self) -> None:
        """超出原正文上限仍可查节选，另一任务同名调用不匹配，索引损坏不影响原时间线。"""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        folder = Path(tmp.name)
        recorder = TraceRecorder(folder)
        self.addCleanup(recorder.close)
        capture = folder / "capture"
        diagnostics = TraceRolloutDiagnostics(capture, "unused", recorder)
        self.addCleanup(diagnostics.close)
        bundle = capture / "fixture"
        directory = bundle / "payloads"
        directory.mkdir(parents=True)
        manifest = {
            "schema_version": 2,
            "rollout_id": "r",
            "root_thread_id": "s",
            "raw_event_log": "trace.jsonl",
            "payloads_dir": "payloads",
        }
        (bundle / "manifest.json").write_text(json.dumps(manifest), encoding="utf8")
        event = {
            "schema_version": 2,
            "rollout_id": "r",
            "seq": 1,
            "thread_id": "s",
            "codex_turn_id": "t",
            "payload": {
                "type": "inference_started",
                "inference_call_id": "c",
                "request_payload": {"kind": {"type": "inference_request"}, "path": "payloads/1.json"},
            },
        }
        (bundle / "trace.jsonl").write_text(json.dumps(event) + "\n", encoding="utf8")
        payload = {"ignored": "x" * 2_100_000, "input": [{"type": "custom_tool_call", "input": "read(24000)"}]}
        (directory / "1.json").write_text(json.dumps(payload), encoding="utf8")
        scope = {"component": "worker", "session_id": "s", "turn_id": "t", "run_id": "run"}
        self.assertEqual(diagnostics.import_capture(bundle, {**scope, "task_id": "one"}), 1)
        recorder.emit(
            "model.request",
            task_id="two",
            source="codex_rollout",
            **scope,
            data={"inferenceCallId": "c", "rawSequence": 1},
        )
        self.assertTrue(recorder.flush())
        first = recorder.query("one")["events"][0]
        self.assertTrue(first["data"]["truncated"])
        self.assertNotIn("request", first["data"])
        self.assertEqual(first["inputPreview"]["items"][0]["body"], "read(24000)")
        self.assertNotIn("inputPreview", recorder.query("two")["events"][0])
        (folder / INDEX).write_bytes(b"invalid index")
        self.assertEqual(recorder.query("one")["events"][0]["id"], first["id"])
