"""Exercise the real stdio boundary without using a real account or model."""

import os
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from sa.errors import BackendError
from sa.workers.codex import CodexWorkerRuntime
from sa.workers.codex_protocol import AccessBlocked, get_auth_problem
from sa.workers.runtime import DeliveryUncertain


class FakeAuth:
    def __init__(self):
        self.token = "test-access-token-1"
        self.registration = "test-client-1"
        self.subject = "test-subject-1"
        self.blocked = None
        self.calls = 0
        self.epoch = 1

    def access(self):
        self.calls += 1
        if self.blocked:
            raise BackendError("授权已暂停")
        return SimpleNamespace(
            access_token=self.token,
            registration_id=self.registration,
            subject=self.subject,
            authorization_epoch=self.epoch,
        )

    def suspend(self, reason):
        self.blocked = reason

    def check_active(self, registration, subject, epoch):
        if self.blocked or (registration, subject, epoch) != (self.registration, self.subject, self.epoch):
            raise BackendError("授权已暂停或变化")


PEER = r"""
import json, os, sys
mode, log = sys.argv[1:3]
provider = 'openai_chatgpt_plan'
def write(value):
    print(json.dumps(value), flush=True)
def reply(value):
    write({'id': msg['id'], 'result': value})
for line in sys.stdin:
    msg = json.loads(line)
    method, params = msg.get('method'), msg.get('params', {})
    with open(log, 'a', encoding='utf-8') as stream:
        stream.write(method + '\n')
    if method == 'initialize':
        assert params['clientInfo']['name'] == 'lazyhz-superagent'
        assert os.environ['ACCESS_TOKEN'].startswith('test-access-token-')
        assert not any(k in os.environ for k in ['REFRESH_TOKEN', 'OPENAI_API_KEY', 'CODING_TOKEN', 'DEEPSEEK_API_KEY'])
        reply({})
    elif method == 'initialized':
        continue
    elif method == 'account/read':
        raise AssertionError('SIWC must not use CLI managed authentication')
    elif method in ('thread/start', 'thread/resume'):
        assert params['modelProvider'] == provider
        assert params['approvalPolicy'] == 'never'
        assert params['sandbox'] == 'read-only'
        assert params['model'] == 'test-model'
        assert 'test-access-token' not in json.dumps(params)
        if mode == 'rpc403':
            write({'id': msg['id'], 'error': {'code': -32000, 'message': 'SENSITIVE BODY',
                  'data': {'httpStatusCode':403}}})
            continue
        reply({'thread': {'id':'native-siwc'}, 'modelProvider': 'openai' if mode == 'wrong-provider' else provider})
    elif method == 'mcpServerStatus/list':
        reply({'data':[]})
    elif method == 'thread/read':
        reply({'thread': {'id':'native-siwc', 'modelProvider':provider, 'turns':[
            {'id':'turn-siwc','status':'completed','items':[
                {'type':'agentMessage','text':'{"kind":"result","text":"history"}'}]}]}})
    elif method == 'turn/start':
        assert 'test-access-token' not in json.dumps(params)
        if mode == 'high':
            assert params['effort'] == 'high'
        else:
            assert 'effort' not in params
        reply({'turn': {'id':'turn-siwc'}})
        if mode == 'hold':
            continue
        if mode in ('401', '403', '429'):
            write({'method':'error', 'params': {'threadId':'native-siwc','turnId':'turn-siwc',
                'willRetry': True, 'error': {'message':'SENSITIVE BODY',
                'codexErrorInfo': {'httpConnectionFailed': {'httpStatusCode':int(mode)}}}}})
            continue
        if mode == 'terminal-limit':
            write({'method':'turn/completed','params':{'threadId':'native-siwc','turn':{
                'id':'turn-siwc','status':'failed','error':{'message':'SENSITIVE BODY',
                'codexErrorInfo':'usageLimitExceeded'}}}})
            continue
        write({'method':'item/completed','params':{'threadId':'native-siwc','turnId':'turn-siwc',
            'item':{'type':'agentMessage','text':'{"kind":"result","text":"success"}'}}})
        write({'method':'turn/completed','params':{'threadId':'native-siwc','turn':{
            'id':'turn-siwc','status':'completed'}}})
"""


class SiwcRuntimeTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.auth = FakeAuth()
        self.worker = CodexWorkerRuntime(
            sys.executable, self.root / "home", self.root / "work", auth=self.auth, model="test-model"
        )
        self.addCleanup(self.worker.close)
        self.task = {"id": "task-a", "issue": "123", "title": "test", "description": "sample"}
        self.log = self.root / "methods.log"

    def run_peer(self, mode="ok", session=None, save=lambda *ids: None):
        with patch.object(self.worker, "_argv", return_value=[sys.executable, "-u", "-c", PEER, mode, str(self.log)]):
            return self.worker.run_turn(self.task, "continue", session, save)

    def methods(self):
        return self.log.read_text().splitlines() if self.log.exists() else []

    @patch.dict(
        os.environ,
        {
            "REFRESH_TOKEN": "never-pass",
            "OPENAI_API_KEY": "never-pass",
            "CODING_TOKEN": "never-pass",
            "DEEPSEEK_API_KEY": "never-pass",
        },
    )
    def test_siwc_runs_without_cli_auth_and_rotates_token_on_resume(self):
        self.assertEqual(self.run_peer().text, "success")
        self.auth.token = "test-access-token-2"
        self.assertEqual(self.run_peer(session="native-siwc").text, "success")
        self.assertNotIn("account/read", self.methods())
        self.assertEqual(self.methods().count("thread/resume"), 1)
        self.assertEqual(self.auth.calls, 2)
        for path in self.worker.home.rglob("*.json"):
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("test-access-token", text)
            self.assertNotIn("test-subject", text)

    def test_effort_on_resume(self) -> None:
        """新线程与恢复的线程都向 App Server 显式传递推理强度。"""
        self.worker = CodexWorkerRuntime(
            sys.executable,
            self.root / "high-home",
            self.root / "high-work",
            auth=self.auth,
            model="test-model",
            reasoning_effort="high",
        )
        self.addCleanup(self.worker.close)
        self.assertEqual(self.run_peer(mode="high").text, "success")
        self.assertEqual(self.run_peer(mode="high", session="native-siwc").text, "success")

    def test_public_ontology_isolation(self) -> None:
        """公共建模禁用仓库指令和记忆，普通 Worker 仍走原通道。"""
        self.task["ontologyBuild"] = "domain"
        with patch.object(
            self.worker,
            "_argv",
            return_value=[
                sys.executable,
                "-u",
                "-c",
                PEER,
                "ok",
                str(self.log),
            ],
        ) as arguments:
            self.assertEqual(self.worker.run_turn(self.task, "model", None, lambda *_: None).text, "success")
            arguments.assert_called_once_with(permission_only=True)
        flags = self.worker._argv(permission_only=True)
        self.assertIn("project_doc_max_bytes=0", flags)
        self.assertTrue(any("use_memories=false" in arg for arg in flags))

    def test_project_build_turn_timeout(self) -> None:
        """只有项目 Builder 能使用较长的单轮时限。"""
        import asyncio

        for phase, expected in [(None, 300), ("domain", 300), ("project", 900)]:
            self.task["ontologyBuild"] = phase
            with self.subTest(phase=phase), patch("sa.workers.codex.asyncio.timeout", wraps=asyncio.timeout) as limit:
                self.assertEqual(self.run_peer().text, "success")
                limit.assert_any_call(expected)

    def test_provider_is_official_and_disables_retries(self):
        args = self.worker._argv()
        self.assertEqual(args[1:4], ["app-server", "--listen", "stdio://"])
        provider = next(value for value in args if value.startswith("model_providers.openai_chatgpt_plan="))
        for expected in (
            'base_url="https://api.openai.com/v1"',
            'env_key="ACCESS_TOKEN"',
            'wire_api="responses"',
            "requires_openai_auth=false",
            "supports_websockets=false",
            "request_max_retries=0",
            "stream_max_retries=0",
        ):
            self.assertIn(expected, provider)
        self.assertNotIn("test-access-token", " ".join(args))
        self.assertNotIn("ACCESS_TOKEN", self.worker._process._environment())

    def test_unknown_or_wrong_provider_fails_without_turn(self):
        with self.assertRaisesRegex(BackendError, "provider"):
            self.run_peer("wrong-provider")
        self.assertNotIn("turn/start", self.methods())

    def test_account_switch_cannot_resume_an_existing_session(self):
        self.run_peer()
        self.auth.subject = "different-subject"
        with self.assertRaisesRegex(BackendError, "账号或任务不匹配"):
            self.run_peer(session="native-siwc")
        self.assertEqual(self.methods().count("turn/start"), 1)
        self.assertNotIn("thread/resume", self.methods())

    def test_missing_binding_cannot_migrate_legacy_session(self):
        with self.assertRaisesRegex(BackendError, "缺少 SIWC 账号绑定"):
            self.run_peer(session="unregistered")
        self.assertNotIn("thread/resume", self.methods())

    def test_history_is_available_only_for_the_bound_account(self):
        self.run_peer()
        args = [sys.executable, "-u", "-c", PEER, "ok", str(self.log)]
        with patch.object(self.worker, "_argv", return_value=args):
            self.assertEqual(self.worker.read_turn(self.task, "native-siwc", "turn-siwc").text, "history")
            self.auth.registration = "different-client"
            with self.assertRaisesRegex(BackendError, "账号或任务不匹配"):
                self.worker.read_turn(self.task, "native-siwc", "turn-siwc")
        self.assertEqual(self.methods().count("thread/read"), 1)

    def test_provider_auth_and_limit_errors_block_future_requests_without_replay(self):
        for mode, reason in (
            ("401", "auth_required"),
            ("403", "access_denied"),
            ("429", "rate_limited"),
            ("terminal-limit", "rate_limited"),
        ):
            with self.subTest(mode=mode):
                # New Worker represents a fresh app lifetime; no test clears a real gate.
                self.worker.close()
                self.auth = FakeAuth()
                self.worker = CodexWorkerRuntime(
                    sys.executable,
                    self.root / mode / "home",
                    self.root / mode / "work",
                    auth=self.auth,
                    model="test-model",
                )
                self.addCleanup(self.worker.close)
                previous = self.methods().count("turn/start")
                saved = []
                with self.assertRaises(DeliveryUncertain) as error:
                    self.run_peer(mode, save=lambda *ids, saved=saved: saved.append(ids))
                self.assertNotIn("SENSITIVE", str(error.exception))
                self.assertIn(reason, str(error.exception))
                self.assertIn("原输入不会自动重发", str(error.exception))
                if reason == "rate_limited":
                    self.assertIn("订阅额度受到限制", str(error.exception))
                    self.assertIn("OpenAI Usage", str(error.exception))
                self.assertEqual(saved[-1], ("native-siwc", "turn-siwc"))
                self.assertEqual(self.auth.blocked, reason)
                with patch("sa.workers.codex_process.asyncio.create_subprocess_exec") as spawn:
                    with self.assertRaises(BackendError):
                        self.worker.run_turn(self.task, "retry", "native-siwc", lambda *ids: None)
                    spawn.assert_not_called()
                self.assertEqual(self.methods().count("turn/start"), previous + 1)

    def test_rpc_forbidden_is_blocked_before_turn_delivery(self):
        with self.assertRaises(BackendError) as error:
            self.run_peer("rpc403")
        self.assertNotIsInstance(error.exception, DeliveryUncertain)
        self.assertNotIn("SENSITIVE", str(error.exception))
        self.assertIn("access_denied", str(error.exception))
        self.assertEqual(self.auth.blocked, "access_denied")
        self.assertNotIn("turn/start", self.methods())

    def test_unknown_access_reason_never_becomes_provider_error_text(self):
        error = AccessBlocked("SENSITIVE provider body")
        self.assertEqual(error.reason, "access_blocked")
        self.assertNotIn("SENSITIVE", str(error))

    def test_permission_limit_after_delivery_retains_reason_and_native_ids(self):
        self.worker = CodexWorkerRuntime(
            sys.executable,
            self.root / "perm-home",
            self.root / "perm-work",
            auth=self.auth,
            model="test-model",
            reasoning_effort="high",
        )
        self.addCleanup(self.worker.close)
        context = {
            "messages": [{"id": "event:1", "text": "只读前端"}],
            "repositories": [{"id": "web", "role": "frontend", "description": "前端"}],
            "current": [{"repository_id": "web", "read": "allow", "write": "ask"}],
        }
        rpc = Mock(account="test-account", check_auth=None)
        rpc.rpc = AsyncMock(
            side_effect=[
                {"thread": {"id": "permission-native"}, "modelProvider": self.worker.provider},
                {"data": []},
                {"turn": {"id": "permission-turn"}},
            ]
        )
        rpc.output = AsyncMock(side_effect=AccessBlocked("rate_limited"))
        saved = []

        @asynccontextmanager
        async def connection(*, permission_only=False):
            self.assertTrue(permission_only)
            yield rpc

        with patch.object(self.worker, "_connection", connection), self.assertRaises(DeliveryUncertain) as error:
            self.worker.interpret_permissions(self.task, context, lambda *ids: saved.append(ids))
        self.assertIn("rate_limited", str(error.exception))
        self.assertIn("订阅额度受到限制", str(error.exception))
        self.assertIn("原输入不会自动重发", str(error.exception))
        self.assertEqual(saved[-1], ("permission-native", "permission-turn"))
        self.assertEqual(
            [call.args[0] for call in rpc.rpc.call_args_list], ["thread/start", "mcpServerStatus/list", "turn/start"]
        )
        self.assertEqual(rpc.rpc.call_args_list[-1].args[1]["effort"], "high")
        rpc.output.assert_awaited_once()

    def test_interrupted_confirmation_requires_full_input_only_history(self):
        task = self.task | {"threadId": "native-siwc"}
        turn = {
            "id": "interrupted-1",
            "status": "interrupted",
            "itemsView": "full",
            "error": None,
            "items": [{"type": "userMessage", "content": []}],
        }
        thread = {"id": "native-siwc", "modelProvider": self.worker.provider, "turns": [turn]}
        rpc = Mock(account="bound-account")
        rpc.rpc = AsyncMock(return_value={"thread": thread})

        @asynccontextmanager
        async def connection():
            yield rpc

        variants = [
            turn | {"status": "inProgress"},
            turn | {"status": "completed"},
            turn | {"itemsView": "partial"},
            {key: value for key, value in turn.items() if key != "itemsView"},
            turn | {"items": []},
            turn | {"error": {"code": "unknown"}},
        ]
        variants += [
            turn | {"items": turn["items"] + [{"type": kind}]}
            for kind in ("agentMessage", "dynamicToolCall", "reasoning", "unknown")
        ]
        with (
            patch.object(self.worker, "_connection", connection),
            patch.object(type(self.worker._bindings), "check_account") as binding,
        ):
            self.assertTrue(self.worker.confirm_interrupted(task, "native-siwc", "interrupted-1"))
            binding.assert_called_once_with(task, "native-siwc", "bound-account")
            for rejected in variants:
                rpc.rpc.return_value = {"thread": thread | {"turns": [rejected]}}
                self.assertFalse(self.worker.confirm_interrupted(task, "native-siwc", "interrupted-1"))
            for rejected in (
                thread | {"id": "other"},
                thread | {"modelProvider": "other"},
                thread | {"turns": [turn, turn]},
            ):
                rpc.rpc.return_value = {"thread": rejected}
                self.assertFalse(self.worker.confirm_interrupted(task, "native-siwc", "interrupted-1"))
            self.assertTrue(
                all(
                    call.args == ("thread/read", {"threadId": "native-siwc", "includeTurns": True})
                    for call in rpc.rpc.call_args_list
                )
            )
            rpc.rpc.reset_mock()
            self.assertFalse(self.worker.confirm_interrupted(task, "other-session", "interrupted-1"))
            rpc.rpc.assert_not_called()
            binding.side_effect = BackendError("账号或任务不匹配")
            with self.assertRaisesRegex(BackendError, "账号或任务不匹配"):
                self.worker.confirm_interrupted(task, "native-siwc", "interrupted-1")
            rpc.rpc.assert_not_called()

    def test_error_classification_ignores_model_and_tool_text(self):
        misleading = {
            "method": "item/completed",
            "params": {"item": {"type": "agentMessage", "text": "HTTP 429 unauthorized", "httpStatusCode": 429}},
        }
        self.assertIsNone(get_auth_problem(misleading))
        self.assertIsNone(get_auth_problem({"method": "error", "params": {"error": {"message": "HTTP 403"}}}))
        self.assertIsNone(
            get_auth_problem(
                {
                    "method": "error",
                    "params": {"error": {"codexErrorInfo": {"httpConnectionFailed": {"httpStatusCode": 500}}}},
                }
            )
        )

    def test_official_subscription_error_codes_block_without_http_status(self):
        codes = {
            "subscription_sharing_usage_limit_exceeded": "rate_limited",
            "subscription_sharing_invalid_user": "auth_required",
            "subscription_sharing_route_not_supported": "access_denied",
            "chatpass_v2_scope_not_authorized": "access_denied",
            "chatpass_v2_invalid_authorization_context": "access_denied",
        }
        for code, reason in codes.items():
            with self.subTest(code=code):
                self.assertEqual(get_auth_problem({"method": "error", "params": {"error": {"code": code}}}), reason)
                self.assertIsNone(
                    get_auth_problem(
                        {"method": "item/completed", "params": {"item": {"type": "agentMessage", "text": code}}}
                    )
                )

    def test_suspension_stops_another_running_turn(self):
        acknowledged = threading.Event()
        original = self.worker._argv

        def command():
            mode = "hold" if threading.current_thread().name.startswith("other-turn") else "429"
            return [sys.executable, "-u", "-c", PEER, mode, str(self.log)]

        self.worker._argv = command
        self.addCleanup(setattr, self.worker, "_argv", original)
        with ThreadPoolExecutor(max_workers=1, thread_name_prefix="other-turn") as pool:

            def saved(*ids):
                if len(ids) == 2:
                    acknowledged.set()

            first = pool.submit(self.worker.run_turn, self.task, "first", None, saved)
            self.assertTrue(acknowledged.wait(10), "fake peer did not acknowledge the first turn")
            with self.assertRaises(DeliveryUncertain):
                self.worker.run_turn(self.task, "second", None, lambda *ids: None)
            with self.assertRaises(DeliveryUncertain):
                first.result(timeout=10)
        self.assertEqual(self.auth.blocked, "rate_limited")

    def test_external_logout_or_new_login_stops_in_flight_turn(self):
        for change in ("logout", "login"):
            with self.subTest(change=change):
                self.worker.close()
                self.auth = FakeAuth()
                self.worker = CodexWorkerRuntime(
                    sys.executable,
                    self.root / change / "home",
                    self.root / change / "work",
                    auth=self.auth,
                    model="test-model",
                )
                self.addCleanup(self.worker.close)
                acknowledged = threading.Event()

                def saved(*ids, acknowledged=acknowledged):
                    if len(ids) == 2:
                        acknowledged.set()

                args = [sys.executable, "-u", "-c", PEER, "hold", str(self.log)]
                with patch.object(self.worker, "_argv", return_value=args), ThreadPoolExecutor(max_workers=1) as pool:
                    pending = pool.submit(self.worker.run_turn, self.task, "work", None, saved)
                    self.assertTrue(acknowledged.wait(10))
                    if change == "logout":
                        self.auth.blocked = "signed_out"
                    else:
                        self.auth.epoch += 1
                    with self.assertRaises(DeliveryUncertain):
                        pending.result(timeout=10)
                self.assertEqual(self.worker._process._blocked_reason, "auth_changed")

    def test_slow_or_failed_suspension_storage_does_not_delay_stopping_processes(self):
        entered, release = threading.Event(), threading.Event()
        process, loop = object(), Mock()
        self.worker._process._processes[process] = loop
        self.assertFalse(self.worker.auth_restart_required)

        def blocked_storage(reason):
            entered.set()
            release.wait(5)
            raise BackendError("测试凭据存储暂不可写")

        try:
            with (
                patch.object(self.auth, "suspend", side_effect=blocked_storage),
                ThreadPoolExecutor(max_workers=1) as pool,
            ):
                pending = pool.submit(self.worker._process._suspend_auth, "rate_limited")
                try:
                    self.assertTrue(entered.wait(5))
                    # The durable write is still waiting, but process termination
                    # is already scheduled and future turns cannot be started.
                    loop.call_soon_threadsafe.assert_called_once_with(self.worker._process._kill, process)
                    self.assertTrue(self.worker.auth_restart_required)
                    with self.assertRaises(BackendError):
                        self.worker._process.ensure_running()
                finally:
                    release.set()
                with self.assertRaisesRegex(BackendError, "不可写"):
                    pending.result(timeout=5)
                self.assertTrue(self.worker.auth_restart_required)
        finally:
            self.worker._process._processes.pop(process, None)


if __name__ == "__main__":
    unittest.main()
