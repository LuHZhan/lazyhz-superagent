"""Real stdio bridge with a scripted peer; no model, credentials or Docker are used."""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from sa.tasks.workspace_tools import TOOLS
from sa.workers.codex import CodexWorkerRuntime
from sa.workers.runtime import WorkerOutput, WorkerToolDeferred

PEER = r"""
import json, pathlib, sys
stage, capture = sys.argv[1:]
access, state = stage.split('-')
session, turn = 'selection-session', stage
report = {'responses': []}
def send(message):
    print(json.dumps(message), flush=True)
def reply(result):
    send({'id': message['id'], 'result': result})
def call(name, arguments):
    send({'id': 700 + len(report['responses']), 'method': 'item/tool/call',
          'params': {'threadId': session, 'turnId': turn,
                     'callId': stage + '-' + name, 'tool': name, 'arguments': arguments}})
def complete(status):
    pathlib.Path(capture).write_text(json.dumps(report), encoding='utf-8')
    if status == 'completed':
        send({'method': 'item/completed', 'params': {'threadId': session, 'turnId': turn,
              'item': {'type': 'agentMessage', 'phase': 'final_answer',
                       'text': json.dumps({'kind': 'result', 'text': 'scripted result'})}}})
    send({'method': 'turn/completed', 'params': {'threadId': session,
          'turn': {'id': turn, 'status': status}}})
for line in sys.stdin:
    message = json.loads(line)
    method, params = message.get('method'), message.get('params', {})
    if method == 'initialize': reply({})
    elif method == 'initialized': pass
    elif method == 'account/read': reply({'account': {'type': 'chatgpt'}})
    elif method in ('thread/start', 'thread/resume'):
        report.update(openMethod=method, options=params)
        reply({'thread': {'id': session}, 'modelProvider': 'openai'})
    elif method == 'mcpServerStatus/list': reply({'data': []})
    elif method == 'turn/start':
        report['snapshot'] = json.loads(params['input'][0]['text'])
        reply({'turn': {'id': turn}})
        call('workspace_request', {'repository_id': 'app', 'access': access,
             'reason': 'BUG 截图指向 App 首页' if access == 'read' else '已读取首页代码，轮播仅取首张图片'})
    elif method == 'turn/interrupt':
        report['interrupt'] = params
        reply({})
        complete('interrupted')
    elif method is None and message.get('id') in (700, 701):
        result = message['result']
        assert result['success'] is True
        report['responses'].append(json.loads(result['contentItems'][0]['text']))
        if state == 'pending': continue
        if len(report['responses']) == 1:
            assert report['responses'][0]['status'] == 'ready'
            assert report['responses'][0]['access'] == access
            arguments = {'repository_id': 'app', 'path': 'banner.txt'}
            if access == 'write': arguments.update(old_text='first', new_text='all')
            call('workspace_read' if access == 'read' else 'workspace_apply_patch', arguments)
        else: complete('completed')
    else: raise AssertionError(message)
"""


class SelectionTools:
    def __init__(self):
        self.stage = "read-pending"
        self.calls = []

    def definitions(self, task):
        return TOOLS

    def call(self, task, name, arguments, call_id):
        self.calls.append((task["id"], task["runId"], name, arguments))
        if name == "workspace_request":
            if self.stage.endswith("pending"):
                raise WorkerToolDeferred(
                    WorkerOutput(
                        "repository_request", arguments["reason"], arguments["repository_id"], arguments["access"]
                    )
                )
            return {
                "status": "ready",
                "repositoryId": "app",
                "access": arguments["access"],
                "path": "/workspace/app",
                "environment": "default",
            }
        return {"content": "first"} if name == "workspace_read" else {"modified": True}

    def finish_turn(self, task):
        pass


class CodexRepositorySelectionTests(unittest.TestCase):
    def test_pending_ready_read_then_write_resumes_same_native_session(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            tools = SelectionTools()
            task = {
                "id": "task-a",
                "issue": "123",
                "title": "轮播只显示一张",
                "instruction": "修复轮播",
                "repositoryCatalog": [
                    {
                        "id": "app",
                        "description": "移动端首页",
                        "role": "mobile",
                        "clone_path": "PRIVATE_PATH",
                        "remote_url": "PRIVATE_REMOTE",
                    }
                ],
                "labels": [{"id": "1", "name": "APP端", "color": "blue"}],
            }
            worker = CodexWorkerRuntime(sys.executable, root / "home", root / "work", tools)
            self.addCleanup(worker.close)
            session = None
            for stage in ("read-pending", "read-ready", "write-pending", "write-ready"):
                with self.subTest(stage=stage):
                    tools.stage = task["runId"] = stage
                    saved = []
                    capture = root / "capture.json"
                    command = [sys.executable, "-u", "-c", PEER, stage, str(capture)]
                    with patch.object(worker, "_argv", return_value=command):
                        output = worker.run_turn(task, "继续当前任务", session, lambda *ids: saved.append(ids))
                    report = json.loads(capture.read_text(encoding="utf-8"))
                    self.assertEqual(report["openMethod"], "thread/resume" if session else "thread/start")
                    self.assertEqual("dynamicTools" in report["options"], session is None)
                    self.assertEqual(saved, [("selection-session",), ("selection-session", stage)])
                    self.assertNotIn("PRIVATE", json.dumps(report))
                    snapshot = report["snapshot"]
                    self.assertEqual(
                        snapshot["repositoryCatalog"], [{"id": "app", "description": "移动端首页", "role": "mobile"}]
                    )
                    self.assertEqual(snapshot["labels"], task["labels"])
                    access, state = stage.split("-")
                    if state == "pending":
                        self.assertEqual(output.kind, "repository_request")
                        self.assertEqual((output.repository_id, output.access), ("app", access))
                        self.assertEqual(report["responses"][0]["status"], "pending")
                        self.assertEqual(report["interrupt"], {"threadId": "selection-session", "turnId": stage})
                    else:
                        self.assertEqual(output.kind, "result")
                        self.assertEqual(report["responses"][0]["access"], access)
                        self.assertEqual(len(report["responses"]), 2)
                        self.assertEqual(snapshot["repositoryRequests"][0]["reason"], "准备已核对")
                    session = "selection-session"
                    # 模拟下一回合业务快照；清空标签也必须送入旧会话，不能仅依赖历史上下文。
                    task["labels"] = []
                    task["repositoryRequests"] = [
                        {
                            "repositoryId": "app",
                            "status": "ready",
                            "access": access,
                            "grantedAccess": access,
                            "reason": "准备已核对",
                            "worktreePath": "PRIVATE_PATH",
                        }
                    ]
            self.assertEqual(
                [name for _, _, name, _ in tools.calls],
                [
                    "workspace_request",
                    "workspace_request",
                    "workspace_read",
                    "workspace_request",
                    "workspace_request",
                    "workspace_apply_patch",
                ],
            )
            self.assertTrue(all(task_id == "task-a" for task_id, _, _, _ in tools.calls))


if __name__ == "__main__":
    unittest.main()
