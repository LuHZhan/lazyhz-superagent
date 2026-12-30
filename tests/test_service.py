import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

from sa.db.event_dao import EventDAO
from sa.db.issue_dao import IssueDAO, IssueStatus
from sa.db.store import Store
from sa.db.task_dao import TaskDAO
from sa.errors import BackendError
from sa.repositories import Repository, RepositoryCatalog
from sa.routing.router import RoutingDecision
from sa.sources.trigger import Trigger
from sa.tasks.scheduler import Scheduler
from sa.tasks.service import TaskService
from sa.workers.catalog import WorkerType, WorkerTypeCatalog
from sa.workers.demo import DemoWorkerRuntime
from sa.workers.runtime import DeliveryUncertain, WorkerOutput
from sa.workers.worker import Workers


def command(event="1", issue="123", text="排查读档崩溃"):
    return Trigger(
        "coding",
        "coding:team/project",
        event,
        f"bug:{issue}",
        issue,
        f"BUG {issue}",
        "owner",
        text,
        description="旧存档在加载时退出",
    )


def reply(task, text):
    return Trigger(
        "localhost",
        "localhost",
        task["questionId"],
        "local:" + task["id"],
        "",
        "",
        "owner",
        text,
        task["id"],
        task["questionId"],
    )


class ServiceTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)
        self.router = Mock()
        self.router.route.return_value = RoutingDecision("new", None, "建立任务")
        self.worker = Mock()
        permission_worker = DemoWorkerRuntime()
        self.worker.interpret_permissions.side_effect = permission_worker.interpret_permissions
        self.worker.read_permissions.side_effect = permission_worker.read_permissions
        self.open()

    def open(self):
        self.store = Store(self.directory)
        self.addCleanup(self.store.close)
        self.service = TaskService(self.store, self.router, Workers(lambda identity, tools: Mock(wraps=self.worker)))

    def route(self, trigger):
        accepted = self.service.accept(trigger)
        while self.service.route_next():
            pass
        return next((t["id"] for t in self.store.tasks() if accepted in t["mergedTaskIds"]), accepted)

    def run_turn(self, kind, text, session="native-session"):
        def respond(task, content, old_session, save):
            save(old_session or session)
            return WorkerOutput(kind, text)

        self.worker.run_turn.side_effect = respond
        run = self.service.claim(True)
        self.assertIsNotNone(run)
        self.service.execute(run)
        return run

    def test_task_reply_can_narrow_repository_scope_before_backend_request(self):
        backend = Repository(
            "api", "生成服务", "backend", self.directory / "api", str(self.directory / "api.git"), "dev", True
        )
        catalog = RepositoryCatalog({"project": {backend.id: backend}})
        self.service = TaskService(
            self.store, self.router, Workers(lambda identity, tools: Mock(wraps=self.worker)), catalog
        )
        instruction = command(text="修这张 BUG")
        self.service.workspaces.source_projects[instruction.source_instance] = "project"
        self.route(instruction)
        self.run_turn("question", "请补充复现情况和修改范围")
        self.route(reply(self.store.tasks()[0], "只改前端"))

        self.worker.run_turn.side_effect = None
        self.worker.run_turn.return_value = WorkerOutput("repository_request", "生成服务遗漏结果", backend.id)
        self.service.execute(self.service.claim(True))

        task = self.store.tasks()[0]
        self.assertEqual((task["status"], task["questionKind"]), ("waiting", "repository"))
        self.assertEqual(task["repositories"][0]["status"], "pending")
        self.assertIsNone(task["repositories"][0]["worktreePath"])
        self.assertIsNone(self.service.claim(True))

    def test_same_task_and_native_session_after_restart(self):
        start = self.store.listening_since("coding")
        task_id = self.route(command())
        self.assertEqual(self.route(replace(command(), content="编辑过的原评论")), task_id)
        self.run_turn("question", "哪个章节？")
        first = self.store.tasks()[0]
        self.store.close()
        self.open()
        self.assertEqual(start, self.store.listening_since("coding"))
        self.assertEqual(self.store.tasks()[0], first)
        answer = reply(first, "第八章")
        self.assertEqual(self.route(answer), task_id)
        self.assertEqual(self.route(answer), task_id)
        with self.assertRaises(ValueError):
            self.route(replace(answer, content="另一条答复"))
        self.store.close()
        self.open()
        run = self.run_turn("result", "已采用第八章复现步骤")
        task = self.store.tasks()[0]
        self.assertEqual(run.text, "第八章")
        self.assertEqual(task["assignmentId"], first["assignmentId"])
        self.assertEqual(run.task["threadId"], "native-session")
        self.assertEqual(task["description"], "旧存档在加载时退出")
        self.assertEqual(task["status"], "completed")
        self.assertEqual(
            [m["text"] for m in task["messages"]], ["排查读档崩溃", "哪个章节？", "第八章", "已采用第八章复现步骤"]
        )
        self.router.route.assert_called_once()

    def test_accept_rolls_back_task_and_conversation_if_event_insert_fails(self):
        """事件写入失败时，任务、附件和对话必须一起回滚。"""
        trigger = replace(command(), attachments=[{"name": "截图", "sourceUrl": "/image/1"}])
        with (
            patch.object(EventDAO, "append_ready", side_effect=RuntimeError("写入事件失败")),
            self.assertRaisesRegex(RuntimeError, "写入事件失败"),
        ):
            self.service.accept(trigger)
        with self.store.transaction() as db:
            self.assertIsNone(db.execute("SELECT 1 FROM tasks").fetchone())
            self.assertIsNone(db.execute("SELECT 1 FROM task_attachments").fetchone())
            self.assertIsNone(db.execute("SELECT 1 FROM threads").fetchone())
            self.assertIsNone(db.execute("SELECT 1 FROM messages").fetchone())
        task_id = self.service.accept(trigger)
        task = self.store.tasks()[0]
        self.assertEqual(task_id, task["id"])
        self.assertEqual([item["name"] for item in task["attachments"]], ["截图"])

    def test_claim_rolls_back_task_if_event_cannot_start(self):
        task_id = self.route(command())
        with (
            patch.object(EventDAO, "start_run", side_effect=RuntimeError("领取事件失败")),
            self.assertRaisesRegex(RuntimeError, "领取事件失败"),
        ):
            self.service.claim(True)
        run = self.service.claim(True)
        self.assertEqual(run.task["id"], task_id)
        self.assertIsNone(self.service.claim(True))

    def test_concurrent_local_retry_creates_one_task_after_checking_availability(self) -> None:
        concurrent_checks = threading.Barrier(2, timeout=5)

        def get_worker_types() -> WorkerTypeCatalog:
            concurrent_checks.wait()
            return WorkerTypeCatalog.codex()

        self.service.get_worker_types = get_worker_types
        implicit = replace(command(), source="local", source_instance="local:project")
        explicit = replace(implicit, worker_type_id="codex")
        with ThreadPoolExecutor(max_workers=2) as executor:
            task_ids = list(executor.map(self.service.accept, [implicit, explicit]))
        self.assertEqual(task_ids[0], task_ids[1])
        self.assertEqual(len(self.store.tasks()), 1)
        self.assertEqual(len(self.store.tasks()[0]["messages"]), 1)

    def test_worker_type_conflict_requires_clarification_before_transferring_context(self) -> None:
        # 注入第二种可用的测试类型，只检查任务归属，不启动其他运行时。
        catalog = WorkerTypeCatalog((WorkerTypeCatalog.codex().get("codex"), WorkerType("other", "Other", "demo")))
        self.service.get_worker_types = lambda: catalog
        target = self.route(replace(command("first"), worker_type_id="other"))
        self.router.route.return_value = RoutingDecision("existing", target, "继续原任务")
        before = self.store.tasks()[0]
        self.assertEqual(before["workerTypeId"], "other")
        draft = self.route(replace(command("explicit", text="单独的材料"), worker_type_id="codex"))
        original, pending = self.store.tasks()
        self.assertEqual(original, before)
        self.assertEqual(pending["id"], draft)
        self.assertEqual(pending["status"], "waiting")
        self.assertIsNone(pending["workerId"])
        self.assertIn("是否独立新建任务", pending["messages"][-1]["text"])
        self.store.close()
        self.open()
        self.router.route.return_value = RoutingDecision("new", None, "独立处理")
        self.assertEqual(self.route(reply(pending, "独立新建")), draft)
        self.assertEqual(self.store.tasks()[1]["workerTypeId"], "codex")
        self.router.route.return_value = RoutingDecision("existing", target, "继续原任务")
        self.assertEqual(self.route(command("implicit", text="旧任务补充")), target)
        self.assertEqual(self.store.tasks()[0]["workerTypeId"], "other")

    def test_changed_account_requires_clarification_before_merging_explicit_choice(self) -> None:
        codex = WorkerTypeCatalog.codex().get("codex")
        self.service.get_worker_types = lambda: WorkerTypeCatalog((codex,))
        target = self.route(command("first"))
        before = self.store.tasks()[0]
        self.router.route.return_value = RoutingDecision("existing", target, "继续处理")
        changed = replace(codex, account_ref="other")
        self.service.get_worker_types = lambda: WorkerTypeCatalog((changed,))
        self.route(replace(command("second", text="新账号材料"), worker_type_id="codex"))
        original, draft = self.store.tasks()
        self.assertEqual(original, before)
        self.assertEqual(draft["status"], "waiting")
        self.assertIn("执行配置不同", draft["messages"][-1]["text"])

    def test_clarification_rechecks_original_type_and_configuration_after_restart(self) -> None:
        codex = WorkerTypeCatalog.codex().get("codex")
        agent = WorkerType("other", "Other", "acp", isolation_verified=True)
        catalog = WorkerTypeCatalog((codex, agent)).configured(codex, {"other": None})
        self.service.get_worker_types = lambda: catalog
        self.router.route.return_value = RoutingDecision("clarify", None, "独立处理吗？")
        task_id = self.route(replace(command(), worker_type_id="other"))
        (pending,) = self.store.tasks()
        self.store.close()
        self.open()
        self.router.route.return_value = RoutingDecision("new", None, "新建")
        self.route(reply(pending, "独立处理"))
        (failed,) = self.store.tasks()
        self.assertEqual((failed["workerTypeId"], failed["workerId"], failed["status"]), ("other", None, "failed"))
        self.service.get_worker_types = lambda: catalog
        self.service.retry(task_id)
        self.assertTrue(self.service.route_next())
        run = self.run_turn("result", "完成")
        self.assertEqual(run.task["workerTypeId"], agent.id)
        self.assertEqual(run.task["workerConfigId"], agent.config_id)

    def test_v9_worker_without_fingerprint_resumes_existing_codex_session(self) -> None:
        self.route(command())
        self.run_turn("question", "哪个章节？")
        (before,) = self.store.tasks()
        with self.store.transaction() as db:
            db.execute("ALTER TABLE tasks DROP COLUMN worker_config_id")
            db.execute("ALTER TABLE tasks DROP COLUMN worker_type_name")
            db.execute("DROP TABLE worker_deliveries")
            db.execute("DROP TABLE acp_sessions")
            db.execute("PRAGMA user_version=9")
        self.store.close()
        self.open()
        (current,) = self.store.tasks()
        self.assertIsNone(current["workerConfigId"])
        self.route(reply(current, "第八章"))
        run = self.run_turn("result", "完成")
        for field in ("workerId", "workerTypeId", "assignmentId", "threadId"):
            self.assertEqual(run.task[field], before[field])

    def test_v8_worker_types_upgrade_preserves_existing_assignments(self) -> None:
        self.route(command("real"))
        self.service.get_worker_types = WorkerTypeCatalog.demo
        self.route(replace(command("demo"), source="demo", source_instance="demo"))
        before = self.store.tasks()
        self.assertEqual([task["workerTypeId"] for task in before], ["codex", "demo"])
        with self.store.transaction() as db:
            db.execute("ALTER TABLE tasks DROP COLUMN worker_type_id")
            db.execute("ALTER TABLE tasks DROP COLUMN worker_type_name")
            db.execute("ALTER TABLE tasks DROP COLUMN worker_config_id")
            db.execute("PRAGMA user_version=8")
        self.store.close()
        self.open()
        for task in before:
            task.update(workerConfigId=None, workerTypeName=None)
        self.assertEqual(self.store.tasks(), before)

    def test_merge_rolls_back_transferred_history_if_alias_write_fails(self):
        """别名写入失败时保留草稿附件，重试成功后仅目标任务持有该附件。"""
        target = self.route(command("1"))
        self.router.route.return_value = RoutingDecision("existing", target, "继续原任务")
        draft = self.service.accept(
            replace(command("2", text="新的线索"), attachments=[{"name": "日志", "sourceUrl": "/log/1"}])
        )
        before = self.store.tasks()
        with (
            patch.object(TaskDAO, "replace_draft_with_alias", side_effect=RuntimeError("写入别名失败")),
            self.assertRaisesRegex(RuntimeError, "写入别名失败"),
        ):
            self.service.route_next()
        self.assertEqual(self.store.tasks(), before)
        self.assertTrue(self.service.route_next())
        self.assertIn(draft, self.store.tasks()[0]["mergedTaskIds"])
        self.assertEqual(self.store.tasks()[0]["attachments"], before[1]["attachments"])

    def test_distinct_assignments_on_one_thread_and_targeted_merge(self):
        a = self.route(command("1"))
        b = self.route(command("2", text="排查角色丢失"))
        self.assertNotEqual(a, b)
        self.assertEqual(len(self.store.tasks()), 2)
        self.router.route.return_value = RoutingDecision("existing", b, "补充角色位置")
        self.assertEqual(self.route(command("3")), b)
        self.assertEqual(len(self.store.tasks()), 2)
        self.assertEqual(self.route(command("3")), b)
        self.assertNotEqual(*[t["workerId"] for t in self.store.tasks()])
        self.router.route.return_value = RoutingDecision("existing", a, "其他项目误命中")
        self.route(replace(command("4"), source_instance="other"))
        other = self.store.tasks()[-1]
        self.assertEqual(other["status"], "failed")
        self.assertIsNone(other["workerId"])

    def test_ambiguous_input_clarified_once_and_assigned_with_both_inputs(self):
        a = self.route(command("1"))
        self.run_turn("result", "第一次完成")
        self.router.route.return_value = RoutingDecision("clarify", None, "你指的是哪项任务？")
        draft = self.route(command("2", text="继续排查"))
        self.assertEqual(self.route(command("2")), draft)
        pending = self.store.tasks()[-1]
        self.assertEqual(len(pending["messages"]), 2)
        answered = reply(pending, "读档崩溃")
        self.router.route.return_value = RoutingDecision("existing", a, "已确定")
        self.assertEqual(self.route(answered), a)
        self.assertEqual(self.route(answered), a)
        run = self.run_turn("result", "已继续")
        self.assertIn("继续排查", run.text)
        self.assertIn("读档崩溃", run.text)
        self.assertIsNone(self.service.claim(True))

    def test_closed_before_intake_and_pause_during_delivery(self):
        instance = command().source_instance
        self.service.sync_issue_status(instance, "123", True, True)
        self.route(command("1"))
        self.assertEqual(self.store.tasks()[0]["error"], "受理前 BUG 已关闭")
        self.router.route.assert_not_called()
        self.service.sync_issue_status(instance, "123", True, False)
        self.assertIsNone(self.service.claim(True))
        task_id = self.route(command("2"))
        stale = self.service.claim(True)
        self.service.sync_issue_status(instance, "123", False, False)
        self.service.sync_issue_status(instance, "123", True, False)
        self.router.route.return_value = RoutingDecision("existing", task_id, "继续原任务")
        self.route(command("3"))
        self.assertIsNone(self.service.claim(True))
        self.worker.run_turn.side_effect = None
        self.worker.run_turn.return_value = WorkerOutput("question", "过期提问")
        self.service.execute(stale)
        resumed = self.run_turn("result", "重新核对后完成")
        self.assertEqual(resumed.event.event_id, "3")
        current = self.store.tasks()[-1]
        self.assertEqual(current["status"], "completed")
        self.assertNotIn("过期提问", [m["text"] for m in current["messages"]])

    def test_issue_hold_is_scoped_and_preserves_uncertain_delivery(self):
        original = command()
        uncertain = self.route(original)
        self.worker.run_turn.side_effect = DeliveryUncertain("确认前断开")
        self.service.execute(self.service.claim(True))
        queued = self.route(command("2"))
        other_source = self.route(replace(command("3"), source_instance="other"))
        other_issue = self.route(command("4", issue="456"))

        self.service.sync_issue_status(original.source_instance, original.issue, in_scope=False, closed=True)

        with self.store.transaction() as db:
            rows = {r["id"]: r for r in db.execute("SELECT id,status,error,hold_reason FROM tasks")}
        reason = "BUG 已关闭，任务已保留"
        self.assertEqual(rows[uncertain]["status"], "uncertain")
        self.assertEqual(rows[uncertain]["error"], "确认前断开")
        self.assertEqual(rows[uncertain]["hold_reason"], reason)
        self.assertEqual(rows[queued]["status"], "paused")
        self.assertEqual(rows[queued]["error"], reason)
        for task_id in (other_source, other_issue):
            self.assertEqual(rows[task_id]["status"], "queued")
            self.assertIsNone(rows[task_id]["hold_reason"])

    def test_follow_up_view_and_acceptance_share_issue_rules(self):
        original = command()
        task_id = self.route(original)
        self.run_turn("result", "已完成")
        follow_up = Trigger("localhost", "localhost", "next", "local:" + task_id, "", "", "owner", "继续检查", task_id)
        self.assertTrue(self.store.tasks()[0]["canFollowUp"])
        for in_scope, closed, reason in ((False, False, "处理人已转出范围"), (False, True, "BUG 已关闭")):
            with self.subTest(in_scope=in_scope, closed=closed):
                self.service.sync_issue_status(original.source_instance, original.issue, in_scope, closed)
                self.assertFalse(self.store.tasks()[0]["canFollowUp"])
                self.assertFalse(self.service.list_tasks()[0]["canFollowUp"])
                with self.assertRaisesRegex(ValueError, reason):
                    self.service.accept(follow_up)
        self.service.sync_issue_status(original.source_instance, original.issue, in_scope=True, closed=False)
        self.assertTrue(self.service.list_tasks()[0]["canFollowUp"])
        self.assertEqual(self.service.accept(follow_up), task_id)

    def test_issue_update_rolls_back_when_hold_fails(self):
        original = command()
        key = (original.source_instance, original.issue)
        self.service.sync_issue_status(*key, in_scope=True, closed=False)
        with (
            patch.object(TaskDAO, "hold_by_issue", side_effect=RuntimeError("暂停失败")),
            self.assertRaisesRegex(RuntimeError, "暂停失败"),
        ):
            self.service.sync_issue_status(*key, in_scope=False, closed=False)
        with self.store.transaction() as db:
            self.assertEqual(IssueDAO.get_status(db, *key), IssueStatus(in_scope=True, closed=False))

    def test_only_definite_failure_can_retry(self):
        tid = self.route(command())
        self.worker.run_turn.side_effect = BackendError("专用目录未授权")
        self.service.execute(self.service.claim(True))
        self.assertTrue(self.store.tasks()[0]["retryable"])
        self.service.retry(tid)
        self.worker.run_turn.side_effect = DeliveryUncertain("确认前断开")
        self.service.execute(self.service.claim(True))
        self.assertEqual(self.store.tasks()[0]["status"], "uncertain")
        with self.assertRaises(ValueError):
            self.service.retry(tid)
        self.assertIsNone(self.service.claim(True))

    def test_paused_task_retains_one_answer_until_new_command(self):
        original = command()
        tid = self.route(original)
        self.run_turn("question", "哪个版本？")
        question = self.store.tasks()[0]
        self.service.sync_issue_status(original.source_instance, original.issue, True, True)
        answer = reply(question, "1.2.3")
        self.assertEqual(self.service.accept(answer), tid)
        self.assertEqual(self.service.accept(answer), tid)
        self.service.sync_issue_status(original.source_instance, original.issue, True, False)
        paused = self.store.tasks()[0]
        self.assertEqual(paused["status"], "paused")
        self.assertIsNone(paused["questionId"])
        self.assertEqual(paused["pendingInputs"], 1)
        self.assertIsNone(self.service.claim(True))
        self.router.route.return_value = RoutingDecision("existing", tid, "核对后继续")
        self.route(command("resume", text="继续排查"))
        run = self.run_turn("result", "已复现")
        self.assertEqual(run.event.event_id, "resume")
        self.assertIn(answer.content, run.text)
        self.assertIn("继续排查", run.text)
        self.assertIsNone(self.service.claim(True))

    def test_new_instruction_resumes_failed_task_with_unsent_context(self):
        tid = self.route(command(text="旧版问题"))
        self.worker.run_turn.side_effect = BackendError("本地配置错误")
        self.service.execute(self.service.claim(True))
        self.router.route.return_value = RoutingDecision("existing", tid, "新指令")
        ticket = self.service.accept(command("second", text="改为排查新版"))
        self.assertNotEqual(ticket, tid)
        self.assertTrue(self.service.route_next())
        self.store.close()
        self.open()
        task = self.store.tasks()[0]
        self.assertEqual(task["mergedTaskIds"], [ticket])
        self.assertEqual(task["status"], "queued")
        run = self.run_turn("result", "已按新要求排查")
        self.assertEqual(run.event.event_id, "second")
        self.assertIn("旧版问题", run.text)
        self.assertIn("改为排查新版", run.text)
        self.assertIsNone(self.service.claim(True))

    def test_internal_error_before_send_is_retryable_after_send_it_needs_evidence(self):
        tid = self.route(command())
        self.run_turn("question", "哪个平台？")
        self.service.accept(reply(self.store.tasks()[0], "Windows"))
        self.worker.run_turn.side_effect = TypeError("private test message")
        with self.assertLogs("sa.tasks.service", level="ERROR") as logs:
            self.service.execute(self.service.claim(True))
        task = self.store.tasks()[0]
        self.assertTrue(task["retryable"])
        self.assertIn("TypeError", task["error"])
        self.assertNotIn("private test message", str(logs.output) + task["error"])
        self.service.retry(tid)

        def interrupted(task, text, session, save):
            save(session, "confirmed-turn")
            raise TypeError("private test message")

        self.worker.run_turn.side_effect = interrupted
        with self.assertLogs("sa.tasks.service", level="ERROR"):
            self.service.execute(self.service.claim(True))
        self.router.route.return_value = RoutingDecision("existing", tid, "新补充")
        self.route(command("new", text="补充版本号 2.0"))
        self.store.close()
        self.open()
        task = self.store.tasks()[0]
        self.assertEqual((task["status"], task["pendingInputs"]), ("uncertain", 1))
        self.assertTrue(task["reconcilable"])
        self.assertFalse(task["retryable"])
        self.assertIsNone(self.service.claim(True))
        self.worker.read_turn.return_value = WorkerOutput("result", "已核对原回合")
        self.assertTrue(self.service.reconcile(tid))
        self.assertEqual(self.run_turn("result", "已处理补充").event.event_id, "new")
        self.assertIsNone(self.service.claim(True))

    def test_crash_before_session_recorder_recovers_only_current_pending_input(self):
        tid = self.route(command())
        self.run_turn("question", "哪个版本")
        self.route(reply(self.store.tasks()[0], "1.2"))
        pending = self.service.claim(True)
        self.assertIsNotNone(pending.task["threadId"])  # previous Turn has a saved native session
        self.store.close()
        self.open()
        self.assertEqual(self.store.tasks()[0]["status"], "queued")
        recovered = self.service.claim(True)
        self.assertEqual((recovered.task["id"], recovered.text), (tid, "1.2"))
        self.assertIsNone(self.service.claim(True))

    def test_crash_after_session_recorder_before_native_turn_ack_is_not_replayed(self):
        self.route(command())

        class ProcessExit(BaseException):
            pass

        def crash(task, text, previous, save):
            save("native-session")
            raise ProcessExit()

        self.worker.run_turn.side_effect = crash
        with self.assertRaises(ProcessExit):
            self.service.execute(self.service.claim(True))
        self.store.close()
        self.open()
        self.assertEqual(self.store.tasks()[0]["status"], "uncertain")
        self.assertIsNone(self.service.claim(True))
        self.assertFalse(self.service.reconcile(self.store.tasks()[0]["id"]))
        self.worker.read_turn.assert_not_called()

    def test_confirmed_native_turn_reconciled_once_after_restart(self):
        tid = self.route(command())

        def interrupted(task, content, old_session, save):
            save("native-1")
            save("native-1", "turn-7")
            raise DeliveryUncertain("中断")

        self.worker.run_turn.side_effect = interrupted
        self.service.execute(self.service.claim(True))
        self.store.close()
        self.open()
        self.assertTrue(self.store.tasks()[0]["reconcilable"])
        self.worker.read_turn.return_value = None
        self.assertFalse(self.service.reconcile(tid))
        self.assertEqual(self.store.tasks()[0]["status"], "uncertain")
        self.worker.read_turn.return_value = WorkerOutput("question", "请补充章节")
        self.assertTrue(self.service.reconcile(tid))
        self.assertEqual(self.worker.read_turn.call_args.args[1:], ("native-1", "turn-7"))
        self.assertFalse(self.service.reconcile(tid))
        task = self.store.tasks()[0]
        self.assertEqual(task["status"], "waiting")
        self.assertEqual([m["text"] for m in task["messages"]].count("请补充章节"), 1)
        self.worker.run_turn.assert_called_once()

    def interrupted_task(self):
        tid = self.route(command())

        def interrupted(task, content, previous, save):
            save("native-retry", "turn-interrupted")
            raise DeliveryUncertain("已中断，待核对")

        self.worker.run_turn.side_effect = interrupted
        run = self.service.claim(True)
        self.service.execute(run)
        self.worker.confirm_interrupted.return_value = True
        return tid, run

    def test_explicit_interrupted_retry_preserves_old_attempt_and_identity(self):
        tid, old_run = self.interrupted_task()
        original = self.store.tasks()[0]
        self.worker.read_turn.return_value = None
        self.assertFalse(self.service.reconcile(tid))
        self.assertIsNone(self.service.claim(True))
        self.assertEqual(self.service.retry_interrupted(tid, "turn-interrupted"), tid)
        with self.store.transaction() as db:
            rows = [dict(row) for row in db.execute("SELECT * FROM events WHERE task_id=? ORDER BY rowid", (tid,))]
        self.assertEqual(len(rows), 2)
        self.assertEqual(
            (rows[0]["state"], rows[0]["run_id"], rows[0]["native_session"], rows[0]["native_turn"]),
            ("superseded", old_run.id, "native-retry", "turn-interrupted"),
        )
        self.assertEqual(
            (rows[1]["source_instance"], rows[1]["state"], rows[1]["worker_input"]),
            ("sa:continuation", "ready", old_run.text),
        )
        self.assertIsNone(rows[1]["native_turn"])
        with self.assertRaises(ValueError):
            self.service.retry_interrupted(tid, "turn-interrupted")
        current = self.store.tasks()[0]
        for key in ("id", "workerId", "assignmentId", "threadId"):
            self.assertEqual(current[key], original[key])
        continued = self.run_turn("result", "已续办")
        self.assertEqual(continued.task["threadId"], "native-retry")
        self.assertEqual(continued.text, old_run.text)
        self.assertEqual(self.store.tasks()[0]["status"], "completed")

    def test_interrupted_retry_requires_exact_turn_and_native_confirmation(self):
        tid, _ = self.interrupted_task()
        with self.assertRaises(ValueError):
            self.service.retry_interrupted(tid, "different-turn")
        self.worker.confirm_interrupted.assert_not_called()
        for confirmation in (False, None, Mock()):
            self.worker.confirm_interrupted.return_value = confirmation
            with self.assertRaises(BackendError):
                self.service.retry_interrupted(tid, "turn-interrupted")
        self.worker.confirm_interrupted = None
        with self.assertRaises(BackendError):
            self.service.retry_interrupted(tid, "turn-interrupted")
        self.assertEqual(self.store.tasks()[0]["status"], "uncertain")

    def test_interrupted_retry_rejects_any_recorded_tool_operation(self):
        tid, run = self.interrupted_task()
        with self.store.transaction() as db:
            db.execute(
                """INSERT INTO workspace_operations
                (id,task_id,run_id,tool,arguments,state,started_at) VALUES (?,?,?,'workspace_request','{}','pending','now')""",
                ("operation", tid, run.id),
            )
        with self.assertRaisesRegex(ValueError, "含操作"):
            self.service.retry_interrupted(tid, "turn-interrupted")
        self.worker.confirm_interrupted.assert_not_called()

    def test_interrupted_retry_rejects_new_input_and_concurrent_changes(self):
        tid, _ = self.interrupted_task()

        def change_task(*args):
            with self.store.transaction() as db:
                self.store.add_message(db, tid, "user", "新的人工说明")
            return True

        self.worker.confirm_interrupted.side_effect = change_task
        with self.assertRaisesRegex(ValueError, "核对期间"):
            self.service.retry_interrupted(tid, "turn-interrupted")
        self.worker.confirm_interrupted.side_effect = None
        with self.store.transaction() as db:
            self.service.workspaces.enqueue(db, TaskDAO.get_by_id(db, tid), "sa:workspace", "新的补充")
            db.execute("UPDATE tasks SET status='uncertain' WHERE id=?", (tid,))
        self.worker.confirm_interrupted.reset_mock()
        with self.assertRaisesRegex(ValueError, "已有新输入"):
            self.service.retry_interrupted(tid, "turn-interrupted")
        self.worker.confirm_interrupted.assert_not_called()

    def test_interrupted_retry_rechecks_permission_progress_outside_the_task_view(self):
        tid, _ = self.interrupted_task()

        def advance_cursor(*args):
            with self.store.transaction() as db:
                db.execute("INSERT OR REPLACE INTO permission_progress(task_id,cursor) VALUES (?,99)", (tid,))
            return True

        self.worker.confirm_interrupted.side_effect = advance_cursor
        with self.assertRaisesRegex(ValueError, "核对期间"):
            self.service.retry_interrupted(tid, "turn-interrupted")
        self.assertIsNone(self.service.claim(True))

    def test_interrupted_retry_does_not_reinterpret_applied_permissions(self):
        repo = Repository("web", "前端", "frontend", self.directory / "web", "local-web.git", "dev", True)
        self.service.workspaces.catalog = RepositoryCatalog({"project": {repo.id: repo}})
        self.service.workspaces.source_projects[command().source_instance] = "project"
        tid, _ = self.interrupted_task()
        self.assertEqual(self.worker.interpret_permissions.call_count, 1)
        with self.store.transaction() as db:
            before = [tuple(row) for row in db.execute("SELECT * FROM permission_progress WHERE task_id=?", (tid,))]
            permissions = [
                tuple(row) for row in db.execute("SELECT * FROM repository_permissions WHERE task_id=?", (tid,))
            ]
        self.service.retry_interrupted(tid, "turn-interrupted")
        self.run_turn("result", "已续办")
        self.assertEqual(self.worker.interpret_permissions.call_count, 1)
        with self.store.transaction() as db:
            self.assertEqual(
                before, [tuple(row) for row in db.execute("SELECT * FROM permission_progress WHERE task_id=?", (tid,))]
            )
            self.assertEqual(
                permissions,
                [tuple(row) for row in db.execute("SELECT * FROM repository_permissions WHERE task_id=?", (tid,))],
            )

    def test_slow_router_does_not_block_intake_or_human_reply(self):
        first = self.route(command("first", "123"))
        self.run_turn("question", "哪个版本")
        question = self.store.tasks()[0]
        slow = self.service.accept(command("slow", "456"))
        self.store.close()
        self.open()
        entered = threading.Event()
        release = threading.Event()
        continued = threading.Event()
        routed = threading.Event()

        def slow_route(trigger, candidates):
            if trigger.event_id == "slow":
                entered.set()
                release.wait(4)
            else:
                self.assertIn(slow, [task["id"] for task in candidates])
                routed.set()
            return RoutingDecision("new", None, "独立任务")

        def finish(task, text, session, save):
            if task["id"] == first and text == "版本 1":
                continued.set()
            return WorkerOutput("result", "完成")

        self.router.route.side_effect = slow_route
        self.worker.run_turn.side_effect = finish
        scheduler = Scheduler(self.service)
        try:
            scheduler.start()
            self.assertTrue(entered.wait(2))
            command2 = command("later", "456")
            ticket = self.service.accept(command2)
            self.assertEqual(ticket, self.service.accept(command2))
            self.service.accept(reply(question, "版本 1"))
            scheduler.wake()
            self.assertTrue(continued.wait(2))
            self.assertFalse(routed.is_set())
            release.set()
            self.assertTrue(routed.wait(2))
        finally:
            release.set()
            scheduler.close()

    def test_reopening_bug_does_not_authorize_an_uncertain_turn_to_continue(self):
        original = command()
        tid = self.route(original)

        def interrupted(task, text, session, save):
            save("session", "native-turn")
            raise DeliveryUncertain("断开")

        self.worker.run_turn.side_effect = interrupted
        self.service.execute(self.service.claim(True))
        self.service.sync_issue_status(original.source_instance, original.issue, True, True)
        self.service.sync_issue_status(original.source_instance, original.issue, True, False)
        self.worker.read_turn.return_value = WorkerOutput("question", "过期问题")
        self.assertTrue(self.service.reconcile(tid))
        self.assertEqual(self.store.tasks()[0]["status"], "paused")
        self.assertIsNone(self.service.claim(True))
        self.router.route.return_value = RoutingDecision("existing", tid, "核对后继续")
        self.route(command("new", text="可以继续核对"))
        self.assertEqual(self.service.claim(True).event.event_id, "new")

    def test_ready_tasks_and_human_reply_can_run_at_the_same_time(self):
        self.route(command("waiting", "waiting"))
        self.run_turn("question", "需要版本")
        held = threading.Event()
        lock = threading.Condition()
        seen = []

        def hold(task, text, previous, save):
            with lock:
                seen.append(task["issue"])
                lock.notify_all()
            if not held.wait(5):
                raise TimeoutError("test timeout")
            return WorkerOutput("result", "完成")

        self.worker.run_turn.side_effect = hold
        for i in range(5):
            self.route(command(str(i), str(i)))
        scheduler = Scheduler(self.service)
        scheduler.start()
        try:
            with lock:
                self.assertTrue(lock.wait_for(lambda: len(seen) == 5, timeout=3))
                self.assertCountEqual(seen, [str(i) for i in range(5)])
            self.service.accept(reply(self.store.tasks()[0], "1.1"))
            scheduler.wake()
            with lock:
                self.assertTrue(lock.wait_for(lambda: len(seen) == 6, timeout=3))
                self.assertEqual(seen[-1], "waiting")
        finally:
            held.set()
            scheduler.close()
        self.assertTrue(all(task["status"] == "completed" for task in self.store.tasks()))

    def test_ready_human_reply_is_claimed_before_new_task(self):
        waiting_id = self.route(command("waiting", "waiting"))
        self.run_turn("question", "需要版本")
        waiting = self.store.tasks()[0]
        new_id = self.route(command("new", "new"))
        self.service.accept(reply(waiting, "1.1"))

        self.assertEqual(self.service.claim(True).task["id"], waiting_id)
        self.assertEqual(self.service.claim(True).task["id"], new_id)

    def test_thread_start_failure_leaves_input_queued_for_retry(self):
        self.route(command())
        start = threading.Thread.start
        finished = threading.Event()
        observed = []

        def finish(*_args):
            finished.set()
            return WorkerOutput("result", "完成")

        def start_worker(thread):
            if thread.name == "sa-worker" and not observed:
                observed.append(self.store.tasks()[0]["status"])
                raise RuntimeError("can't start new thread")
            return start(thread)

        self.worker.run_turn.side_effect = finish
        scheduler = Scheduler(self.service)
        with (
            self.assertLogs("sa.tasks.scheduler", level="WARNING"),
            patch.object(threading.Thread, "start", start_worker),
        ):
            try:
                scheduler.start()
                self.assertTrue(finished.wait(4))
            finally:
                scheduler.close()
        self.assertEqual(observed, ["queued"])
        self.assertEqual(self.store.tasks()[0]["status"], "completed")


if __name__ == "__main__":
    unittest.main()
