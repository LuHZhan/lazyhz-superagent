"""Permission effects and recovery, using explicit model-output fixtures."""

import copy
import json
import sqlite3
import threading
import unittest
from contextlib import closing
from unittest.mock import Mock
from uuid import uuid4

import tests.test_workspace_tools as fixtures
from sa.db.store import Store
from sa.routing.router import RoutingDecision
from sa.sources.trigger import Trigger
from sa.tasks.service import TaskService
from sa.tasks.workspace_tools import WorkspaceTools
from sa.workers.runtime import DeliveryUncertain, WorkerOutput
from sa.workers.worker import Workers
from tests.test_service import command


class PermissionWorkflow(unittest.TestCase):
    accept = fixtures.WorkspaceToolsTest.accept
    request = fixtures.WorkspaceToolsTest.request
    prepare = fixtures.WorkspaceToolsTest.prepare
    claim_tools = fixtures.WorkspaceToolsTest.claim_tools

    def setUp(self):
        fixtures.WorkspaceToolsTest.setUp(self)
        # These are declared expectations for synthetic user messages, not a
        # language parser. Production never uses this fixture as a fallback.
        self.intents = {
            "修这张 BUG": [("web", "allow", "allow"), ("api", "allow", "allow")],
            "前端已有修改保持不动": [("web", "keep", "deny")],
            "禁止读取后端": [("api", "deny", "deny")],
            "只改前端": [("web", "allow", "allow"), ("api", "keep", "deny")],
            "申请修改后端，等待我批准": [],
            "补充复现资料": [],
            "后端读取范围还需确认": [("api", "ask", "keep")],
        }
        self.questions = {"后端读取范围还需确认": "后端允许读取哪些资料？"}
        self.contexts = []
        self.worker.interpret_permissions.side_effect = self.interpret
        self.worker.read_permissions.side_effect = None
        self.event_number = 1

    def response(self, context):
        decisions = []
        for message in context["messages"]:
            self.assertIn(message["text"], self.intents)
            changes = [
                {"repository_id": repo, "read": read, "write": write, "evidence": message["text"]}
                for repo, read, write in self.intents[message["text"]]
            ]
            decisions.append(
                {"message_id": message["id"], "changes": changes, "question": self.questions.get(message["text"], "")}
            )
        return {"decisions": decisions}

    def interpret(self, task, context, save):
        self.assertEqual(set(task), {"id", "workerId", "assignmentId"})
        self.assertNotIn("description", context)
        self.assertNotIn("history", context)
        self.contexts.append(copy.deepcopy(context))
        session, turn = "permission-" + uuid4().hex, "permission-turn-" + uuid4().hex
        save(session)
        save(session, turn)
        return self.response(context)

    def finish_worker(self, task, text, session, save):
        save(session or "execution-thread")
        save(session or "execution-thread", "execution-turn-" + uuid4().hex)
        return WorkerOutput("result", "验证完成")

    def finish_feedback(self):
        self.worker.run_turn.side_effect = self.finish_worker
        run = self.service.claim(True)
        self.assertIsNotNone(run)
        self.service.execute(run)
        self.assertEqual(self.store.tasks()[0]["status"], "completed")

    def ready_both(self):
        self.accept()
        self.request("web")
        self.prepare()
        self.request("api")
        self.prepare()
        self.finish_feedback()

    def later(self, text):
        self.event_number += 1
        task = self.store.tasks()[0]
        self.router.route.return_value = RoutingDecision("existing", task["id"], "继续原任务")
        self.service.accept(command(event=str(self.event_number), text=text))
        self.assertTrue(self.service.route_next())
        self.assertEqual(len(self.store.tasks()), 1)
        return task["id"]

    def effects(self, repository):
        with self.store.transaction() as db:
            task = db.execute("SELECT * FROM tasks").fetchone()
            repo = self.service.workspaces._repositories(task)[repository]
            return self.service.workspaces.permissions.effects(db, task, repo)

    def reopen(self):
        catalog = self.service.workspaces.catalog
        self.store.close()
        self.store = Store(self.root / "state")
        self.addCleanup(self.store.close)
        self.service = TaskService(
            self.store, self.router, Workers(lambda identity, tools: Mock(wraps=self.worker)), catalog
        )
        self.service.workspaces.source_projects["coding:team/project"] = "project"
        self.service.workspaces.clone_root = self.root / "workspaces"
        self.tools = WorkspaceTools(self.service.workspaces, self.executor)

    def test_forbid_write_preserves_read_and_other_repository_write(self):
        self.ready_both()
        self.later("前端已有修改保持不动")
        run = self.claim_tools()
        result = self.tools.call(run.task, "workspace_read", {"repository_id": "web", "path": "app.txt"}, "read-web")
        self.assertEqual(result["status"], "completed")
        mounts = self.executor.read_file.call_args.args[2]
        self.assertEqual({item.repository_id: item.access for item in mounts}, {"web": "read", "api": "write"})
        with self.assertRaisesRegex(ValueError, "读取权限"):
            self.tools.call(
                run.task,
                "workspace_apply_patch",
                {
                    "repository_id": "web",
                    "path": "app.txt",
                    "old_text": "before",
                    "new_text": "after",
                },
                "forbidden-web",
            )
        result = self.tools.call(
            run.task,
            "workspace_apply_patch",
            {
                "repository_id": "api",
                "path": "app.txt",
                "old_text": "before",
                "new_text": "after",
            },
            "allowed-api",
        )
        self.assertEqual(result["status"], "completed")
        self.assertEqual(self.effects("web"), {"read": "allow", "write": "deny"})

    def test_explicit_read_denial_removes_mount_without_affecting_other_repo(self):
        self.ready_both()
        self.later("禁止读取后端")
        run = self.claim_tools()
        for tool, args in (
            ("workspace_read", {"repository_id": "api", "path": "app.txt"}),
            ("workspace_exec", {"repository_id": "api", "argv": ["python3", "-V"]}),
        ):
            with self.assertRaisesRegex(ValueError, "有效权限"):
                self.tools.call(run.task, tool, args, "denied-" + tool)
        self.tools.call(run.task, "workspace_read", {"repository_id": "web", "path": "app.txt"}, "read-web")
        mounts = self.executor.read_file.call_args.args[2]
        self.assertEqual([(item.repository_id, item.access) for item in mounts], [("web", "write")])
        self.assertEqual(self.effects("api"), {"read": "deny", "write": "deny"})
        self.executor.execute.assert_not_called()

    def test_formal_approval_restores_original_task_after_restart(self):
        self.ready_both()
        before = self.store.tasks()[0]
        self.later("禁止读取后端")
        self.finish_feedback()
        self.later("申请修改后端，等待我批准")
        self.request("api", "write")
        pending = self.store.tasks()[0]
        self.assertEqual(pending["status"], "waiting")
        question = pending["questionId"]
        calls = self.worker.interpret_permissions.call_count
        self.reopen()
        self.assertEqual(self.store.tasks()[0]["questionId"], question)
        self.service.apply_repository_decision(before["id"], question, "approve")
        self.service.apply_repository_decision(before["id"], question, "approve")
        self.prepare()
        run = self.claim_tools()
        self.tools.call(run.task, "workspace_read", {"repository_id": "api", "path": "app.txt"}, "read-approved")
        self.tools.call(
            run.task,
            "workspace_apply_patch",
            {
                "repository_id": "api",
                "path": "app.txt",
                "old_text": "before",
                "new_text": "after",
            },
            "write-approved",
        )
        self.worker.run_turn.side_effect = self.finish_worker
        self.service.execute(run)
        after = self.store.tasks()[0]
        for key in ("id", "workerId", "assignmentId", "threadId"):
            self.assertEqual(after[key], before[key])
        self.assertEqual(after["repositories"][1]["worktreePath"], before["repositories"][1]["worktreePath"])
        self.assertEqual(self.worker.interpret_permissions.call_count, calls)
        self.assertEqual(self.effects("api"), {"read": "allow", "write": "allow"})
        self.assertEqual(len([m for m in after["messages"] if "是否允许" in m["text"]]), 1)

    def test_already_applied_input_does_not_call_interpreter_again(self):
        self.accept()
        run = self.claim_tools()
        self.assertTrue(self.service.resolve_permissions(run))
        self.assertTrue(self.service.resolve_permissions(run))
        self.assertEqual(self.worker.interpret_permissions.call_count, 1)
        self.assertIsNone(self.store.tasks()[0]["threadId"])
        with self.store.transaction() as db:
            self.assertEqual(
                db.execute("SELECT count(*) FROM permission_batches WHERE state='applied'").fetchone()[0], 1
            )

    def test_pending_new_instruction_stops_old_tools_and_drops_stale_question(self):
        self.ready_both()
        self.later("补充复现资料")
        entered, stopped, release = threading.Event(), threading.Event(), threading.Event()
        errors = []

        def execute(*args, **kwargs):
            entered.set()
            if not release.wait(10):
                raise AssertionError("测试未释放模拟容器操作")
            return {"status": "cancelled", "exitCode": 137}

        def worker(task, text, session, save):
            self.tools.call(task, "workspace_exec", {"repository_id": "web", "argv": ["sleep", "10"]}, "running")
            return WorkerOutput("question", "过期回合的问题不应发布")

        def execute_run():
            try:
                self.service.execute(run)
            except BaseException as error:  # noqa: BLE001 - 把测试线程的退出和异常交给主线程断言，避免漏报。
                errors.append(error)

        self.executor.execute.side_effect = execute
        self.executor.stop_task.side_effect = lambda _: stopped.set()
        self.worker.run_turn.side_effect = worker
        run = self.service.claim(True)
        thread = threading.Thread(target=execute_run)
        thread.start()
        try:
            self.assertTrue(entered.wait(5))
            self.later("前端已有修改保持不动")
            with self.assertRaisesRegex(ValueError, "权限意图尚未核对"):
                self.tools.call(run.task, "workspace_read", {"repository_id": "web", "path": "app.txt"}, "late-read")
            self.assertTrue(stopped.wait(5), "新权限输入没有停止旧容器操作")
        finally:
            release.set()
            thread.join(10)
        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])
        self.assertTrue(stopped.is_set())
        task = self.store.tasks()[0]
        self.assertEqual(task["status"], "queued")
        self.assertIsNone(task["questionId"])
        self.assertNotIn("过期回合的问题不应发布", [m["text"] for m in task["messages"]])
        self.assertEqual(task["workspaceOperations"][0]["state"], "cancelled")

    def assert_parser_recovery(self, failure):
        self.ready_both()
        original = self.store.tasks()[0]
        self.later("前端已有修改保持不动")
        captured = {}

        def disconnect(task, context, save):
            captured["result"] = self.response(context)
            save("permission-disconnected")
            save("permission-disconnected", "permission-turn-disconnected")
            raise failure

        self.worker.interpret_permissions.side_effect = disconnect
        run = self.service.claim(True)
        if isinstance(failure, SystemExit):
            with self.assertRaises(SystemExit):
                self.service.resolve_permissions(run)
        else:
            self.assertFalse(self.service.resolve_permissions(run))
        calls = self.worker.interpret_permissions.call_count
        self.reopen()
        task = self.store.tasks()[0]
        self.assertEqual(task["status"], "uncertain")
        self.assertTrue(task["reconcilable"])
        self.assertEqual(task["threadId"], original["threadId"])
        self.worker.read_permissions.return_value = captured["result"]
        self.assertTrue(self.service.reconcile(task["id"]))
        self.worker.read_turn.assert_not_called()
        self.worker.read_permissions.assert_called_once()
        self.assertEqual(self.store.tasks()[0]["threadId"], original["threadId"])
        run = self.claim_tools()
        self.assertEqual(self.worker.interpret_permissions.call_count, calls)
        self.tools.call(run.task, "workspace_read", {"repository_id": "web", "path": "app.txt"}, "after-reconcile")
        self.assertEqual(self.effects("web"), {"read": "allow", "write": "deny"})

    def test_interpreter_disconnect_reconciles_without_replay_or_session_pollution(self):
        self.assert_parser_recovery(DeliveryUncertain("模拟解析回合断开"))

    def test_interpreter_process_crash_recovers_pending_attempt(self):
        self.assert_parser_recovery(SystemExit("模拟进程崩溃"))

    def test_forged_repository_message_or_evidence_cannot_grant_permission(self):
        self.accept()
        task_id = self.store.tasks()[0]["id"]
        for kind in ("repository", "message", "evidence"):
            with self.subTest(kind=kind):

                def forged(task, context, save, kind=kind):
                    result = self.response(context)
                    decision = result["decisions"][0]
                    if kind == "repository":
                        decision["changes"][0]["repository_id"] = "unregistered"
                    elif kind == "message":
                        decision["message_id"] = "someone-else"
                    else:
                        decision["changes"][0]["evidence"] = "并不存在的授权原文"
                    return result

                self.worker.interpret_permissions.side_effect = forged
                run = self.service.claim(True)
                self.service.execute(run)
                self.assertEqual(self.store.tasks()[0]["status"], "failed")
                self.assertEqual(self.effects("web")["write"], "ask")
                self.worker.run_turn.assert_not_called()
                if kind != "evidence":
                    self.service.retry(task_id)

    def test_legacy_formal_approval_is_not_overwritten_by_older_scope(self):
        self.ready_both()
        self.later("只改前端")
        self.request("api", "write")
        task = self.store.tasks()[0]
        self.service.apply_repository_decision(task["id"], task["questionId"], "approve")
        self.prepare()
        self.finish_feedback()
        with self.store.transaction() as db:
            db.execute("DELETE FROM permission_batches")
            db.execute("DELETE FROM repository_permissions")
            db.execute("DELETE FROM permission_progress")
            db.execute("PRAGMA user_version=3")
        self.reopen()
        self.later("补充复现资料")
        run = self.claim_tools()
        self.assertEqual(self.effects("api"), {"read": "allow", "write": "allow"})
        self.tools.call(
            run.task,
            "workspace_apply_patch",
            {
                "repository_id": "api",
                "path": "app.txt",
                "old_text": "before",
                "new_text": "after",
            },
            "migrated-approved",
        )
        self.assertEqual([m["text"] for m in self.contexts[-1]["messages"]], ["修这张 BUG", "只改前端", "补充复现资料"])

    def test_write_decision_does_not_consume_unresolved_read_restriction(self):
        self.ready_both()
        self.later("只改前端")
        self.request("api", "write")
        task = self.store.tasks()[0]
        self.assertEqual(task["status"], "waiting")
        question = task["questionId"]
        self.later("禁止读取后端")
        self.service.apply_repository_decision(task["id"], question, "deny")
        run = self.claim_tools()
        self.assertEqual(self.effects("api"), {"read": "deny", "write": "deny"})
        with self.assertRaisesRegex(ValueError, "有效权限"):
            self.tools.call(run.task, "workspace_read", {"repository_id": "api", "path": "app.txt"}, "denied-read")

    def test_ambiguous_read_preserves_explicit_write_denial(self):
        self.ready_both()
        self.later("禁止读取后端")
        self.finish_feedback()
        self.later("后端读取范围还需确认")
        run = self.service.claim(True)
        self.assertFalse(self.service.resolve_permissions(run))
        self.assertEqual(self.effects("api"), {"read": "ask", "write": "deny"})
        task = self.store.tasks()[0]
        self.assertEqual(task["status"], "waiting")
        self.assertEqual([m["text"] for m in task["messages"]].count("后端允许读取哪些资料？"), 1)

    def test_new_source_instruction_resumes_task_waiting_for_permission_clarification(self):
        self.ready_both()
        original = self.store.tasks()[0]
        self.later("禁止读取后端")
        self.finish_feedback()
        self.later("后端读取范围还需确认")
        run = self.service.claim(True)
        self.service.execute(run)
        waiting = self.store.tasks()[0]
        self.assertEqual(waiting["status"], "waiting")
        self.assertIsNotNone(waiting["questionId"])

        # A new @SA instruction enters through the source, rather than replying
        # to questionId. Routing it to the original Task must make it runnable.
        self.intents["允许读取后端"] = [("api", "allow", "keep")]
        calls = self.worker.interpret_permissions.call_count
        self.later("允许读取后端")
        queued = self.store.tasks()[0]
        self.assertEqual(queued["status"], "queued")
        self.assertIsNone(queued["questionId"])
        self.finish_feedback()
        task = self.store.tasks()[0]
        for key in ("id", "workerId", "assignmentId", "threadId"):
            self.assertEqual(task[key], original[key])
        self.assertEqual(self.worker.interpret_permissions.call_count, calls + 1)
        self.assertEqual(self.effects("api"), {"read": "allow", "write": "deny"})
        self.assertEqual([m["text"] for m in task["messages"]].count("后端允许读取哪些资料？"), 1)

    def test_permission_clarification_delivers_original_follow_up_to_execution_session(self):
        self.accept("补充复现资料")
        self.request("web", "read")
        self.prepare()
        self.finish_feedback()
        original = self.store.tasks()[0]
        task_id = original["id"]
        instruction = "修复章节详情弹层，保留其他入口"
        answer = "只改前端"
        self.intents[instruction] = []
        self.questions[instruction] = "这次修复针对哪个仓库？"
        follow_up = Trigger(
            "localhost",
            "localhost",
            "follow-up:fix",
            f"localhost:{task_id}",
            "",
            "",
            "owner",
            instruction,
            task_id=task_id,
        )
        self.service.accept(follow_up)
        calls = self.worker.run_turn.call_count
        self.service.execute(self.service.claim(True))
        pending = self.store.tasks()[0]
        self.assertEqual(pending["status"], "waiting")
        self.assertEqual(self.worker.run_turn.call_count, calls)
        self.reopen()

        question_id = pending["questionId"]
        reply = Trigger(
            "localhost",
            "localhost",
            question_id,
            f"localhost:{task_id}",
            "",
            "",
            "owner",
            answer,
            task_id=task_id,
            reply_to=question_id,
        )
        self.service.accept(reply)
        self.service.accept(reply)
        self.finish_feedback()
        task, text, session, _ = self.worker.run_turn.call_args.args
        self.assertEqual((task["id"], session), (task_id, original["threadId"]))
        self.assertIn(instruction, text)
        self.assertIn(self.questions[instruction], text)
        self.assertIn(answer, text)
        self.assertEqual(self.worker.run_turn.call_count, calls + 1)
        self.assertEqual([m["text"] for m in self.contexts[-1]["messages"]], [answer])
        self.assertEqual(self.effects("web")["write"], "allow")
        self.assertEqual(self.store.tasks()[0]["repositories"][0]["grantedAccess"], "read")

    def resolve_batches(self):
        for _ in range(10):
            run = self.service.claim(True)
            self.assertIsNotNone(run)
            if self.service.resolve_permissions(run):
                return
            self.assertEqual(self.store.tasks()[0]["status"], "queued")
        self.fail("权限消息分批处理未收敛")

    def test_more_than_64_messages_are_applied_once_in_order(self):
        self.accept()
        for _ in range(64):
            self.later("补充复现资料")
        self.resolve_batches()
        self.assertEqual([len(context["messages"]) for context in self.contexts], [64, 1])
        ids = [message["id"] for context in self.contexts for message in context["messages"]]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(ids, sorted(ids, key=lambda value: int(value.split(":")[1])))
        self.worker.run_turn.assert_not_called()

    def test_context_size_is_bounded_without_truncating_owner_text(self):
        self.accept()
        texts = [str(index) + "补" * 35000 for index in range(3)]
        for text in texts:
            self.intents[text] = []
            self.later(text)
        self.resolve_batches()
        self.assertEqual(len(self.contexts), 2)
        self.assertTrue(
            all(len(json.dumps(context, ensure_ascii=False).encode("utf-8")) <= 262144 for context in self.contexts)
        )
        self.assertEqual([m["text"] for context in self.contexts for m in context["messages"]], ["修这张 BUG", *texts])

    def test_oversized_single_message_is_blocked_before_model_call(self):
        self.accept("补" * 40001)
        run = self.service.claim(True)
        self.service.execute(run)
        self.worker.interpret_permissions.assert_not_called()
        self.worker.run_turn.assert_not_called()
        self.assertEqual(self.store.tasks()[0]["status"], "failed")
        self.assertEqual(self.effects("web")["write"], "ask")
        with self.store.transaction() as db:
            task = db.execute("SELECT * FROM tasks").fetchone()
            self.assertIsNone(task["run_id"])
            self.assertIn("40000", task["error"])
            self.assertEqual(db.execute("SELECT count(*) FROM events WHERE state='running'").fetchone()[0], 0)

    def test_schema4_migration_preserves_policy_and_uncertain_attempt(self):
        self.ready_both()
        self.later("前端已有修改保持不动")
        self.finish_feedback()
        self.later("禁止读取后端")

        def disconnect(task, context, save):
            save("migrating-permission-session")
            save("migrating-permission-session", "migrating-permission-turn")
            raise DeliveryUncertain("迁移前解析连接中断")

        self.worker.interpret_permissions.side_effect = disconnect
        run = self.service.claim(True)
        self.assertFalse(self.service.resolve_permissions(run))
        with self.store.transaction() as db:
            original = [dict(row) for row in db.execute("SELECT * FROM repository_permissions ORDER BY repo_id")]
            batch = dict(db.execute("SELECT * FROM permission_batches WHERE state='uncertain'").fetchone())
        self.store.close()
        with closing(sqlite3.connect(self.root / "state" / "tasks.sqlite3")) as db, db:
            db.execute("ALTER TABLE repository_permissions DROP COLUMN read_revision")
            db.execute("ALTER TABLE repository_permissions DROP COLUMN write_revision")
            db.execute("PRAGMA user_version=4")
        for _ in range(2):
            self.reopen()
            with self.store.transaction() as db:
                self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 11)
                self.assertEqual(db.execute("SELECT count(*) FROM verification_runs").fetchone()[0], 0)
                actual = [dict(row) for row in db.execute("SELECT * FROM repository_permissions ORDER BY repo_id")]
                expected = [
                    row | {"read_revision": row["revision"], "write_revision": row["revision"]} for row in original
                ]
                self.assertEqual(actual, expected)
                self.assertEqual(
                    dict(db.execute("SELECT * FROM permission_batches WHERE id=?", (batch["id"],)).fetchone()), batch
                )
            self.assertEqual(self.effects("web"), {"read": "allow", "write": "deny"})
            self.assertEqual(self.store.tasks()[0]["status"], "uncertain")
            self.assertTrue(self.store.tasks()[0]["reconcilable"])


if __name__ == "__main__":
    unittest.main()
