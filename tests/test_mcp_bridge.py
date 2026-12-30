"""通过独立 stdio 进程验证回合隔离、授权复核和结果提交。"""

import json
import socket
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock, patch

from sa.errors import BackendError, FatalToolError
from sa.workers.mcp_bridge import TurnTools
from sa.workers.runtime import DeliveryUncertain, WorkerOutput, WorkerToolDeferred
from sa.workers.tools import BoundWorkerTools, WorkerIdentity
from tests.fixtures.acp_agent import MCP, connect, send


def _protocol_error(client: MCP, method: str, **params: object) -> int:
    send(client.writer, id="request", method=method, params=params)
    return json.loads(client.reader.readline())["error"]["code"]


class MCPBridgeTest(unittest.TestCase):
    def setUp(self) -> None:
        self.task = {
            "id": "task",
            "workerId": "worker",
            "assignmentId": "assignment",
            "runId": "run",
            "workerTypeId": "test-agent",
            "workerConfigId": "config",
        }
        self.host = Mock()
        self.host.definitions.return_value = [
            {"name": name, "description": name, "inputSchema": {"type": "object"}}
            for name in ("workspace_list", "workspace_request", "device_screenshot")
        ]
        self.host.call.return_value = {"status": "completed"}
        self.active = Mock()
        self.tools = BoundWorkerTools(WorkerIdentity.from_task(self.task), self.host, self.active)
        self.submit = Mock()

    def test_real_stdio_has_no_caller_identity_and_rejects_tools_outside_prompt(self) -> None:
        with TurnTools(self.task, self.tools) as bridge, connect(bridge.server) as client:
            self.assertTrue(bridge.connected)
            self.assertIn("sa_submit", client.tools)
            self.assertEqual(_protocol_error(client, "resources/list"), -32601)
            self.assertEqual(_protocol_error(client, "tools/call", name="shell"), -32602)
            self.assertEqual(_protocol_error(client, "tools/call", name="workspace_list", taskId="other"), -32602)
            client.call(3, "workspace_list", {}, denied=True)
            self.host.call.assert_not_called()
            bridge.activate("session")
            with self.assertRaises(BackendError):
                bridge.activate("another")
            original = self.task | {"threadId": "session"}
            self.task.update(id="another", workerTypeId="changed")
            first = client.call(4, "workspace_list", {})
            self.assertEqual(client.call(4, "workspace_list", {}), first)
            client.call(4, "workspace_request", {}, denied=True)
            self.host.call.assert_called_once_with(original, "workspace_list", {}, "4")
            self.active.side_effect = BackendError("类型暂停")
            self.assertIn("类型暂停", client.call(5, "workspace_list", {}, denied=True))
            bridge.deactivate()
            bridge.deactivate()
            client.call(4, "workspace_list", {}, denied=True)
            self.host.call.assert_called_once()
        self.host.finish_turn.assert_called_once_with(original)

    def test_replay_rechecks_binding_without_reissuing_permission_request(self) -> None:
        self.host.call.side_effect = WorkerToolDeferred(WorkerOutput("repository_request", "核对", "web"))
        with TurnTools(self.task, self.tools, on_submit=self.submit) as bridge, connect(bridge.server) as client:
            bridge.activate("session")
            first = client.call(3, "workspace_request", {})
            self.active.side_effect = BackendError("类型暂停")
            self.assertIn("类型暂停", client.call(3, "workspace_request", {}, denied=True))
            self.active.side_effect = None
            other = WorkerIdentity.from_task(self.task | {"assignmentId": "another"})
            with patch.object(self.tools, "identity", other):
                self.assertIn("身份", client.call(3, "workspace_request", {}, denied=True))
            self.assertEqual(first, client.call(3, "workspace_request", {}))
            self.host.definitions.assert_called_once()
            self.host.call.assert_called_once()
            self.submit.assert_called_once()

    def test_per_turn_token_cannot_access_another_listener(self) -> None:
        with TurnTools(self.task, None) as first, TurnTools(self.task, None) as second:
            env = {entry["name"]: entry["value"] for entry in first.server["env"]}
            other = {entry["name"]: entry["value"] for entry in second.server["env"]}
            self.assertNotEqual(env["SA_MCP_TOKEN"], other["SA_MCP_TOKEN"])
            self.assertNotIn(env["SA_MCP_TOKEN"], str(first.server["args"]))
            with socket.create_connection(("127.0.0.1", int(other["SA_MCP_PORT"])), timeout=3) as peer:
                peer.sendall(env["SA_MCP_TOKEN"].encode("ascii") + b'\n{"jsonrpc":"2.0","method":"initialize"}\n')
                try:
                    self.assertFalse(peer.recv(1))
                except ConnectionResetError:
                    pass  # Windows 关闭未读取完的连接会返回 RST。
            self.assertFalse(second.connected)

    def test_only_one_valid_submission_can_be_proposed(self) -> None:
        with TurnTools(self.task, self.tools, on_submit=self.submit) as bridge, connect(bridge.server) as client:
            bridge.activate("session")
            for number, invalid in enumerate(
                (
                    {"kind": "result", "text": " "},
                    {"kind": "result", "text": "完成", "repository_id": "web"},
                    {"kind": "repository_request", "text": "申请"},
                    {"kind": "unknown", "text": "完成"},
                ),
                start=3,
            ):
                client.call(number, "sa_submit", invalid, denied=True)
            self.submit.assert_not_called()
            args = {"kind": "repository_request", "repository_id": "web", "text": "只读排查", "access": "read"}
            first = client.call(7, "sa_submit", args)
            self.assertEqual(first, client.call(7, "sa_submit", args))
            client.call(8, "sa_submit", args, denied=True)
            client.call(9, "workspace_list", {}, denied=True)
            self.host.call.assert_not_called()
            self.submit.assert_called_once_with(WorkerOutput("repository_request", "只读排查", "web", "read"))
            self.assertEqual(bridge.output, self.submit.call_args.args[0])

    def test_permission_session_has_only_schema_bound_submission(self) -> None:
        context = {
            "messages": [{"id": "m", "text": "只读排查"}],
            "repositories": [{"id": "web", "role": "frontend", "description": "测试"}],
            "current": [{"repository_id": "web", "read": "allow", "write": "ask"}],
        }
        with (
            TurnTools(self.task, self.tools, context, on_submit=self.submit) as bridge,
            connect(bridge.server) as client,
        ):
            self.assertEqual(list(client.tools), ["sa_submit"])
            bridge.activate("permission-session")
            self.assertEqual(_protocol_error(client, "tools/call", name="workspace_list"), -32602)
            client.call(3, "sa_submit", {"decisions": []}, denied=True)
            invalid = {"repository_id": "web", "read": "allow", "write": "allow", "evidence": "允许写入"}
            decision = {"message_id": "m", "changes": [invalid], "question": ""}
            client.call(4, "sa_submit", {"decisions": [decision]}, denied=True)
            self.submit.assert_not_called()
            value = {"decisions": [decision | {"changes": []}]}
            client.call(5, "sa_submit", value)
            self.submit.assert_called_once_with(value)
        self.assertEqual(self.host.mock_calls, [])

    def test_deferred_request_closes_new_calls_and_recording_failure_is_fatal(self) -> None:
        pending = WorkerOutput("repository_request", "需要读取", "web", "read")
        self.host.call.side_effect = WorkerToolDeferred(pending)
        with TurnTools(self.task, self.tools, on_submit=self.submit) as bridge, connect(bridge.server) as client:
            bridge.activate("session")
            self.assertEqual(json.loads(client.call(3, "workspace_request", {})), {"status": "waiting"})
            self.assertTrue(bridge.deferred)
            client.call(4, "workspace_list", {}, denied=True)
            self.submit.assert_called_once_with(pending)
        self.submit.side_effect = DeliveryUncertain("委派已失效")
        with TurnTools(self.task, None, on_submit=self.submit) as bridge, connect(bridge.server) as client:
            bridge.activate("next")
            client.call(3, "sa_submit", {"kind": "result", "text": "完成"}, denied=True)
            self.assertIsNone(bridge.output)
            self.assertIsInstance(bridge.failure, FatalToolError)

    def test_verification_images_and_fatal_tools(self) -> None:
        self.host.call.return_value = {"image": b"png", "note": "截图"}
        with (
            TurnTools(self.task | {"verificationPrompt": "验证"}, self.tools) as bridge,
            connect(bridge.server) as client,
        ):
            bridge.activate("verify")
            client.call(3, "sa_submit", {"kind": "question", "text": "越权"}, denied=True)
            response = client.request(4, "tools/call", {"name": "device_screenshot", "arguments": {}})
            self.assertEqual(response["content"][1], {"type": "image", "mimeType": "image/png", "data": "cG5n"})
            self.host.call.side_effect = FatalToolError("设备已断线")
            client.call(5, "device_screenshot", {}, denied=True)
            client.call(6, "sa_submit", {"kind": "result", "text": "完成"}, denied=True)
            self.assertIsNone(bridge.output)
            self.assertIsInstance(bridge.failure, FatalToolError)

    def test_two_clients_cannot_duplicate_or_overwrite_a_large_response(self) -> None:
        with (
            TurnTools(self.task, self.tools) as bridge,
            connect(bridge.server) as first,
            connect(bridge.server) as second,
            ThreadPoolExecutor(max_workers=2) as executor,
        ):
            bridge.activate("session")
            calls = [executor.submit(client.call, 3, "workspace_list", {}) for client in (first, second)]
            self.assertEqual(calls[0].result(), calls[1].result())
            self.host.call.assert_called_once()
            with patch("sa.workers.mcp_bridge.MAX_CACHE_CHARS", 0):
                first.call(4, "workspace_list", {})
                second.call(4, "workspace_list", {}, denied=True)
            self.assertEqual(self.host.call.call_count, 2)

    def test_cancelled_in_flight_request_cannot_record_a_late_result(self) -> None:
        entered = threading.Event()
        resume = threading.Event()

        def delayed(*args: object) -> None:
            entered.set()
            resume.wait(timeout=3)
            raise WorkerToolDeferred(WorkerOutput("repository_request", "迟到申请", "web"))

        self.host.call.side_effect = delayed
        with (
            TurnTools(self.task, self.tools, on_submit=self.submit) as bridge,
            connect(bridge.server) as client,
            ThreadPoolExecutor(max_workers=1) as executor,
        ):
            bridge.activate("session")
            pending = executor.submit(client.call, 3, "workspace_request", {}, denied=True)
            self.assertTrue(entered.wait(timeout=3))
            bridge.deactivate()
            resume.set()
            pending.result()
            self.submit.assert_not_called()
            self.assertFalse(bridge.deferred)
            self.assertIsNone(bridge.output)
