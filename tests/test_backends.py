import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from sa.errors import BackendError
from sa.routing.deepseek import DeepSeekRouter
from sa.routing.router import RoutingDecision
from sa.workers.codex import CodexWorkerRuntime
from sa.workers.runtime import DeliveryUncertain, WorkerOutput


class RouterTests(unittest.TestCase):
    @patch("sa.routing.deepseek.http.client.HTTPSConnection")
    def test_validates_target_and_sends_only_routing_fields(self, connect):
        response = connect.return_value.getresponse.return_value
        response.status = 200
        decision = {"action": "existing", "task_id": "task-A", "summary": "补充材料"}
        response.read.return_value = json.dumps(
            {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(decision)}}]}
        ).encode()
        router = DeepSeekRouter("test-key")
        event = SimpleNamespace(title="读档失败", content="补充同一任务", description="PRIVATE BODY")
        candidates = [{"id": "task-A", "title": "读档失败", "messages": ["PRIVATE CHAT"]}]
        self.assertEqual(router.route(event, candidates), RoutingDecision("existing", "task-A", "补充材料"))
        request = connect.return_value.request.call_args.args
        self.assertEqual(request[:2], ("POST", "/chat/completions"))
        payload = json.loads(request[2])
        self.assertEqual(payload["response_format"], {"type": "json_object"})
        self.assertEqual(payload["thinking"], {"type": "enabled"})
        self.assertGreater(payload["max_tokens"], 800)
        self.assertNotIn("PRIVATE", payload["messages"][1]["content"])
        with self.assertRaisesRegex(BackendError, "分派决定无效"):
            router.route(event, [])
        response.status = 429
        with self.assertRaisesRegex(BackendError, "HTTP 429"):
            router.route(event, [])

    @patch("sa.routing.deepseek.http.client.HTTPSConnection")
    def test_reads_the_saved_thinking_preference_for_each_request(self, connect):
        response = connect.return_value.getresponse.return_value
        response.status = 200
        response.read.return_value = json.dumps(
            {
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {
                            "content": json.dumps({"action": "new", "task_id": None, "summary": "新任务"}),
                            "reasoning_content": "separate reasoning field",
                        },
                    }
                ]
            }
        ).encode()
        enabled = False
        router = DeepSeekRouter("test-key", thinking_enabled=lambda: enabled)
        event = SimpleNamespace(title="标题", content="新任务")
        router.route(event, [])
        payload = json.loads(connect.return_value.request.call_args.args[2])
        self.assertEqual(payload["thinking"], {"type": "disabled"})
        self.assertEqual(payload["max_tokens"], 800)
        enabled = True
        router.route(event, [])
        payload = json.loads(connect.return_value.request.call_args.args[2])
        self.assertEqual(payload["thinking"], {"type": "enabled"})


# A standalone stdio peer tests the actual framing, ordering and EOF paths without login.
PEER = r"""
import json, os, sys
mode = sys.argv[1]
provider = sys.argv[2] if len(sys.argv) > 2 else 'openai'
def write(obj):
    print(json.dumps(obj), flush=True)
def reply(obj):
    write({'id': msg['id'], 'result': obj})
for line in sys.stdin:
    msg = json.loads(line)
    method, params = msg.get('method'), msg.get('params', {})
    if method == 'initialize':
        assert 'DEEPSEEK_API_KEY' not in os.environ and 'CODING_TOKEN' not in os.environ
        assert params['clientInfo']['title'] == 'LazyHz SuperAgent'
        reply({})
    elif method == 'initialized':
        continue
    elif method == 'account/read':
        reply({'account': None if mode == 'unsigned' else {'type': 'chatgpt'}})
    elif method == 'thread/read':
        assert params == {'threadId': 'native-1', 'includeTurns': True}
        content = 'bad' if mode == 'history_invalid' else '{"kind":"result","text":"confirmed"}'
        if mode == 'history_repository':
            content = json.dumps({'kind': 'repository_request', 'text': 'server returns no result', 'repository_id': 'api'})
        turn = {'id':'turn-1', 'items':[{'type':'agentMessage','text':content,'phase':'final_answer'}],
                'status': 'inProgress' if mode == 'history_running' else 'completed',
                'itemsView': 'summary' if mode == 'history_summary' else 'full'}
        reply({'thread': {'id': 'wrong' if mode == 'history_wrong' else 'native-1', 'modelProvider':provider, 'turns':[turn]}})
    elif method in ('thread/start', 'thread/resume'):
        assert not mode.startswith('history')
        assert params['approvalPolicy'] == 'never' and params['sandbox'] == 'read-only'
        assert params['modelProvider'] == provider
        resumed = method.endswith('resume')
        session = 'wrong' if mode == 'mismatch' else params.get('threadId', 'native-1')
        reply({'thread': {'id': session}, 'modelProvider': provider})
    elif method == 'mcpServerStatus/list':
        reply({'data': [{'name': 'unexpected'}] if mode == 'mcp' else []})
    elif method == 'turn/start':
        assert params['threadId'] == session
        text = params['input'][0]['text']
        if mode == 'crash':
            sys.exit(0)
        answer = {'kind': 'result' if resumed else 'question',
                  'text': text if resumed else json.loads(text)['description']}
        if mode == 'repository':
            snapshot = json.loads(text)
            assert snapshot['repositoryCatalog'] == [{'id': 'web', 'description': 'browser'}, {'id': 'api', 'description': 'server'}]
            assert snapshot['repositoryRequests'] == [{'repositoryId': 'web', 'status': 'ready',
                                                       'access': 'write', 'grantedAccess': 'read'}]
            assert snapshot['permissions'] == [{'repositoryId': 'web', 'read': 'allow', 'write': 'deny'}]
            assert params['outputSchema']['properties']['repository_id']['enum'] == [None, 'web', 'api']
            assert 'PRIVATE_PATH' not in text
            answer = {'kind': 'repository_request', 'text': 'server returns no result', 'repository_id': 'api'}
        def item(turn, text):
            write({'method':'item/completed','params':{'threadId':session,'turnId':turn,
                   'item':{'type':'agentMessage','text':text}}})
        item('turn-1', json.dumps(answer))
        item('older-turn', 'ignore me')
        reply({'turn': {'id': 'turn-1'}})
        status = mode if mode in ('interrupted', 'failed') else 'completed'
        write({'method':'turn/completed','params':{'threadId':session,'turn':{'id':'turn-1','status':status}}})
"""


class CodexTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        root = Path(self.directory.name)
        self.worker = CodexWorkerRuntime(sys.executable, root / "home", root / "work")
        self.addCleanup(self.worker.close)
        self.task = {"id": "a", "issue": "1", "title": "BUG", "description": "现场信息"}

    def run_peer(self, mode, session, save):
        with patch.object(self.worker, "_argv", return_value=[sys.executable, "-u", "-c", PEER, mode]):
            return self.worker.run_turn(self.task, "新材料", session, save)

    @patch.dict(os.environ, {"CODING_TOKEN": "private", "DEEPSEEK_API_KEY": "private"})
    def test_resume_and_correlate_out_of_order_events(self):
        sessions = []

        def record(*ids):
            sessions.append(ids)

        first = self.run_peer("ok", None, record)
        self.assertEqual((first.kind, first.text), ("question", "现场信息"))
        second = self.run_peer("ok", sessions[0][0], record)
        self.assertEqual((second.kind, second.text), ("result", "新材料"))
        self.assertEqual(sessions, [("native-1",), ("native-1", "turn-1")] * 2)

    def test_registered_repository_request_and_history_use_same_contract(self):
        self.task.update(
            {
                "repositoryCatalog": [
                    {"id": "web", "description": "browser", "clone": "PRIVATE_PATH"},
                    {"id": "api", "description": "server"},
                ],
                "repositoryRequests": [
                    {
                        "repositoryId": "web",
                        "status": "ready",
                        "path": "PRIVATE_PATH",
                        "access": "write",
                        "grantedAccess": "read",
                    }
                ],
                "permissions": [{"repositoryId": "web", "read": "allow", "write": "deny"}],
            }
        )
        expected = WorkerOutput("repository_request", "server returns no result", "api")
        self.assertEqual(self.run_peer("repository", "native-1", lambda *ids: None), expected)
        command = [sys.executable, "-u", "-c", PEER, "history_repository"]
        with patch.object(self.worker, "_argv", return_value=command):
            self.assertEqual(self.worker.read_turn(self.task, "native-1", "turn-1"), expected)

    def test_failed_preflight_never_delivers(self):
        for mode, session in [("unsigned", None), ("mismatch", "native-1"), ("mcp", None)]:
            with self.subTest(mode=mode), self.assertRaises(BackendError) as caught:
                self.run_peer(mode, session, lambda _: self.fail("尚未通过执行预检"))
            self.assertNotIsInstance(caught.exception, DeliveryUncertain)

    def test_lost_turn_result_preserves_native_id(self):
        sessions = []
        with self.assertRaises(DeliveryUncertain):
            self.run_peer("crash", None, sessions.append)
        self.assertEqual(sessions, ["native-1"])

    def test_failure_after_turn_ack_is_not_a_retryable_rejection(self):
        for status in ("failed", "interrupted"):
            with self.subTest(status=status):
                saved = []
                with self.assertRaisesRegex(DeliveryUncertain, "Codex 已接收输入"):
                    self.run_peer(status, None, lambda *ids, saved=saved: saved.append(ids))
                self.assertEqual(saved[-1], ("native-1", "turn-1"))

    def test_read_turn_requires_confirmed_native_ids_and_complete_history(self):
        def read(mode, turn_id):
            args = [sys.executable, "-u", "-c", PEER, mode]
            with patch.object(self.worker, "_argv", return_value=args):
                return self.worker.read_turn(self.task, "native-1", turn_id)

        self.assertEqual(read("history_ok", "turn-1").text, "confirmed")
        self.assertIsNone(read("history_ok", "other-turn"))
        for mode in ("history_running", "history_summary", "history_wrong"):
            with self.subTest(mode=mode):
                self.assertIsNone(read(mode, "turn-1"))
        with self.assertRaises(BackendError):
            read("history_invalid", "turn-1")
