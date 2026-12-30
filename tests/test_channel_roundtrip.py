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
from sa.routing.router import RoutingDecision
from sa.web import Workbench
from sa.workers.codex import CodexWorkerRuntime
from tests.test_backends import PEER
from tests.test_coding import comment, issue
from tests.test_local_worker_workbench import RecordingWorker
from tests.test_workbench import await_task, request


def live_env(root: Path, auth_mode: str) -> dict[str, str]:
    return {
        "SA_CODEX_BIN": sys.executable,
        "SA_CODEX_HOME": str(root / "codex-home"),
        "SA_CODEX_AUTH_MODE": auth_mode,
        "DEEPSEEK_API_KEY": "test-router",
        "CODING_TOKEN": "test-coding",
        "CODING_ENDPOINT": "https://example.coding.net/open-api",
        "CODING_PROJECT": "novel",
        "CODING_AUTHOR_ID": "7",
        "CODING_ASSIGNEE_IDS": "7,8",
        "CODING_CLOSED_STATUS_IDS": "3",
    }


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
    def test_approval_only_lists_repositories_in_the_configured_coding_project(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / ".sa").mkdir()
            (root / ".sa" / "repositories.toml").write_text(
                "".join(
                    f'[projects.{name}.repositories.app]\nrole = "移动端"\ndescription = "阅读器"\n'
                    f'clone_path = {json.dumps(str(root / name))}\nremote_url = "private-{name}"\n'
                    'base_branch = "main"\n'
                    for name in ("other", "novel")
                ),
                encoding="utf-8",
            )
            app = Application("live", root / "data", live_env(root, "cli"), project_root=root)
            try:
                state = app.snapshot()
                with self.assertRaisesRegex(ValueError, "Docker"):
                    app.create_local_task(event_id="blocked", project="novel", title="本地检查", instruction="检查列表")
                self.assertEqual(app.store.tasks(), [])
            finally:
                app.close()
            self.assertEqual(state["localProjects"], [])
            self.assertFalse(state["canCreateLocalTask"])
            self.assertEqual(state["inboxSources"], ["coding"])
            self.assertEqual(
                state["codingProject"],
                {
                    "id": "novel",
                    "description": "app：阅读器",
                    "repositories": [{"id": "app", "role": "移动端", "description": "阅读器"}],
                },
            )
            self.assertEqual(state["tasks"], [])

    def test_live_local_and_coding_tasks_keep_their_router_and_project(self):
        """两种入口共用存储。重启后澄清仍找原 Router，回复继续原会话。"""
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            env = live_env(root, "cli")
            (root / ".sa").mkdir()
            (root / ".sa" / "environments.toml").write_text(
                '[environments.default]\nimage = "python:3.13-slim"\nnetwork = "none"\n', encoding="utf-8"
            )
            (root / ".sa" / "repositories.toml").write_text(
                "".join(
                    f'[projects.{project}.repositories.{repo}]\nrole = "前端"\ndescription = "{repo}"\n'
                    f'clone_path = {json.dumps(str(root / repo))}\nremote_url = "remote-{repo}"\nbase_branch = "main"\n'
                    for project, repo in (("novel", "app"), ("admin", "web"))
                ),
                encoding="utf-8",
            )
            local = {"eventId": "same", "project": "admin", "title": "BUG 21", "instruction": "检查本地列表"}
            with (
                patch("sa.sources.coding.source.CodingSource.poll"),
                patch("sa.sources.coding.source.CodingSource._issue_details", return_value=issue(21)) as issue_details,
                patch("sa.execution.docker.DockerExecutor"),
                patch("sa.app.CodexWorkerRuntime", side_effect=lambda *args, **kwargs: RecordingWorker()),
                patch(
                    "sa.app.DeepSeekRouter.route_observed",
                    side_effect=[
                        RoutingDecision("clarify", None, "是否新建？"),
                        RoutingDecision("new", None, "新建"),
                    ],
                ) as deepseek,
            ):
                with live_workbench(root / "data", env) as server:
                    source = server.app.source
                    server.app.inputs.observe_issue(source.config.source_instance, "21", True, False)
                    source.inbox.sync(
                        source.config.source_instance,
                        [{"issue": "21", "title": "BUG 21", "description": "读档失败", "labels": []}],
                    )
                    state = request(server, "/api/state")[1]
                    self.assertEqual([row["issue"] for row in state["codingDefects"]], ["21"])
                    self.assertEqual(state["inboxSources"], ["coding", "local"])
                    self.assertTrue(state["canCreateLocalTask"])
                    self.assertEqual([p["id"] for p in state["localProjects"]], ["admin", "novel"])
                    self.assertEqual(state["codingProject"]["id"], "novel")
                    self.assertEqual(request(server, "/api/tasks", local | {"project": "unknown"})[0], 400)
                    self.assertEqual(request(server, "/api/tasks", local, {"Origin": "https://example.org"})[0], 403)
                    code, created = request(server, "/api/tasks", local)
                    self.assertEqual(code, 200, created)
                    first = await_task(server, "waiting", created["taskId"])
                    self.assertEqual(
                        (first["source"], first["projectId"], first["issue"]), ("local", "admin", "LOCAL-same")
                    )
                    self.assertEqual([r["id"] for r in first["repositoryCatalog"]], ["web"])
                    deepseek.assert_not_called()
                    path = "/api/coding/defects/21/approve"
                    approval = {"instruction": "检查读档", "workerTypeId": "codex"}
                    for invalid in ({"workerTypeId": "missing"}, {"workerTypeId": None}, {"command": "override"}):
                        self.assertEqual(request(server, path, approval | invalid)[0], 400)
                    issue_details.assert_not_called()
                    self.assertEqual(len(server.app.store.tasks()), 1)
                    code, approved = request(server, path, approval)
                    self.assertEqual(code, 200, approved)
                    self.assertEqual(request(server, path, approval | {"workerTypeId": "missing"}), (200, approved))
                    issue_details.assert_called_once_with("21")
                    question = await_task(server, "waiting", approved["taskId"])
                    self.assertEqual((question["workerTypeId"], question["workerTypeName"]), ("codex", "Codex"))
                    self.assertEqual(first["workerTypeId"], question["workerTypeId"])
                    self.assertEqual((question["source"], question["projectId"]), ("coding", "novel"))
                    self.assertEqual([r["id"] for r in question["repositoryCatalog"]], ["app"])
                    self.assertNotEqual(first["id"], question["id"])
                with live_workbench(root / "data", env) as server:
                    self.assertEqual(request(server, "/api/tasks", local), (200, created))
                    for task in (first, question):
                        reply = {"questionId": task["questionId"], "text": "继续"}
                        self.assertEqual(request(server, f"/api/tasks/{task['id']}/reply", reply)[0], 200)
                    done = await_task(server, "completed", first["id"])
                    self.assertEqual(done["threadId"], first["threadId"])
                    coding = await_task(server, "waiting", question["id"])
                    self.assertTrue(coding["threadId"])
                    self.assertNotEqual(coding["threadId"], done["threadId"])
                    self.assertEqual(len(server.app.store.tasks()), 2)
                self.assertEqual([call.args[1].source for call in deepseek.call_args_list], ["coding", "coding"])
                self.assertTrue(all(not call.args[2] for call in deepseek.call_args_list))

    def test_coding_to_local_answer_across_restart(self):
        for auth_mode in ("siwc", "cli"):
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
                        body = {
                            "Response": {
                                "Issue": {
                                    **issue(code, status=detail_status[code]),
                                    "Assignee": {"Id": 8 if code == 22 else 7},
                                }
                            }
                        }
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
            env = live_env(root, auth_mode)
            auth = Mock()
            auth.access.return_value = AccessGrant("test-access", "oaiapp_test", "test-owner", 1)
            auth.status.return_value = {"authenticated": True, "planAuthorized": True, "authEpoch": 1}
            provider = "openai_chatgpt_plan" if auth_mode == "siwc" else "openai"
            with (
                patch("http.client.HTTPSConnection", side_effect=https_peer),
                patch("sa.app.siwc_auth", return_value=auth),
                patch.object(
                    CodexWorkerRuntime, "_argv", return_value=[sys.executable, "-u", "-c", PEER, "ok", provider]
                ) as turns,
            ):
                with live_workbench(root / "data", env) as server:
                    until = time.monotonic() + 5
                    while server.app.last_scan is None and time.monotonic() < until:
                        time.sleep(0.02)
                    _, state = request(server, "/api/state")
                    self.assertEqual(state["inboxSources"], ["coding"])
                    self.assertIsNone(state["codingProject"])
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
                    approval = {
                        "instruction": defects["21"]["suggestedInstruction"],
                        "draftId": defects["21"]["draftId"],
                    }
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
                    self.assertEqual(
                        json.loads(replies[1]),
                        {
                            "issue": "21",
                            "title": "BUG 21",
                            "description": issue(21)["Description"],
                            "instruction": answer["text"],
                            "labels": [],
                        },
                    )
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
