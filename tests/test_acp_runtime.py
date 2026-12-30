"""ACP 会话、投递边界及原生权限请求的本地协议测试。"""

import os
import socket
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, call, patch

from sa.errors import BackendError
from sa.workers.acp import ACPWorkerRuntime, probe_acp
from sa.workers.catalog import WorkerType
from sa.workers.runtime import DeliveryUncertain, WorkerOutput


class ACPRuntimeTest(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.task = {"id": "task", "workerId": "worker", "assignmentId": "assignment", "runId": "run"}
        self.journal = Mock()
        self.delivery = self.journal.begin.return_value
        self.save = Mock()

    def worker_type(self, scenario: str) -> WorkerType:
        script = Path(__file__).with_name("fixtures").resolve() / "acp_protocol.py"
        return WorkerType(
            "test",
            "Test",
            "acp",
            Path(sys.executable),
            ("-B", str(script), str(self.root), scenario),
            isolation_verified=True,
        )

    def runtime(self, scenario: str, **kwargs: object) -> ACPWorkerRuntime:
        return ACPWorkerRuntime(self.worker_type(scenario), self.root, journal=self.journal, **kwargs)

    def test_probe_uses_isolated_environment_and_never_opens_session(self) -> None:
        worker = replace(self.worker_type("env"), home=self.root / "agent-home", env=("FIXTURE_API_KEY",))
        with patch.dict(os.environ, {"FIXTURE_API_KEY": "test-only", "SA_TEST_PRIVATE": "no", "CODEX_HOME": "no"}):
            probe_acp(worker, self.root)
        with patch.dict(os.environ, {"FIXTURE_API_KEY": ""}), self.assertRaisesRegex(BackendError, "凭据"):
            probe_acp(worker, self.root)
        self.assertFalse((self.root / "opened").exists())
        for scenario, reason in (("version", "v1"), ("no-restore", "续办")):
            with self.subTest(scenario=scenario), self.assertRaisesRegex(BackendError, reason):
                probe_acp(self.worker_type(scenario), self.root)

    def test_probe_cleans_descendants_even_if_agent_exits_or_ignores_eof(self) -> None:
        for scenario in ("orphan", "ignore-eof"):
            with self.subTest(scenario=scenario), ThreadPoolExecutor(max_workers=1) as executor:
                result = executor.submit(probe_acp, self.worker_type(scenario), self.root)
                result.result(timeout=5)
                port = int((self.root / "port").read_bytes())
                deadline = time.monotonic() + 2
                with socket.socket() as check:
                    while True:
                        try:
                            check.bind(("127.0.0.1", port))
                            break
                        except OSError:
                            if time.monotonic() >= deadline:
                                raise
                            time.sleep(0.02)
        self.assertTrue((self.root / "disconnecting").exists())

    def test_resume_denies_native_requests_and_accepts_only_this_turn(self) -> None:
        self.task["threadId"] = "prior"
        runtime = self.runtime("restore")
        output = runtime.run_turn(self.task, "继续", "prior", self.save)
        self.assertEqual((self.root / "opened").read_text(encoding="utf-8"), "session/resume")
        self.assertEqual(output, WorkerOutput("result", "已核对"))
        self.save.assert_called_once_with("prior")
        self.journal.begin.assert_called_once_with("prior", run_id="run", permission=False)
        self.assertEqual(self.delivery.method_calls, [call.propose(output), call.complete()])
        self.assertIsNone(runtime.read_turn(self.task, "prior", "native"))
        self.assertIsNone(runtime.read_permissions(self.task, "prior", "native"))

    def test_optional_native_turn_is_distinct_from_request_id(self) -> None:
        self.runtime("turn").run_turn(self.task, "执行", None, self.save)
        self.assertEqual(self.save.call_args_list, [call("new"), call("new", "native")])

    def test_load_ignores_large_image_replay(self) -> None:
        output = self.runtime("replay").run_turn(self.task, "继续", "prior", self.save)
        self.assertEqual((self.root / "opened").read_text(encoding="utf-8"), "session/load")
        self.assertEqual(output, WorkerOutput("result", "已核对"))
        self.delivery.propose.assert_called_once_with(output)

    def test_rejects_wrong_session_or_missing_authorization_before_delivery(self) -> None:
        for scenario, reason in (("mismatch", "不符"), ("login", "认证")):
            with self.subTest(scenario=scenario), self.assertRaisesRegex(BackendError, reason) as raised:
                self.runtime(scenario).run_turn(self.task, "继续", "prior", self.save)
            self.assertNotIn("private-token", str(raised.exception))
        self.journal.begin.assert_not_called()
        self.save.assert_not_called()
        self.assertFalse((self.root / "sent").exists())

    def test_refuses_unverified_agent_and_rechecks_before_sending(self) -> None:
        worker = replace(self.worker_type("blocked"), isolation_verified=False)
        with self.assertRaisesRegex(BackendError, "隔离"):
            ACPWorkerRuntime(worker, self.root).run_turn(self.task, "执行", None, self.save)
        gate = Mock(side_effect=[None, BackendError("已禁用")])
        with self.assertRaisesRegex(BackendError, "已禁用"):
            self.runtime("blocked", ensure_active=gate).run_turn(self.task, "执行", None, self.save)
        self.assertFalse((self.root / "sent").exists())
        self.save.assert_not_called()

    def test_image_requires_capability_and_host_paths_never_enter_prompt(self) -> None:
        task = self.task | {"inputImages": [{"mimeType": "image/png", "data": b"abc"}], "path": "private-path"}
        with self.assertRaisesRegex(BackendError, "图片"):
            self.runtime("normal").run_turn(task, "执行", None, self.save)
        self.assertFalse((self.root / "opened").exists())
        self.assertEqual(self.runtime("image").run_turn(task, "执行", None, self.save).kind, "result")

    def test_unverified_terminal_states_never_commit(self) -> None:
        for scenario in ("limit", "text-only", "unexpected-id", "other-session"):
            with self.subTest(scenario=scenario), self.assertRaises(DeliveryUncertain):
                self.runtime(scenario).run_turn(self.task, "执行", None, self.save)
        self.assertEqual(self.journal.begin.call_count, 4)
        self.delivery.complete.assert_not_called()

    def test_timeout_disables_tools_before_cancelling(self) -> None:
        with self.assertRaisesRegex(DeliveryUncertain, "超时"):
            self.runtime("cancel", timeout=0.3).run_turn(self.task, "执行", None, self.save)
        self.assertTrue((self.root / "cancelled").exists())
        self.delivery.propose.assert_not_called()

    def test_ignored_cancel_disconnects_without_committing(self) -> None:
        runtime = self.runtime("ignore-cancel", timeout=0.2, cancel_timeout=0.2)
        with self.assertRaisesRegex(DeliveryUncertain, "取消超时"):
            runtime.run_turn(self.task, "执行", None, self.save)
        self.assertTrue((self.root / "cancelled").exists())
        self.assertTrue((self.root / "disconnected").exists())
        self.delivery.complete.assert_not_called()

    def test_close_cancels_running_turn_and_rejects_new_one(self) -> None:
        runtime = self.runtime("cancel", timeout=6)
        with ThreadPoolExecutor(max_workers=1) as executor:
            result = executor.submit(runtime.run_turn, self.task, "执行", None, self.save)
            deadline = time.monotonic() + 5
            while not (self.root / "sent").exists() and time.monotonic() < deadline:
                time.sleep(0.01)
            runtime.close()
            with self.assertRaises(DeliveryUncertain):
                result.result(timeout=3)
        self.assertTrue((self.root / "cancelled").exists())
        self.delivery.propose.assert_not_called()
        with self.assertRaisesRegex(BackendError, "已关闭"):
            runtime.run_turn(self.task, "拒绝", None, self.save)

    def test_close_interrupts_initialization_without_sending_prompt(self) -> None:
        runtime = self.runtime("handshake", setup_timeout=8)
        with ThreadPoolExecutor(max_workers=1) as executor:
            result = executor.submit(runtime.run_turn, self.task, "执行", None, self.save)
            deadline = time.monotonic() + 5
            while not (self.root / "connecting").exists() and time.monotonic() < deadline:
                time.sleep(0.01)
            runtime.close()
            with self.assertRaisesRegex(BackendError, "未投递") as raised:
                result.result(timeout=3)
        self.assertNotIsInstance(raised.exception, DeliveryUncertain)
        self.assertTrue((self.root / "disconnected").exists())
        self.journal.begin.assert_not_called()
        self.save.assert_not_called()
