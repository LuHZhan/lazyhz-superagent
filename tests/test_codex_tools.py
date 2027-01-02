"""Bidirectional App Server protocol tests; no Codex login or model requests are used."""

import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from sa.errors import BackendError, FatalToolError
from sa.workers.codex import CodexWorkerRuntime, _turn_timeout
from sa.workers.runtime import DeliveryUncertain, WorkerOutput, WorkerToolDeferred

DEFINITION = {
    "type": "function",
    "name": "workspace_read",
    "description": "读取当前任务已授权的文件",
    "inputSchema": {
        "type": "object",
        "properties": {"path": {"type": "string"}},
        "required": ["path"],
        "additionalProperties": False,
    },
}


PEER = r"""
import json, pathlib, sys, time
mode, signal_path = sys.argv[1:]
session, turn = 'tool-session', 'tool-turn'
responses = []
resumed = False
def write(message):
    print(json.dumps(message), flush=True)
def reply(result):
    write({'id':message['id'], 'result':result})
def tool(request_id=700, call_id='call-1'):
    params = {'threadId':session, 'turnId':turn, 'callId':call_id,
              'tool':'workspace_read', 'arguments':{'path':'README.md'}}
    if mode == 'unknown': params['tool'] = 'unregistered'
    if mode == 'verification':
        params['tool'] = 'device_screenshot'
        params['arguments'] = {}
    if mode == 'wrong_thread': params['threadId'] = 'someone-else'
    if mode == 'wrong_turn': params['turnId'] = 'previous-turn'
    if mode == 'namespace': params['namespace'] = 'unexpected'
    if mode == 'arguments': params['arguments'] = 'not-an-object'
    if mode == 'call_id': params['callId'] = None
    if mode == 'changed_duplicate' and request_id != 700:
        params['arguments'] = {'path':'changed.txt'}
    write({'id':request_id, 'method':'item/tool/call', 'params':params})
def complete(status='completed'):
    if status == 'completed':
        write({'method':'item/completed', 'params':{'threadId':session, 'turnId':turn,
              'item':{'type':'agentMessage', 'phase':'final_answer',
                      'text':json.dumps({'kind':'result', 'text':json.dumps(responses)})}}})
    write({'method':'turn/completed', 'params':{'threadId':session,
           'turn':{'id':turn, 'status':status}}})
for line in sys.stdin:
    message = json.loads(line)
    method, params = message.get('method'), message.get('params', {})
    if method == 'initialize':
        assert params['capabilities']['experimentalApi'] is True
        reply({})
    elif method == 'initialized':
        pass
    elif method == 'account/read':
        reply({'account':{'type':'chatgpt'}})
    elif method == 'thread/read':
        assert params == {'threadId':session, 'includeTurns':True}
        assert mode.startswith('history_')
        status = {'history_running':'inProgress', 'history_failed':'failed',
                  'history_completed':'completed', 'history_final':'completed'}.get(mode, 'interrupted')
        items = []
        if mode == 'history_final':
            items = [{'type':'agentMessage', 'phase':'final_answer',
                      'text':json.dumps({'kind':'result', 'text':'normal final'})}]
        native = {'id':'wrong-turn' if mode == 'history_wrong_turn' else turn,
                  'status':status, 'items':items,
                  'itemsView':'summary' if mode == 'history_summary' else 'full'}
        reply({'thread':{'id':'wrong-thread' if mode == 'history_wrong_thread' else session,
                         'modelProvider':'openai', 'turns':[native]}})
    elif method in ('thread/start', 'thread/resume'):
        resumed = method == 'thread/resume'
        assert params['sandbox'] == 'read-only' and params['approvalPolicy'] == 'never'
        if mode == 'verification':
            assert params['developerInstructions'] == '只执行本次场景验证'
        else:
            assert '只通过本轮提供的 SA 工作区工具' in params['developerInstructions']
        if resumed:
            assert 'dynamicTools' not in params
        else:
            definitions = params['dynamicTools']
            assert len(definitions) == 1 and definitions[0]['name'] == (
                'device_screenshot' if mode == 'verification' else 'workspace_read')
            assert definitions[0]['type'] == 'function'
        reply({'thread':{'id':session}, 'modelProvider':'openai'})
    elif method == 'mcpServerStatus/list':
        reply({'data':[]})
    elif method == 'turn/start':
        assert params['threadId'] == session
        if mode == 'early': tool()
        reply({'turn':{'id':turn}})
        if mode != 'early': tool()
        if mode == 'disconnect_active':
            deadline = time.monotonic() + 3
            while not pathlib.Path(signal_path).exists() and time.monotonic() < deadline:
                time.sleep(0.01)
            assert pathlib.Path(signal_path).exists()
            sys.exit(0)
        if mode == 'concurrent':
            write({'id':701, 'method':'item/commandExecution/requestApproval', 'params':{}})
    elif method == 'turn/interrupt':
        assert params == {'threadId':session, 'turnId':turn}
        assert responses[0]['success'] and json.loads(responses[0]['contentItems'][0]['text'])['status'] == 'pending'
        reply({})
        complete('interrupted')
    elif message.get('id') == 701 and mode == 'concurrent':
        assert message['error']['code'] == -32601
        pathlib.Path(signal_path).write_text('reader-is-active')
    elif message.get('id') in (700, 702) and method is None:
        response = message['result']
        assert isinstance(response['success'], bool)
        assert response['contentItems'][0]['type'] == 'inputText'
        json.loads(response['contentItems'][0]['text'])
        responses.append(response)
        if mode in ('deferred', 'deferred_disconnect'):
            if mode == 'deferred_disconnect': sys.exit(0)
        elif mode in ('duplicate', 'changed_duplicate') and len(responses) == 1:
            tool(702)
        else:
            complete()
    else:
        raise AssertionError(message)
"""


class Tools:
    def __init__(self):
        self.specs = [dict(DEFINITION)]
        self.calls = []
        self.finishes = []
        self.error = None
        self.signal = None
        self.thread_ids = []
        self.blocked_signal = None
        self.stopped = threading.Event()
        self.pending = None
        self.recoveries = []

    def definitions(self, task):
        return self.specs

    def call(self, task, name, arguments, call_id):
        self.thread_ids.append(threading.get_ident())
        self.calls.append((task, name, arguments, call_id))
        if self.error is not None:
            raise self.error
        if self.blocked_signal is not None:
            self.blocked_signal.write_text("tool-is-running")
            if not self.stopped.wait(3):
                raise AssertionError("断线没有终止宿主工具")
        if self.signal is not None:
            deadline = time.monotonic() + 3
            while not self.signal.exists() and time.monotonic() < deadline:
                time.sleep(0.01)
            if not self.signal.exists():
                raise AssertionError("工具执行阻塞了 App Server 主消息处理")
        return {"content": "当前仓库内容", "runId": task["runId"]}

    def finish_turn(self, task):
        self.finishes.append(task)
        self.stopped.set()

    def recover_deferred(self, task, session_id, turn_id):
        self.recoveries.append((task, session_id, turn_id))
        return self.pending


class CodexToolsTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.tools = Tools()
        self.worker = CodexWorkerRuntime(sys.executable, self.root / "home", self.root / "work", self.tools)
        self.addCleanup(self.worker.close)
        self.task = {"id": "task-a", "issue": "123", "title": "BUG", "runId": "run-a"}
        self.saved = []

    def run_peer(self, mode="ok", session=None):
        command = [sys.executable, "-u", "-c", PEER, mode, str(self.root / "signal")]
        with patch.object(self.worker, "_argv", return_value=command):
            return self.worker.run_turn(self.task, "排查并修复", session, lambda *ids: self.saved.append(ids))

    def read_peer(self, mode):
        command = [sys.executable, "-u", "-c", PEER, mode, str(self.root / "signal")]
        with patch.object(self.worker, "_argv", return_value=command):
            return self.worker.read_turn(self.task, "tool-session", "tool-turn")

    def _use_screenshot(self):
        """按测试会话协议注册设备截图工具。"""
        self.task["verificationPrompt"] = "只执行本次场景验证"
        self.tools.specs = [
            dict(DEFINITION, name="device_screenshot", inputSchema={"type": "object", "properties": {}, "required": []})
        ]

    def test_sandbox_turn_budget(self):
        """仅受授权的 Tester 编写回合有额外探索时间。"""
        write = self.task | {"vacRole": "writer", "vacPhase": "write"}
        sandbox = [DEFINITION | {"name": "sandbox_run"}]
        self.assertEqual(_turn_timeout(write, sandbox), 1800)
        self.assertEqual(_turn_timeout(write, [DEFINITION]), 900)
        self.assertEqual(_turn_timeout(write | {"vacRole": "reviewer", "vacPhase": "review"}, sandbox), 900)
        self.assertEqual(_turn_timeout(self.task | {"ontologyBuild": "project"}, []), 900)
        self.assertEqual(_turn_timeout(self.task, sandbox), 300)

    def test_timeout_preserves_uncertain_delivery(self):
        """超时不能转成模型回复或自动重试工具。"""
        with (
            patch("sa.workers.codex._turn_timeout", return_value=0),
            self.assertRaisesRegex(DeliveryUncertain, "回合超过 0 秒"),
        ):
            self.run_peer()
        self.assertEqual(self.tools.calls, [])

    def test_fatal_tool_stops_turn(self):
        """测试执行故障直接交给调度器，不能让模型再试。"""
        self._use_screenshot()
        self.tools.error = FatalToolError("设备截图失败")
        with self.assertRaisesRegex(FatalToolError, "设备截图失败"):
            self.run_peer("verification")
        self.assertEqual(len(self.tools.calls), 1)
        self.assertEqual(self.tools.finishes, [self.task])

    def test_unexpected_verification_error_stops_turn(self):
        """未知异常不交回模型重试，也不向用户披露内部细节。"""
        self._use_screenshot()
        self.tools.error = RuntimeError("private")
        with self.assertRaisesRegex(FatalToolError, "^测试工具执行异常$"):
            self.run_peer("verification")
        self.assertEqual(len(self.tools.calls), 1)

    def test_registers_function_tools_and_returns_callback_result(self):
        output = self.run_peer()
        response = json.loads(output.text)[0]
        self.assertTrue(response["success"])
        self.assertEqual(json.loads(response["contentItems"][0]["text"]), {"content": "当前仓库内容", "runId": "run-a"})
        self.assertEqual(self.tools.calls, [(self.task, "workspace_read", {"path": "README.md"}, "call-1")])
        self.assertNotEqual(self.tools.thread_ids[0], threading.get_ident())
        self.assertEqual(self.tools.finishes, [self.task])
        self.assertEqual(self.saved, [("tool-session",), ("tool-session", "tool-turn")])

    def test_verification_screenshot(self):
        self._use_screenshot()
        with patch.object(self.tools, "call", return_value={"id": "proof", "image": b"png"}):
            response = json.loads(self.run_peer("verification").text)[0]
        self.assertTrue(response["success"])
        text, image = response["contentItems"]
        self.assertEqual(json.loads(text["text"]), {"id": "proof"})
        self.assertEqual(image, {"type": "inputImage", "imageUrl": "data:image/png;base64,cG5n"})

    def test_dynamic_tools_enable_host_without_enabling_native_tools(self):
        args = self.worker._argv()
        switches = {
            args[index + 1]: value for index, value in enumerate(args[:-1]) if value in ("--enable", "--disable")
        }
        self.assertEqual(switches["code_mode_host"], "--enable")
        for feature in (
            "code_mode",
            "shell_tool",
            "unified_exec",
            "apps",
            "plugins",
            "hooks",
            "multi_agent",
            "browser_use",
            "computer_use",
        ):
            self.assertEqual(switches[feature], "--disable")
        self.assertIn("mcp_servers={}", args)
        self.worker.set_tools(None)
        args = self.worker._argv()
        self.assertEqual(args[args.index("code_mode_host") - 1], "--disable")

    def test_tool_request_before_start_ack_waits_for_native_turn_binding(self):
        self.assertEqual(self.run_peer("early").kind, "result")
        self.assertEqual(len(self.tools.calls), 1)

    def test_unknown_tool_or_foreign_scope_is_never_executed(self):
        for mode in ("unknown", "wrong_thread", "wrong_turn", "namespace", "arguments", "call_id"):
            with self.subTest(mode=mode):
                response = json.loads(self.run_peer(mode).text)[0]
                self.assertFalse(response["success"])
        self.assertEqual(self.tools.calls, [])

    def test_callback_failures_return_failed_tool_results(self):
        for error in (BackendError("仓库当前只读"), RuntimeError("internal private detail")):
            self.tools.error = error
            response = json.loads(self.run_peer().text)[0]
            self.assertFalse(response["success"])
            payload = json.loads(response["contentItems"][0]["text"])
            self.assertNotIn("private", payload["error"])

    def test_reader_remains_responsive_during_synchronous_tool_execution(self):
        self.tools.signal = self.root / "signal"
        response = json.loads(self.run_peer("concurrent").text)[0]
        self.assertTrue(response["success"])
        self.assertTrue(self.tools.signal.exists())

    def test_duplicate_call_id_reuses_result_without_repeating_operation(self):
        responses = json.loads(self.run_peer("duplicate").text)
        self.assertEqual(responses[0], responses[1])
        self.assertEqual(len(self.tools.calls), 1)

    def test_changed_duplicate_call_id_is_rejected(self):
        responses = json.loads(self.run_peer("changed_duplicate").text)
        self.assertTrue(responses[0]["success"])
        self.assertFalse(responses[1]["success"])
        self.assertEqual(len(self.tools.calls), 1)

    def test_deferred_request_stops_native_turn_before_returning_business_output(self):
        expected = WorkerOutput("repository_request", "需要读取后端接口", "api", "read")
        self.tools.error = WorkerToolDeferred(expected)
        self.assertEqual(self.run_peer("deferred"), expected)
        self.assertEqual(self.tools.finishes, [self.task])

    def test_disconnect_after_pending_result_is_not_a_completed_request(self):
        self.tools.error = WorkerToolDeferred(WorkerOutput("repository_request", "需要接口", "api"))
        with self.assertRaises(DeliveryUncertain):
            self.run_peer("deferred_disconnect")
        self.assertEqual(self.tools.finishes, [self.task])

    def test_disconnect_stops_running_tool_and_waits_for_it_before_returning(self):
        self.tools.blocked_signal = self.root / "signal"
        with self.assertRaises(DeliveryUncertain):
            self.run_peer("disconnect_active")
        self.assertTrue(self.tools.stopped.is_set())
        self.assertEqual(len(self.tools.calls), 1)
        self.assertEqual(self.tools.finishes, [self.task, self.task])

    def test_reconcile_recovers_deferred_request_only_after_confirmed_native_end(self):
        pending = WorkerOutput("repository_request", "需要读取接口", "api", "read")
        self.tools.error = WorkerToolDeferred(pending)
        with self.assertRaises(DeliveryUncertain):
            self.run_peer("deferred_disconnect")
        self.tools.pending = pending
        for mode in (
            "history_running",
            "history_failed",
            "history_wrong_turn",
            "history_wrong_thread",
            "history_summary",
        ):
            with self.subTest(mode=mode):
                self.assertIsNone(self.read_peer(mode))
        self.assertEqual(self.tools.recoveries, [])
        for mode in ("history_interrupted", "history_completed"):
            with self.subTest(mode=mode):
                self.assertEqual(self.read_peer(mode), pending)
        self.assertEqual(self.tools.recoveries, [(self.task, "tool-session", "tool-turn")] * 2)
        self.assertEqual(len(self.tools.calls), 1, "历史核对不得重发工具或模型输入")

    def test_normal_final_has_priority_over_deferred_recovery(self):
        self.tools.pending = WorkerOutput("repository_request", "原请求", "api")
        self.assertEqual(self.read_peer("history_final"), WorkerOutput("result", "normal final"))
        self.assertEqual(self.tools.recoveries, [])

    def test_ended_turn_without_persisted_request_stays_unresolved(self):
        self.assertIsNone(self.read_peer("history_interrupted"))
        self.tools.pending = {"kind": "repository_request"}
        with self.assertRaises(BackendError):
            self.read_peer("history_interrupted")

    def test_resume_uses_persisted_tool_table_without_resending_definitions(self):
        self.run_peer()
        self.task["runId"] = "run-b"
        output = self.run_peer(session="tool-session")
        payload = json.loads(json.loads(output.text)[0]["contentItems"][0]["text"])
        self.assertEqual(payload["runId"], "run-b")

    def test_changed_or_unrecorded_tool_definitions_refuse_resume_before_start(self):
        with patch.object(self.worker, "_connection") as connect:
            with self.assertRaisesRegex(BackendError, "缺少 SA 工具登记"):
                self.worker.run_turn(self.task, "继续", "unknown-session", lambda *ids: None)
            connect.assert_not_called()
        self.run_peer()
        self.tools.specs[0] = {**DEFINITION, "description": "变化后的定义"}
        with patch.object(self.worker, "_connection") as connect:
            with self.assertRaisesRegex(BackendError, "工具定义已变化"):
                self.worker.run_turn(self.task, "继续", "tool-session", lambda *ids: None)
            connect.assert_not_called()

    def test_tool_enabled_session_cannot_resume_as_text_only_or_another_task(self):
        self.run_peer()
        self.worker.set_tools(None)
        with self.assertRaisesRegex(BackendError, "工具定义已变化"):
            self.worker.run_turn(self.task, "继续", "tool-session", lambda *ids: None)
        self.worker.set_tools(self.tools)
        self.task = {**self.task, "id": "another-task"}
        with self.assertRaisesRegex(BackendError, "任务或工具定义已变化"):
            self.worker.run_turn(self.task, "继续", "tool-session", lambda *ids: None)

    def test_invalid_definition_fails_before_starting_process(self):
        for spec in ({"name": "workspace_read"}, {**DEFINITION, "type": "namespace"}):
            self.tools.specs = [spec]
            with patch.object(self.worker, "_connection") as connect:
                with self.assertRaisesRegex(BackendError, "function 类型"):
                    self.worker.run_turn(self.task, "继续", None, lambda *ids: None)
                connect.assert_not_called()


if __name__ == "__main__":
    unittest.main()
