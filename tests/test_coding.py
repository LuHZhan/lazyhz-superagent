import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from sa.db.store import Store
from sa.routing.demo import DemoRouter
from sa.sources.coding.inbox import DefectInbox
from sa.sources.coding.source import CodingConfig, CodingSource, command
from sa.sources.pipeline import SourcePipeline
from sa.tasks.service import TaskService
from sa.workers.demo import DemoWorkerRuntime
from sa.workers.worker import Workers


def issue(code, assignee=7, status=1):
    return {
        "Code": code,
        "IssueStatusId": status,
        "AssigneeId": assignee,
        "Name": f"BUG {code}",
        "Description": "重新载入后退出",
        "Labels": [],
    }


def comment(identifier, created, text, author=7):
    return {"CommentId": identifier, "CreatedAt": created, "RawContent": text, "CreatorId": author}


class CodingTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.config = CodingConfig(
            "https://example.coding.net/open-api", "novel", "7", frozenset({"7", "8"}), frozenset({"3"}), "local-test"
        )
        self.open_source()

    def open_source(self):
        self.store = Store(self.directory)
        self.addCleanup(self.store.close)
        self.service = TaskService(self.store, DemoRouter(), Workers(lambda identity, tools: DemoWorkerRuntime()))
        self.source = CodingSource(self.config, self.store, SourcePipeline(self.service))

    def scan(self, pages, comments, details=None):
        def call(action, **params):
            if action == "DescribeIssueListWithPage":
                page = params["PageNumber"]
                self.assertEqual(params["IssueType"], "DEFECT")
                self.assertEqual(params["Conditions"], [{"Key": "ASSIGNEE", "Value": "7,8"}])
                return {"Data": {"List": pages[page - 1], "TotalPage": len(pages), "PageNumber": page}}
            if action == "DescribeIssue":
                result = details[params["IssueCode"]]
                if isinstance(result, Exception):
                    raise result
                return {"Issue": result}
            self.assertEqual(action, "DescribeIssueCommentList")
            self.assertEqual(type(params["IssueCode"]), int)
            return {"CommentList": comments[params["IssueCode"]]}

        with patch.object(self.source, "_call", side_effect=call) as request:
            self.source.poll()
        return request

    def test_listen_boundary_identity_paging_dedup_and_offline_replay(self):
        since = self.store.listening_since(self.config.source_instance)
        now = int(since * 1000) + 5000
        pages = [[issue(11)], [issue(12, 8), issue(13, 9)]]
        comments = {
            11: [
                comment(3, now, "@SA 排查新指令"),
                comment(2, now, "@SA 别人的要求", 8),
                comment(1, now - 6000, "@SA 历史指令"),
            ],
            12: [comment(4, now, "普通文字提及 @SA"), comment(5, now, "@SAC 旧口令")],
        }
        self.scan(pages, comments)
        (first,) = self.service.list_tasks()
        self.assertEqual((first["issue"], first["instruction"]), ("11", "排查新指令"))
        self.store.close()
        self.open_source()
        self.assertEqual(since, self.store.listening_since(self.config.source_instance))
        comments[11][0]["RawContent"] = "@SA 编辑旧指令"
        comments[12].append(comment(6, now, "@SA 离线时的新指令"))
        with patch.object(self.source.service, "accept", wraps=self.source.service.accept) as accept:
            self.scan(pages, comments)
            self.scan(pages, comments)
            accept.assert_called_once()
        tasks = {t["issue"]: t for t in self.service.list_tasks()}
        self.assertEqual(set(tasks), {"11", "12"})
        self.assertEqual(tasks["11"]["id"], first["id"])
        self.assertEqual(tasks["11"]["instruction"], "排查新指令")
        self.assertEqual(tasks["12"]["instruction"], "离线时的新指令")

    def test_closed_and_reassigned_issue(self):
        since = self.store.listening_since(self.config.source_instance)
        comments = {
            11: [comment(1, int(since * 1000) + 3000, "@SA 排查关闭的单")],
            12: [comment(2, int(since * 1000) + 3000, "@SA 排查开放的单")],
        }
        self.scan([[issue(11, status=3), issue(12)]], comments)
        changed = {"Code": 12, "Assignee": {"Id": 9}, "IssueStatusId": 1}
        self.scan([[issue(11, status=3)]], comments, details={12: changed})
        tasks = {t["issue"]: t for t in self.service.list_tasks()}
        self.assertEqual(tasks["11"]["error"], "受理前 BUG 已关闭")
        self.assertEqual(tasks["12"]["status"], "paused")
        requests = self.scan([[issue(11, status=3)]], comments)
        self.assertNotIn("DescribeIssue", [call.args[0] for call in requests.call_args_list])

    def test_missing_or_unreadable_details_leave_task_intact_and_can_be_retried(self):
        now = int(self.store.listening_since(self.config.source_instance) * 1000) + 5000
        self.scan([[issue(12)]], {12: [comment(1, now, "@SA 排查")]})
        status = self.service.list_tasks()[0]["status"]
        for invalid in (
            RuntimeError("CODING DescribeIssue HTTP 404"),
            RuntimeError("CODING DescribeIssue HTTP 403"),
            {"Code": 13, "IssueStatusId": 1, "Assignee": None},
            {"Code": 12, "IssueStatusId": 1},
            {"Code": 12, "IssueStatusId": 1, "Assignee": {}},
        ):
            with self.subTest(invalid=invalid):
                with self.assertRaises((RuntimeError, ValueError)):
                    self.scan([[]], {}, details={12: invalid})
                self.assertEqual(self.service.list_tasks()[0]["status"], status)
        with self.assertRaisesRegex(ValueError, "缺失"):
            self.scan([[], [issue(12)]], {})
        self.assertEqual(self.service.list_tasks()[0]["status"], status)
        still_eligible = {"Code": 12, "Assignee": {"Id": 7}, "IssueStatusId": 1}
        request = self.scan([[]], {}, details={12: still_eligible})
        self.assertEqual(
            [call.args[0] for call in request.call_args_list], ["DescribeIssueListWithPage", "DescribeIssue"]
        )
        self.assertEqual(self.service.list_tasks()[0]["status"], status)
        self.scan([[]], {}, details={12: {"Code": 12, "Assignee": None, "IssueStatusId": 1}})
        self.assertTrue(all(task["status"] == "paused" for task in self.service.list_tasks()))

    def test_documented_raw_content_and_failed_pages(self):
        self.assertEqual(command(" \n@SA\t排查\n复现步骤"), "排查\n复现步骤")
        for raw in ("@SA", "@SA  ", "@SAC 排查", "@SAagent 排查", "> @SA 排查", "<p>@SA 排查</p>"):
            self.assertIsNone(command(raw), raw)
        with self.assertRaisesRegex(ValueError, "重复"):
            self.scan([[issue(11)], [issue(11)]], {11: []})
        with self.assertRaisesRegex(ValueError, "缺失"):
            self.scan([[], [issue(11)]], {11: []})

    def test_review_without_comment_and_failed_page_keeps_previous_list(self):
        self.source.inbox = DefectInbox(self.store)
        self.scan([[issue(11)], [issue(12, 8)]], {11: [], 12: []})
        instance = self.config.source_instance
        self.assertEqual([row["issue"] for row in self.source.inbox.snapshot(instance)], ["12", "11"])
        self.assertEqual(self.store.tasks(), [])
        with self.assertRaisesRegex(ValueError, "重复"):
            self.scan([[issue(13)], [issue(13)]], {13: []})
        self.assertEqual([row["issue"] for row in self.source.inbox.snapshot(instance)], ["12", "11"])

        # A list row is sufficient for review; CODING is rechecked before acceptance.
        confirmed = {**issue(11), "Assignee": {"Id": 7}}
        with patch.object(self.source, "_call", return_value={"Issue": confirmed}) as call:
            task_id = self.source.approve("11", None, "先复现，别修改代码")
            call.assert_called_once_with("DescribeIssue", IssueCode=11)
        (task,) = self.store.tasks()
        self.assertEqual((task["id"], task["issue"], task["instruction"]), (task_id, "11", "先复现，别修改代码"))
        self.assertEqual(self.source.inbox.snapshot(instance, "11")[0]["taskId"], task_id)

    def test_open_api_request_and_error_response(self):
        connection = Mock()
        response = io.BytesIO(b'{"Response":{"CommentList":[],"RequestId":"sample"}}')
        response.status = 200
        connection.getresponse.return_value = response
        with patch("sa.sources.coding.source.http.client.HTTPSConnection", return_value=connection) as connect:
            payload = self.source._call("DescribeIssueCommentList", IssueCode=123)
        connect.assert_called_once_with("example.coding.net", timeout=15)
        method, path, body, headers = connection.request.call_args.args
        self.assertEqual((method, path), ("POST", "/open-api"))
        self.assertEqual(
            json.loads(body), {"Action": "DescribeIssueCommentList", "ProjectName": "novel", "IssueCode": 123}
        )
        self.assertEqual(headers["Authorization"], "token local-test")
        self.assertEqual(payload["CommentList"], [])
        connection.close.assert_called_once()
        denied = io.BytesIO(b'{"Response":{"Error":{"Code":"UnauthorizedOperation"}}}')
        denied.status = 200
        connection.getresponse.return_value = denied
        with patch("sa.sources.coding.source.http.client.HTTPSConnection", return_value=connection):
            with self.assertRaisesRegex(RuntimeError, "DescribeIssueCommentList"):
                self.source._call("DescribeIssueCommentList", IssueCode=123)


class AccountSettingsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.project = Path(temp.name)
        self.store = Store(self.project / "state")
        self.addCleanup(self.store.close)
        self.pipeline = SourcePipeline(
            TaskService(self.store, DemoRouter(), Workers(lambda identity, tools: DemoWorkerRuntime()))
        )

    def write_settings(self, author, assignees):
        (self.project / ".env.local").write_text(
            f"CODING_PROJECT=novel\nCODING_AUTHOR_ID={author}\nCODING_ASSIGNEE_IDS={assignees}\n"
            "CODING_ENDPOINT=https://example.coding.net/open-api\nCODING_CLOSED_STATUS_IDS=3\n"
            "CODING_TOKEN=fixture-personal\n",
            encoding="utf-8",
        )

    def source(self, env=None):
        return CodingSource.from_env(env or {}, self.store, self.pipeline, project_root=self.project)

    def test_one_or_two_distinct_assignees_including_author(self):
        for value, expected in [("7", {"7"}), ("7,7", {"7"}), ('"7, 8, 7"', {"7", "8"})]:
            with self.subTest(value=value):
                self.write_settings("7", value)
                self.assertEqual(self.source().config.assignees, expected)
        for author, value in [
            ("7", ""),
            ("7", "8"),
            ("7", "7,8,9"),
            ("", "7"),
            ("self@example.org", "self@example.org"),
            ("7", "7,colleague"),
        ]:
            with self.subTest(author=author, value=value):
                self.write_settings(author, value)
                with self.assertRaises(ValueError):
                    self.source()

    def test_nonempty_environment_overrides_file_per_setting(self):
        self.write_settings("7", "7,8")
        source = self.source(
            {
                "CODING_AUTHOR_ID": "8",
                "CODING_ASSIGNEE_IDS": " ",
                "CODING_PROJECT": "another-project",
                "CODING_TOKEN": "process-token",
            }
        )
        self.assertEqual((source.config.project, source.config.author), ("another-project", "8"))
        self.assertEqual(source.config.assignees, {"7", "8"})
        self.assertEqual(source.config.token, "process-token")
        with self.assertRaises(ValueError):
            self.source({"CODING_USERNAME": "fixture-project-account"})

    def test_account_changes_apply_together_at_next_scan_and_invalid_settings_recover(self):
        self.write_settings("7", "7,7")
        source = self.source()
        since = self.store.listening_since(source.config.source_instance)
        created = int(since * 1000) + 1000
        filters = []

        def platform(action, **params):
            if action == "DescribeIssueListWithPage":
                filters.append(params["Conditions"][0]["Value"])
                if len(filters) == 1:
                    self.write_settings("8", "7,8")  # Change the file during an active scan.
                return {"Data": {"List": [issue(17, assignee=7)], "TotalPage": 1}}
            self.assertEqual(action, "DescribeIssueCommentList")
            if len(filters) == 1:
                return {"CommentList": [comment(1, created, "@SA first", 7), comment(2, created, "@SA ignore", 8)]}
            return {"CommentList": [comment(3, created + 1, "@SA ignore", 7), comment(4, created + 1, "@SA second", 8)]}

        with patch.object(source, "_call", side_effect=platform) as api:
            source.poll()
            self.assertEqual([t["instruction"] for t in self.store.tasks()], ["first"])
            self.write_settings("8", "7,8,9")
            calls_before_error = api.call_count
            with self.assertRaises(ValueError):
                source.poll()
            self.assertEqual(api.call_count, calls_before_error)
            self.write_settings("8", "7,8")
            source.poll()
        self.assertEqual(filters, ["7", "7,8"])
        self.assertEqual([t["instruction"] for t in self.store.tasks()], ["first", "second"])


if __name__ == "__main__":
    unittest.main()
