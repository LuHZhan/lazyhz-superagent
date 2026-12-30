"""标签只是可选选仓线索；受理、续办和恢复不依赖它授予任何权限。"""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from sa.db.store import Store
from sa.routing.router import RoutingDecision
from sa.sources.coding.source import CodingConfig, CodingSource
from sa.sources.pipeline import SourcePipeline
from sa.sources.trigger import Trigger
from sa.tasks.dispatch import merge_input
from sa.tasks.service import TaskService
from sa.workers.runtime import WorkerOutput
from sa.workers.worker import Workers

APP = {"Id": 13038660, "Name": "APP端", "Color": "#5FD9C6"}
WEB = {"Id": 13038661, "Name": "Web端", "Color": "#ffffff"}
APP_LABEL = {"id": "13038660", "name": "APP端", "color": "#5FD9C6"}
WEB_LABEL = {"id": "13038661", "name": "Web端", "color": "#ffffff"}


class CaptureRuntime:
    def __init__(self):
        self.calls = []
        self.output = WorkerOutput("question", "请补充版本")

    def run_turn(self, task, text, session_id, save_session):
        self.calls.append((task, text, session_id))
        save_session(session_id or "label-session", "label-turn")
        return self.output

    def close(self):
        pass


class RepositoryLabelsTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.config = CodingConfig(
            "https://example.coding.net/open-api", "project", "7", frozenset({"7"}), frozenset({"3"}), "test-only"
        )
        self.router = Mock()
        self.router.route.return_value = RoutingDecision("new", None, "建立任务")
        self.runtime = CaptureRuntime()
        self.issues = {}
        self.open()

    def open(self):
        self.store = Store(self.root)
        self.addCleanup(self.store.close)
        self.workers = Workers(lambda identity, tools: self.runtime)
        self.addCleanup(self.workers.close)
        self.service = TaskService(self.store, self.router, self.workers)
        self.source = CodingSource(self.config, self.store, SourcePipeline(self.service))

    def poll(self, fields, *, code=4617, event=1, detail=None, extra_comments=None):
        created = int(self.store.listening_since(self.config.source_instance) * 1000) + 5000
        issue = {
            "Code": code,
            "AssigneeId": 7,
            "IssueStatusId": 1,
            "Name": "Banner 轮播异常",
            "Description": "首页只能显示一张图片",
            **fields,
        }
        self.issues[code] = issue
        comments = [
            {"CommentId": event, "CreatorId": 7, "CreatedAt": created, "RawContent": "@SA 排查轮播问题"},
            *(extra_comments or []),
        ]

        def call(action, **params):
            if action == "DescribeIssueListWithPage":
                return {"Data": {"List": list(self.issues.values()), "TotalPage": 1, "PageNumber": 1}}
            if action == "DescribeIssueCommentList":
                return {"CommentList": comments if params["IssueCode"] == code else []}
            self.assertEqual(action, "DescribeIssue")
            self.assertEqual(params, {"IssueCode": code})
            if isinstance(detail, Exception):
                raise detail
            return {"Issue": detail}

        with patch.object(self.source, "_call", side_effect=call) as request:
            self.source.poll()
        return request

    def execute(self):
        self.service.route_next()
        run = self.service.claim(True)
        self.assertIsNotNone(run)
        self.service.execute(run)
        return run

    def test_labels_reach_worker_and_survive_restart_and_local_reply(self):
        api = self.poll({"Labels": [APP]})
        self.assertNotIn("DescribeIssue", [call.args[0] for call in api.call_args_list])
        self.execute()
        task = self.service.list_tasks()[0]
        self.assertEqual(self.runtime.calls[-1][0]["labels"], [APP_LABEL])
        self.assertEqual(task["labels"], [APP_LABEL])
        self.store.close()
        self.open()
        self.assertEqual(self.service.list_tasks()[0]["labels"], [APP_LABEL])
        answer = Trigger(
            "localhost",
            "localhost",
            task["questionId"],
            "local:" + task["id"],
            "",
            "",
            "owner",
            "版本 1.12",
            task_id=task["id"],
            reply_to=task["questionId"],
        )
        self.service.accept(answer)
        self.runtime.output = WorkerOutput("result", "已读取版本补充")
        self.execute()
        self.assertEqual(self.runtime.calls[-1][0]["labels"], [APP_LABEL])
        self.assertEqual(self.runtime.calls[-1][2], "label-session")
        self.assertEqual(self.service.list_tasks()[0]["id"], task["id"])

    def test_missing_list_labels_fetch_detail_once_for_new_commands_only(self):
        created = int(self.store.listening_since(self.config.source_instance) * 1000) + 5001
        extra = [{"CommentId": 2, "CreatorId": 7, "CreatedAt": created, "RawContent": "@SA 补充截图说明"}]
        api = self.poll({}, detail={"Code": 4617, "Labels": [APP]}, extra_comments=extra)
        self.assertEqual([call.args[0] for call in api.call_args_list].count("DescribeIssue"), 1)
        self.assertEqual([task["labels"] for task in self.service.list_tasks()], [[APP_LABEL], [APP_LABEL]])
        repeated = self.poll({}, detail=RuntimeError("不得重复查详情"), extra_comments=extra)
        self.assertNotIn("DescribeIssue", [call.args[0] for call in repeated.call_args_list])

    def test_unavailable_or_missing_optional_metadata_never_blocks_acceptance(self):
        for code, detail in enumerate(
            (
                RuntimeError("CODING 网络失败"),
                RuntimeError("CODING HTTP 403"),
                {"Code": 999, "Labels": [APP]},
                None,
                {"Code": 4621},
            ),
            start=4617,
        ):
            with self.subTest(code=code):
                self.poll({}, code=code, event=code, detail=detail)
                task = next(task for task in self.service.list_tasks() if task["issue"] == str(code))
                self.assertEqual(task["status"], "queued")
                self.assertEqual(task["labels"], [])
                self.assertEqual(task["description"], "首页只能显示一张图片")

    def test_empty_null_or_invalid_labels_are_optional_and_grant_nothing(self):
        for code, labels in enumerate(
            (
                [],
                None,
                "APP端",
                [{"Id": True, "Name": "APP端"}],
                [APP | {"permissions": "write", "repository_id": "castloop-app"}],
            ),
            start=4617,
        ):
            with self.subTest(labels=labels):
                api = self.poll({"Labels": labels}, code=code, event=code)
                self.assertNotIn("DescribeIssue", [call.args[0] for call in api.call_args_list])
                task = next(task for task in self.service.list_tasks() if task["issue"] == str(code))
                self.assertEqual(task["labels"], [APP_LABEL] if code == 4621 else [])
                self.assertEqual(task["permissions"], [])
                self.assertEqual(task["repositories"], [])
        self.execute()
        self.assertEqual(self.runtime.calls[-1][0]["labels"], [])

    def test_latest_accepted_snapshot_replaces_same_thread_labels_after_merge(self):
        self.poll({"Labels": [APP]})
        self.execute()
        target = self.service.list_tasks()[0]["id"]
        self.router.route.return_value = RoutingDecision("existing", target, "同一任务补充")
        self.poll({"Labels": [WEB]}, event=2)
        self.service.route_next()
        self.assertEqual(self.service.list_tasks()[0]["labels"], [WEB_LABEL])
        self.poll({"Labels": []}, event=3)
        self.service.route_next()
        self.assertEqual(self.service.list_tasks()[0]["labels"], [])
        self.assertEqual(len(self.service.list_tasks()), 1)

    def test_clearing_one_thread_preserves_other_thread_labels_and_local_continuation(self):
        self.poll({"Labels": [APP]}, code=4617, event=1)
        self.execute()
        target = self.service.list_tasks()[0]["id"]
        self.poll({"Labels": [WEB]}, code=4618, event=2)
        draft = next(task["id"] for task in self.service.list_tasks() if task["id"] != target)
        # Exercise the persisted merge boundary: discovery of cross-Thread task
        # relationships is separate from preserving metadata after they are linked.
        with self.store.transaction() as db:
            merge_input(db, draft, target)
        self.assertCountEqual(self.service.list_tasks()[0]["labels"], [APP_LABEL, WEB_LABEL])

        self.router.route.return_value = RoutingDecision("existing", target, "原 Thread 的后续指令")
        self.poll({"Labels": []}, code=4617, event=3)
        self.service.route_next()
        task = self.service.list_tasks()[0]
        self.assertEqual(task["labels"], [WEB_LABEL])
        self.assertEqual(len(self.service.list_tasks()), 1)
        self.execute()
        self.assertEqual(self.runtime.calls[-1][0]["labels"], [WEB_LABEL])
        task = self.service.list_tasks()[0]
        answer = Trigger(
            "localhost",
            "localhost",
            task["questionId"],
            "local:" + target,
            "",
            "",
            "owner",
            "版本 1.12",
            task_id=target,
            reply_to=task["questionId"],
        )
        self.service.accept(answer)
        self.assertEqual(self.service.list_tasks()[0]["labels"], [WEB_LABEL])
        self.store.close()
        self.open()
        self.assertEqual(self.service.list_tasks()[0]["labels"], [WEB_LABEL])

    def test_old_local_and_reply_event_without_labels_remains_idempotent(self):
        local = Trigger("local", "local:project", "create-1", "local:thread", "", "本地任务", "owner", "排查")
        task_id = self.service.accept(local)
        with self.store.transaction() as db:
            row = db.execute("SELECT data FROM events WHERE event_id='create-1'").fetchone()
            value = json.loads(row["data"])
            value.pop("labels")
            db.execute("UPDATE events SET data=? WHERE event_id='create-1'", (json.dumps(value),))
        self.assertEqual(self.service.accept(local), task_id)
        self.execute()
        task = self.service.list_tasks()[0]
        answer = Trigger(
            "localhost",
            "localhost",
            task["questionId"],
            "local:" + task_id,
            "",
            "",
            "owner",
            "1.12",
            task_id=task_id,
            reply_to=task["questionId"],
        )
        self.service.accept(answer)
        with self.store.transaction() as db:
            row = db.execute("SELECT data FROM events WHERE event_id=?", (task["questionId"],)).fetchone()
            value = json.loads(row["data"])
            value.pop("labels")
            db.execute("UPDATE events SET data=? WHERE event_id=?", (json.dumps(value), task["questionId"]))
        self.assertEqual(self.service.accept(answer), task_id)


if __name__ == "__main__":
    unittest.main()
