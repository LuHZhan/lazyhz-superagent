"""本体在扩展关闭、缺失或观察者失败时保持原业务行为。"""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from sa.observability import TraceDisabled, trace_create, trace_emit_safe


class ObservabilityTests(unittest.TestCase):
    def test_disabled_does_not_create_files_or_import_extension(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp) / "trace"
            with patch.dict("sys.modules", {"sa_trace": None}):
                observer = trace_create(directory, enabled=False)
            observer.emit("task.started", task_id="a", data={"text": "hello"})
            self.assertFalse(directory.exists())
            self.assertEqual(observer.query("a")["health"]["state"], "disabled")
            self.assertEqual(observer.query("a")["events"], [])
            self.assertIsNone(observer.assets_path())

    def test_missing_extension_becomes_unavailable_noop(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp) / "trace"
            with patch.dict("sys.modules", {"sa_trace": None}):
                observer = trace_create(directory)
            self.assertIsInstance(observer, TraceDisabled)
            self.assertEqual(observer.health()["lastError"], "trace_unavailable")
            self.assertFalse(directory.exists())

    def test_safe_observer_does_not_change_business_result(self):
        observer = Mock()
        observer.emit.side_effect = RuntimeError("private provider details")

        def operation(trace):
            trace_emit_safe(trace, "tool.started", task_id="a")
            value = 17
            trace_emit_safe(trace, "tool.completed", task_id="a", data={"result": value})
            return value

        with self.assertLogs("sa.observability", level="DEBUG") as captured:
            self.assertEqual(operation(TraceDisabled()), operation(observer))
        self.assertIn("RuntimeError", captured.output[0])
        self.assertNotIn("private provider details", "\n".join(captured.output))
        self.assertEqual(observer.emit.call_count, 2)


if __name__ == "__main__":
    unittest.main()
