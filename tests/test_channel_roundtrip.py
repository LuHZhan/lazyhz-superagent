"""The live application assembly, with only the three external peers substituted."""

import io
import json
import sys
import tempfile
import threading
import time
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import Mock, patch

from sa.app import Application
from sa.auth import AccessGrant
from sa.web import Workbench
from sa.workers.codex import CodexWorkerRuntime
from tests.test_backends import PEER
from tests.test_coding import comment, issue
from tests.test_workbench import await_task, request


@contextmanager
def live_workbench(directory, env):
    app = Application("live", directory, env, project_root=directory.parent)
    try:
        with Workbench(app, 0) as server:
            app.start()
            thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
            thread.start()
            try:
                yield server
            finally:
                server.shutdown()
                thread.join()
    finally:
        app.close()


class ChannelRoundtrip(unittest.TestCase):
    def test_coding_to_local_answer_across_restart(self):
        for auth_mode in ('siwc', 'cli'):
            with self.subTest(auth_mode=auth_mode):
                self._roundtrip(auth_mode)

    def _roundtrip(self, auth_mode):
        first_comment = None
        route_requests = []
        comment_reads = []
        detail_status = {21: 1, 22: 1, 23: 3}

        def https_peer(host, timeout):
            connection = Mock()

            def respond():
                nonlocal first_comment
                method, path, raw, _ = connection.request.call_args.args
                payload = json.loads(raw)
                self.assertEqual(method, "POST")
                if host == "api.deepseek.com":
                    self.assertEqual(path, "/chat/completions")
                    route_requests.append(json.loads(payload["messages"][1]["content"]))
                    decision = {"action": "new", "task_id": None, "summary": "分派当前 BUG"}
                    body = {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(decision)}}]}
                else:
                    self.assertEqual((host, path, payload["ProjectName"]), ("example.coding.net", "/open-api", "novel"))
                    if payload["Action"] == "DescribeIssueListWithPage":
                        page = payload["PageNumber"]
                        rows = {1: [issue(21), issue(23, status=3)], 2: [issue(22, assignee=8), issue(24, assignee=9)]}
                        body = {"Response": {"Data": {"PageNumber": page, "TotalPage": 2, "List": rows[page]}}}
                    elif payload["Action"] == "DescribeIssue":
                        code = payload["IssueCode"]
                        body = {"Response": {"Issue": {**issue(code, status=detail_status[code]),
                                                        "Assignee": {"Id": 8 if code == 22 else 7}}}}
                    else:
                        self.assertEqual(payload["Action"], "DescribeIssueCommentList")
                        code = payload["IssueCode"]
                        self.assertIn(code, (21, 22, 23))
                        comments = []
                        if code == 21:
                            if first_comment is None:
                                first_comment = comment(321, time.time_ns() // 1_000_000 + 1, "@SA 排查读档")
                            comments.append(first_comment)
                            comment_reads.append(first_comment["CommentId"])
                        body = {"Response": {"CommentList": comments}}
                response = io.BytesIO(json.dumps(body).encode())
                response.status = 200
                return response

            connection.getresponse.side_effect = respond
            return connection

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            env = {
                "SA_CODEX_BIN": sys.executable, "SA_CODEX_HOME": str(root / "codex-home"),
                "SA_CODEX_AUTH_MODE": auth_mode,
                "DEEPSEEK_API_KEY": "test-router", "CODING_TOKEN": "test-coding",
                "CODING_ENDPOINT": "https://example.coding.net/open-api", "CODING_PROJECT": "novel",
                "CODING_AUTHOR_ID": "7", "CODING_ASSIGNEE_IDS": "7,8", "CODING_CLOSED_STATUS_IDS": "3",
            }
            auth = Mock()
            auth.access.return_value = AccessGrant('test-access', 'oaiapp_test', 'test-owner', 1)
            auth.status.return_value = {'authenticated': True, 'planAuthorized': True, 'authEpoch': 1}
            provider = 'openai_chatgpt_plan' if auth_mode == 'siwc' else 'openai'
            with (patch("http.client.HTTPSConnection", side_effect=https_peer),
                  patch("sa.app.siwc_auth", return_value=auth),
                  patch.object(CodexWorkerRuntime, "_argv", return_value=[sys.executable, "-u", "-c", PEER, "ok", provider]) as turns):
                with live_workbench(root / "data", env) as server:
                    until = time.monotonic() + 5
                    while server.app.last_scan is None and time.monotonic() < until:
                        time.sleep(0.02)
                    _, state = request(server, "/api/state")
                    defects = {row["issue"]: row for row in state["codingDefects"]}
                    self.assertEqual(set(defects), {"21", "22", "23"})
                    self.assertEqual(defects["21"]["suggestedInstruction"], "排查读档")
                    self.assertEqual(defects["22"]["suggestedInstruction"], "")
                    self.assertTrue(defects["23"]["closed"])
                    self.assertEqual(state["tasks"], [])
                    turns.assert_not_called()
                    self.assertEqual(route_requests, [])
                    detail_status[22] = 3  # Closed after the list scan, before approval.
                    for code in (22, 23):
                        result, body = request(server, f"/api/coding/defects/{code}/approve", {"instruction": "排查"})
                        self.assertEqual(result, 400)
                        self.assertIn("已关闭", body["error"])
                    self.assertEqual(server.app.store.tasks(), [])
                    path = "/api/coding/defects/21/approve"
                    self.assertEqual(request(server, path, {"instruction": "排查读档"})[0], 400)
                    approval = {"instruction": defects["21"]["suggestedInstruction"], "draftId": defects["21"]["draftId"]}
                    self.assertEqual(request(server, path, approval, headers={"Origin": "https://example.org"})[0], 403)
                    for options in ({"workspaceKind": "other"}, {"workspaceKind": "worktree"}, {"mergeMode": "auto"}):
                        self.assertEqual(request(server, path, {**approval, **options})[0], 400)
                    self.assertFalse(server.app.store.tasks())
                    status, accepted = request(server, path, approval)
                    self.assertEqual(status, 200)
                    self.assertEqual(request(server, path, approval), (200, accepted))
                    before = await_task(server, "waiting")
                    self.assertFalse(before["canFollowUp"])
                    self.assertEqual((before["workspaceKind"], before["mergeMode"]), ("clone", "review"))
                    self.assertEqual(before["id"], accepted["taskId"])
                    self.assertEqual((before["source"], before["instruction"]), ("coding", "排查读档"))
                    self.assertEqual(before["messages"][-1]["text"], issue(21)["Description"])
                with live_workbench(root / "data", env) as server:
                    waiting = await_task(server, "waiting")
                    self.assertEqual(request(server, path, approval), (200, accepted))
                    for key in ("id", "assignmentId", "workerId", "threadId", "questionId"):
                        self.assertTrue(before[key], key)
                        self.assertEqual(waiting[key], before[key], key)
                    answer = {"text": "进入第二章后重新读档", "questionId": waiting["questionId"]}
                    self.assertEqual(request(server, f"/api/tasks/{waiting['id']}/reply", answer)[0], 200)
                    done = await_task(server, "completed")
                    self.assertEqual((done["id"], done["threadId"]), (before["id"], before["threadId"]))
                    replies = [m["text"] for m in done["messages"] if m["role"] == "assistant"]
                    self.assertEqual(len(replies), 2)
                    self.assertEqual(replies[0], issue(21)["Description"])
                    # 协议替身在续办时回显输入；现在发送含标签的最新上下文快照。
                    self.assertEqual(json.loads(replies[1]), {
                        "issue": "21", "title": "BUG 21", "description": issue(21)["Description"],
                        "instruction": answer["text"], "labels": [],
                    })
                    self.assertTrue(done["canFollowUp"])
                    follow_path = f"/api/tasks/{done['id']}/follow-up"
                    follow = {"text": "继续检查读档失败原因", "eventId": "acceptance-follow-up"}
                    source = server.app.source.config.source_instance
                    server.app.inputs.observe_issue(source, "21", True, True)
                    self.assertEqual(request(server, follow_path, follow)[0], 400)
                    server.app.inputs.observe_issue(source, "21", True, False)
                    self.assertEqual(request(server, follow_path, follow), (200, accepted))
                    self.assertEqual(request(server, follow_path, follow), (200, accepted))
                    self.assertEqual(request(server, follow_path, {**follow, "text": "另一条指令"})[0], 400)
                    continued = await_task(server, "completed")
                    for key in ("id", "assignmentId", "workerId", "threadId", "workspaceKind"):
                        self.assertEqual(continued[key], done[key])
                    self.assertEqual(sum(m["text"] == follow["text"] for m in continued["messages"]), 1)
                    self.assertEqual(json.loads(continued["messages"][-1]["text"])["instruction"], follow["text"])
                self.assertEqual(turns.call_count, 3)
        self.assertEqual(comment_reads, [321, 321])
        self.assertEqual([route["instruction"] for route in route_requests], ["排查读档"])
