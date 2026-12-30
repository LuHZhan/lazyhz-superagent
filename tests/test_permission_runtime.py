"""Permission interpretation uses a separate real stdio boundary, without a model."""

import copy
import json
import sys
import tempfile
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from sa.errors import BackendError
from sa.workers.codex import CodexWorkerRuntime
from sa.workers.permissions import (
    permission_context,
    permission_schema,
    validate_interpretation,
)
from sa.workers.runtime import DeliveryUncertain, WorkerOutput
from tests.test_siwc_runtime import FakeAuth

CONTEXT = {
    "messages": [{"id": "event:1", "text": "前端已有修改保持不动"}],
    "repositories": [
        {"id": "web", "role": "frontend", "description": "前端"},
        {"id": "api", "role": "backend", "description": "后端"},
    ],
    "current": [
        {"repository_id": "web", "read": "allow", "write": "allow"},
        {"repository_id": "api", "read": "allow", "write": "ask"},
    ],
}
INTENT = {
    "decisions": [
        {
            "message_id": "event:1",
            "changes": [
                {"repository_id": "web", "read": "keep", "write": "deny", "evidence": "前端已有修改保持不动"},
            ],
            "question": "",
        }
    ]
}

PEER = r"""
import json, pathlib, sys, uuid
mode, folder = sys.argv[1:]
folder = pathlib.Path(folder)
session, turn = 'permission-' + uuid.uuid4().hex, 'turn-' + uuid.uuid4().hex
answer = {'decisions':[{'message_id':'event:1','changes':[
    {'repository_id':'web','read':'keep','write':'deny','evidence':'前端已有修改保持不动'}],'question':''}]}
def write(value):
    print(json.dumps(value), flush=True)
def reply(value):
    write({'id':msg['id'], 'result':value})
def complete():
    write({'method':'item/completed','params':{'threadId':session,'turnId':turn,
          'item':{'type':'agentMessage','phase':'final_answer','text':json.dumps(answer)}}})
    write({'method':'turn/completed','params':{'threadId':session,'turn':{'id':turn,'status':'completed'}}})
for line in sys.stdin:
    msg = json.loads(line)
    method, params = msg.get('method'), msg.get('params', {})
    with (folder/'protocol.jsonl').open('a') as stream:
        stream.write(json.dumps({'method':method,'params':params})+'\n')
    if method == 'initialize':
        assert 'capabilities' not in params
        reply({})
    elif method == 'initialized':
        pass
    elif method == 'account/read':
        raise AssertionError('SIWC does not read desktop authentication')
    elif method == 'thread/start':
        assert 'dynamicTools' not in params and 'threadId' not in params
        assert params['approvalPolicy']=='never' and params['sandbox']=='read-only'
        assert '独立的权限意图解析步骤' in params['developerInstructions']
        reply({'thread':{'id':session},'modelProvider':'openai_chatgpt_plan'})
    elif method == 'mcpServerStatus/list':
        reply({'data':[{'name':'untrusted'}] if mode=='mcp' else []})
    elif method == 'turn/start':
        context=json.loads(params['input'][0]['text'])
        assert set(context)=={'messages','repositories','current'}
        assert 'BUG-SECRET' not in json.dumps(params)
        assert 'execution-session' not in json.dumps(params)
        assert params['outputSchema']['properties']['decisions']['items']['properties']['message_id']['enum']==['event:1']
        assert params['threadId']==session
        if mode=='bad-output': answer['decisions'][0]['changes'][0]['evidence']='invented'
        history={'id':session,'modelProvider':'openai_chatgpt_plan','turns':[
            {'id':turn,'status':'completed','itemsView':'full','items':[
                {'type':'agentMessage','phase':'final_answer','text':json.dumps(answer)}]}]}
        (folder/'history.json').write_text(json.dumps(history))
        if mode=='disconnect-before-ack': sys.exit(0)
        reply({'turn':{'id':turn}})
        if mode=='disconnect-after-ack': sys.exit(0)
        if mode in ('401','403','429'):
            write({'method':'error','params':{'error':{'httpStatusCode':int(mode)}}})
        elif mode=='illicit-tool':
            write({'id':99,'method':'item/tool/call','params':{'threadId':session,'turnId':turn,
                'callId':'x','tool':'workspace_read','arguments':{'path':'secret'}}})
        else:
            complete()
    elif msg.get('id')==99 and method is None:
        assert msg['result']['success'] is False
        complete()
    elif method=='thread/read':
        history=json.loads((folder/'history.json').read_text())
        assert params=={'threadId':history['id'],'includeTurns':True}
        if mode=='wrong-thread': history['id']='foreign'
        if mode=='wrong-provider': history['modelProvider']='other'
        if mode=='incomplete': history['turns'][0]['status']='inProgress'
        if mode=='summarized': history['turns'][0]['itemsView']='summary'
        if mode=='duplicate': history['turns'].append(history['turns'][0])
        reply({'thread':history})
    else:
        raise AssertionError(msg)
"""


class PermissionValidationTests(unittest.TestCase):
    def test_valid_write_restriction_preserves_read_and_does_not_mutate_input(self):
        self.assertEqual(validate_interpretation(CONTEXT, INTENT), INTENT)
        self.assertEqual(CONTEXT["current"][0]["write"], "allow")
        schema = permission_schema(CONTEXT)
        self.assertEqual(
            schema["properties"]["decisions"]["items"]["properties"]["changes"]["items"]["properties"]["repository_id"][
                "enum"
            ],
            ["web", "api"],
        )

    def test_rejects_mismatched_message_repo_and_invented_evidence(self):
        invalid = []
        for key, value in (("repository_id", "outside"), ("evidence", "批准写入"), ("read", "root"), ("write", [])):
            intent = copy.deepcopy(INTENT)
            intent["decisions"][0]["changes"][0][key] = value
            invalid.append(intent)
        intent = copy.deepcopy(INTENT)
        intent["decisions"][0]["message_id"] = "other"
        invalid.append(intent)
        for intent in invalid:
            with self.subTest(intent=intent), self.assertRaises(ValueError):
                validate_interpretation(CONTEXT, intent)

    def test_each_message_and_repository_appear_at_most_once(self):
        duplicated = copy.deepcopy(INTENT)
        duplicated["decisions"][0]["changes"] *= 2
        with self.assertRaises(ValueError):
            validate_interpretation(CONTEXT, duplicated)
        for decisions in ([], INTENT["decisions"] * 2):
            with self.assertRaises(ValueError):
                validate_interpretation(CONTEXT, {"decisions": decisions})

    def test_read_denial_cannot_preserve_write_and_ambiguity_needs_question(self):
        for read, write in (("deny", "keep"), ("deny", "allow"), ("ask", "deny")):
            intent = copy.deepcopy(INTENT)
            intent["decisions"][0]["changes"][0].update(read=read, write=write)
            with self.subTest(read=read, write=write), self.assertRaises(ValueError):
                validate_interpretation(CONTEXT, intent)
        intent = copy.deepcopy(INTENT)
        intent["decisions"][0]["changes"][0].update(read="deny", write="deny")
        self.assertEqual(validate_interpretation(CONTEXT, intent), intent)

    def test_context_never_accepts_work_material_and_clarification_must_match(self):
        with self.assertRaises(ValueError):
            permission_context(CONTEXT | {"description": "BUG-SECRET"})
        context = CONTEXT | {"clarifications": [{"message_id": "event:1", "question": "哪个仓库？"}]}
        self.assertEqual(permission_context(context), context)
        with self.assertRaises(ValueError):
            permission_context(CONTEXT | {"clarifications": [{"message_id": "foreign", "question": "哪个仓库？"}]})


class PermissionRuntimeTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.auth = FakeAuth()
        self.tools = Mock()
        self.worker = CodexWorkerRuntime(
            sys.executable, self.root / "home", self.root / "work", self.tools, auth=self.auth, model="test-model"
        )
        self.addCleanup(self.worker.close)
        self.task = {
            "id": "task-a",
            "threadId": "execution-session",
            "description": "BUG-SECRET",
            "instruction": "BUG-SECRET",
            "messages": [{"text": "BUG-SECRET"}],
        }
        self.saved = []

    def command(self, mode):
        return [sys.executable, "-u", "-c", PEER, mode, str(self.root)]

    def interpret(self, mode="ok"):
        with patch.object(self.worker, "_argv", return_value=self.command(mode)) as argv:
            result = self.worker.interpret_permissions(self.task, CONTEXT, lambda *ids: self.saved.append(ids))
            argv.assert_called_once_with(permission_only=True)
            return result

    def history(self, mode="ok"):
        session, turn = self.saved[-1]
        with patch.object(self.worker, "_argv", return_value=self.command(mode)):
            return self.worker.read_permissions(self.task, session, turn)

    def methods(self):
        return [json.loads(line)["method"] for line in (self.root / "protocol.jsonl").read_text().splitlines()]

    def test_fresh_thread_no_work_context_no_tools_and_read_only_recovery(self):
        self.assertEqual(self.interpret(), INTENT)
        first = self.saved[-1]
        self.assertEqual(self.saved[-2], (first[0],))
        self.assertEqual(self.history(), INTENT)
        self.assertEqual(self.interpret(), INTENT)
        self.assertNotEqual(first[0], self.saved[-1][0])
        self.assertNotIn("thread/resume", self.methods())
        self.assertEqual(self.methods().count("turn/start"), 2)
        self.assertEqual(self.methods().count("thread/read"), 1)
        self.assertIs(self.worker.tools, self.tools)
        self.tools.definitions.assert_not_called()
        self.tools.call.assert_not_called()
        self.tools.finish_turn.assert_not_called()

    def test_permission_flags_disable_host_and_automatic_project_instructions(self):
        args = self.worker._argv(permission_only=True)
        self.assertEqual(args[args.index("code_mode_host") - 1], "--disable")
        self.assertIn("project_doc_max_bytes=0", args)
        self.assertIn("memories={use_memories=false,generate_memories=false,dedicated_tools=false}", args)
        self.assertIn("mcp_servers={}", args)
        normal = self.worker._argv()
        self.assertEqual(normal[normal.index("code_mode_host") - 1], "--enable")
        self.assertNotIn("project_doc_max_bytes=0", normal)

    def test_execution_turn_carries_permission_and_requested_access_separately(self):
        self.tools.definitions.return_value = []
        task = self.task | {
            "issue": "123",
            "title": "BUG",
            "repositoryCatalog": CONTEXT["repositories"],
            "permissions": [{"repositoryId": "web", "read": "allow", "write": "deny"}],
            "repositoryRequests": [
                {"repositoryId": "web", "status": "ready", "access": "write", "grantedAccess": "read"}
            ],
        }
        rpc = Mock(account="test-account", check_auth=None)
        rpc.rpc = AsyncMock(
            side_effect=[
                {"thread": {"id": "execution-new"}, "modelProvider": self.worker.provider},
                {"data": []},
                {"turn": {"id": "turn-new"}},
            ]
        )
        rpc.output = AsyncMock(return_value=WorkerOutput("result", "已读取，未修改"))

        @asynccontextmanager
        async def connection():
            yield rpc

        with patch.object(self.worker, "_connection", connection):
            self.worker.run_turn(task, "继续修", None, lambda *ids: None)
        snapshot = json.loads(rpc.rpc.call_args_list[2].args[1]["input"][0]["text"])
        self.assertEqual(snapshot["permissions"], task["permissions"])
        self.assertEqual(snapshot["repositoryRequests"], task["repositoryRequests"])
        self.assertEqual(snapshot["instruction"], "继续修")

    def test_unregistered_tool_cannot_use_execution_worker_handler(self):
        self.assertEqual(self.interpret("illicit-tool"), INTENT)
        self.tools.call.assert_not_called()

    def test_mcp_is_rejected_before_sending_permission_input(self):
        with self.assertRaisesRegex(BackendError, "MCP"):
            self.interpret("mcp")
        self.assertNotIn("turn/start", self.methods())
        self.assertEqual(self.saved, [])

    def test_lost_response_keeps_attempt_and_history_recovers_without_resend(self):
        with self.assertRaises(DeliveryUncertain):
            self.interpret("disconnect-after-ack")
        self.assertEqual(len(self.saved[-1]), 2)
        self.assertEqual(self.history(), INTENT)
        self.assertEqual(self.methods().count("turn/start"), 1)

    def test_loss_before_ack_and_invalid_intent_are_not_silently_retried(self):
        for mode in ("disconnect-before-ack", "bad-output"):
            with self.subTest(mode=mode), self.assertRaises(DeliveryUncertain):
                self.interpret(mode)
        self.assertEqual(self.methods().count("turn/start"), 2)

    def test_history_requires_exact_thread_turn_and_full_terminal_items(self):
        self.interpret()
        for mode in ("wrong-thread", "wrong-provider", "incomplete", "summarized", "duplicate"):
            with self.subTest(mode=mode):
                self.assertIsNone(self.history(mode))
        self.assertEqual(self.methods().count("turn/start"), 1)

    def test_foreign_task_or_account_cannot_read_permission_history(self):
        self.interpret()
        session, turn = self.saved[-1]
        with self.assertRaisesRegex(BackendError, "不属于当前任务"):
            self.worker.read_permissions(self.task | {"id": "other"}, session, turn)
        self.auth.subject = "other-account"
        with self.assertRaisesRegex(BackendError, "账号或任务不匹配"):
            self.history()
        self.assertNotIn("thread/read", self.methods())

    def test_authoritative_auth_error_stops_later_calls_without_replay(self):
        with self.assertRaises(DeliveryUncertain):
            self.interpret("403")
        self.assertEqual(self.auth.blocked, "access_denied")
        with self.assertRaises(BackendError):
            self.interpret()
        self.assertEqual(self.methods().count("turn/start"), 1)

    def test_extra_context_fails_before_model_access(self):
        with self.assertRaises(ValueError):
            self.worker.interpret_permissions(self.task, CONTEXT | {"history": []}, lambda *ids: None)
        self.assertEqual(self.auth.calls, 0)


if __name__ == "__main__":
    unittest.main()
