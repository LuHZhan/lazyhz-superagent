"""阶段边界与浏览器编辑估计是观察数据，不改变任务权限和答复幂等。"""

import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import Mock

from sa.db.store import Store
from sa.errors import BackendError
from sa.routing.router import RoutingDecision
from sa.sources.trigger import Trigger
from sa.tasks.service import TaskService
from sa.tasks.trace_timing import trace_editing_intervals
from sa.workers.demo import DemoWorkerRuntime
from sa.workers.runtime import DeliveryUncertain, WorkerOutput
from sa.workers.worker import Workers


def command(event="one"):
    return Trigger("demo", "demo", event, "bug:12", "12", "标题", "owner", "排查问题")


class TaskTimingTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.store = Store(self.directory)
        self.addCleanup(self.store.close)
        self.router = Mock()
        self.router.route.return_value = RoutingDecision("new", None, "新建")
        self.runtime = Mock()
        self.runtime.interpret_permissions.side_effect = DemoWorkerRuntime().interpret_permissions
        self.events = []
        self.transaction_observations = []
        self.trace = Mock()

        def observe(kind, **fields):
            self.transaction_observations.append(self.store._db.in_transaction)
            self.events.append({"kind": kind, **fields})

        self.trace.emit.side_effect = observe
        self.service = TaskService(
            self.store, self.router, Workers(lambda identity, tools: Mock(wraps=self.runtime)), trace=self.trace
        )

    def tearDown(self):
        self.assertFalse(any(self.transaction_observations), "观察回调不能发生在业务事务中")

    def rows(self, kind):
        return [event for event in self.events if event["kind"] == kind]

    def question(self):
        task_id = self.service.accept(command())
        self.service.route_next()

        def execute(task, text, session, save):
            save(session or "session", "turn-question")
            return WorkerOutput("question", "哪个版本？")

        self.runtime.run_turn.side_effect = execute
        self.service.execute(self.service.claim(True))
        return task_id, self.store.tasks()[0]

    @staticmethod
    def reply(task):
        return Trigger(
            "localhost",
            "localhost",
            task["questionId"],
            "local:" + task["id"],
            "",
            "",
            "owner",
            "版本 1.2",
            task["id"],
            task["questionId"],
        )

    def test_question_reply_editing_and_duplicate_have_stable_identity(self):
        task_id, task = self.question()
        waiting = self.rows("task.waiting")[0]
        self.assertEqual(waiting["data"]["questionId"], task["questionId"])
        question_at = next(message["at"] for message in task["messages"] if message["id"] == task["questionId"])
        self.assertEqual(waiting["data"]["questionAt"], question_at)
        start = datetime.fromisoformat(question_at).timestamp() * 1000
        editing = {"intervals": [{"startAt": start, "endAt": start}]}
        self.service.accept(self.reply(task), editing=editing)
        self.service.accept(self.reply(task), editing={"intervals": "invalid"})
        self.assertEqual(len(self.rows("task.reply")), 1)
        self.assertEqual(len(self.rows("task.editing")), 1)
        self.assertEqual(self.rows("task.reply")[0]["data"]["questionId"], task["questionId"])
        self.assertEqual(self.rows("task.editing")[0]["data"]["measurement"], "browser_reported")
        queues = self.rows("task.queued")
        claims = self.rows("task.claimed")
        self.assertEqual([row["data"]["stage"] for row in queues], ["route", "work", "work"])
        self.assertEqual([row["data"]["queueId"] for row in claims], [row["data"]["queueId"] for row in queues[:2]])
        self.assertEqual(len({row["data"]["queueId"] for row in queues}), 3)
        self.assertEqual(self.store.tasks()[0]["id"], task_id)

    def test_invalid_editing_is_ignored_without_rejecting_reply(self):
        _, task = self.question()
        self.service.accept(self.reply(task), editing={"intervals": [{"startAt": float("nan"), "endAt": 1}]})
        self.assertEqual(self.store.tasks()[0]["status"], "queued")
        self.assertEqual(len(self.rows("task.reply")), 1)
        self.assertEqual(self.rows("task.editing"), [])

    def test_router_retry_uses_distinct_attempts_and_terminal_events(self):
        task_id = self.service.accept(command())
        self.router.route.side_effect = BackendError("网络暂不可用")
        self.service.route_next()
        self.service.retry(task_id)
        self.router.route.side_effect = None
        self.service.route_next()
        starts = self.rows("router.started")
        self.assertNotEqual(starts[0]["run_id"], starts[1]["run_id"])
        self.assertEqual(starts[0]["run_id"], self.rows("router.failed")[0]["run_id"])
        self.assertEqual(starts[1]["run_id"], self.rows("router.completed")[0]["run_id"])

    def test_router_clarification_emits_real_question_identity(self):
        self.router.route.return_value = RoutingDecision("clarify", None, "哪个任务？")
        self.service.accept(command())
        self.service.route_next()
        task = self.store.tasks()[0]
        event = self.rows("task.waiting")[0]
        self.assertEqual(event["data"]["questionId"], task["questionId"])
        self.assertEqual(event["data"]["questionKind"], "router")

    def test_merge_keeps_target_queue_and_router_attempt_ids(self):
        task_id, task = self.question()
        draft = self.service.accept(command("two"))
        self.router.route.return_value = RoutingDecision("existing", task_id, "补充原任务")
        self.service.route_next()
        last = self.rows("router.completed")[-1]
        self.assertEqual(last["task_id"], draft)
        self.assertEqual(last["data"]["targetTaskId"], task_id)
        self.assertEqual(self.rows("task.queued")[-1]["task_id"], task_id)

    def test_paused_result_has_runtime_end_even_when_not_published(self):
        task_id = self.service.accept(command())
        self.service.route_next()

        def paused(task, text, session, save):
            self.service.sync_issue_status("demo", "12", True, True)
            return WorkerOutput("result", "过期结果")

        self.runtime.run_turn.side_effect = paused
        run = self.service.claim(True)
        self.service.execute(run)
        self.assertEqual(self.store.tasks()[0]["status"], "paused")
        self.assertEqual(len(self.rows("worker.ended")), 1)
        self.assertEqual(self.rows("worker.ended")[0]["run_id"], run.id)
        self.assertEqual(self.rows("worker.completed"), [])
        self.assertEqual(self.rows("task.state")[-1]["data"]["status"], "paused")
        self.assertEqual(self.rows("worker.ended")[0]["task_id"], task_id)

    def test_runtime_failure_has_one_local_end_and_no_false_success(self):
        self.service.accept(command())
        self.service.route_next()
        self.runtime.run_turn.side_effect = BackendError("执行失败")
        self.service.execute(self.service.claim(True))
        self.assertEqual(self.store.tasks()[0]["status"], "failed")
        self.assertEqual(self.rows("worker.ended")[0]["data"]["status"], "error")
        self.assertEqual(len(self.rows("worker.failed")), 1)
        self.assertEqual(self.rows("worker.completed"), [])

    def test_restart_reply_uses_persisted_question_time_without_replaying_worker(self):
        _, task = self.question()
        question_at = self.rows("task.waiting")[0]["data"]["questionAt"]
        self.store.close()
        self.store = Store(self.directory)
        self.addCleanup(self.store.close)
        self.events.clear()
        self.service = TaskService(
            self.store, self.router, Workers(lambda identity, tools: self.runtime), trace=self.trace
        )
        self.service.accept(self.reply(task))
        self.assertEqual(self.rows("task.waiting")[0]["data"]["questionAt"], question_at)
        self.assertEqual(self.rows("task.waiting")[0]["data"]["status"], "answered")
        self.assertEqual(self.rows("worker.started"), [])

    def test_reconciliation_does_not_invent_original_end_time(self):
        self.service.accept(command())
        self.service.route_next()

        def uncertain(task, text, session, save):
            save("session", "turn")
            raise DeliveryUncertain("投递结果待核对")

        self.runtime.run_turn.side_effect = uncertain
        self.service.execute(self.service.claim(True))
        self.runtime.read_turn.return_value = WorkerOutput("question", "请补充版本")
        self.assertTrue(self.service.reconcile(self.store.tasks()[0]["id"]))
        self.assertIsNone(self.rows("worker.reconciled")[0]["data"]["originalEndAt"])
        self.assertEqual(self.rows("task.waiting")[-1]["data"]["questionId"], self.store.tasks()[0]["questionId"])
        self.assertEqual(len(self.rows("worker.ended")), 1)

    def test_broken_trace_preserves_full_task_flow(self):
        self.trace.emit.side_effect = RuntimeError("Trace unavailable")
        _, task = self.question()
        self.service.accept(self.reply(task), editing={"intervals": "broken"})
        self.runtime.run_turn.side_effect = lambda task, text, session, save: WorkerOutput("result", "已处理")
        self.service.execute(self.service.claim(True))
        self.assertEqual(self.store.tasks()[0]["status"], "completed")


class EditingIntervalTests(unittest.TestCase):
    QUESTION = datetime(2026, 12, 4, tzinfo=UTC).isoformat()
    RECEIVED = datetime(2026, 12, 4, 0, 1, tzinfo=UTC).isoformat()

    def test_intervals_are_bounded_ordered_and_do_not_include_inactive_gaps(self):
        start = datetime.fromisoformat(self.QUESTION).timestamp() * 1000
        value = {
            "intervals": [
                {"startAt": start + 1000, "endAt": start + 3000},
                {"startAt": start + 50_000, "endAt": start + 60_100},
            ]
        }
        intervals = trace_editing_intervals(value, self.QUESTION, self.RECEIVED)
        self.assertEqual(sum(i["endAt"] - i["startAt"] for i in intervals), 12_000)

    def test_invalid_interval_shapes_and_numbers_are_ignored(self):
        start = datetime.fromisoformat(self.QUESTION).timestamp() * 1000
        bad = [
            None,
            {},
            {"intervals": []},
            {"intervals": [{"startAt": start, "endAt": start}] * 129},
            {"intervals": [{"startAt": True, "endAt": start}]},
            {"intervals": [{"startAt": float("inf"), "endAt": start}]},
            {"intervals": [{"startAt": start - 1, "endAt": start}]},
            {"intervals": [{"startAt": start, "endAt": start + 70_000}]},
            {"intervals": [{"startAt": start, "endAt": start + 100}, {"startAt": start + 50, "endAt": start + 200}]},
            {"intervals": [{"startAt": start, "endAt": start - 1}]},
        ]
        for value in bad:
            with self.subTest(value=value):
                self.assertIsNone(trace_editing_intervals(value, self.QUESTION, self.RECEIVED))


if __name__ == "__main__":
    unittest.main()
