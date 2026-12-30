"""Worker repository requests through real task state and local Git fixtures.

The model's selected repository and permission interpretation are explicit fixtures;
these tests verify orchestration and enforcement, not natural-language accuracy.
"""

import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from time import monotonic, sleep
from unittest.mock import Mock

from sa.db.store import Store
from sa.errors import BackendError
from sa.repositories import Repository, RepositoryCatalog
from sa.repositories.git import _clone_lock
from sa.routing.router import RoutingDecision
from sa.tasks.service import TaskService
from sa.tasks.workspace_tools import WorkspaceTools
from sa.workers.runtime import WorkerOutput, WorkerToolDeferred
from sa.workers.tools import BoundWorkerTools, WorkerIdentity
from sa.workers.worker import Workers
from tests.test_repository_workflow import git
from tests.test_service import command

WEB = "react-web"
APP = "castloop-app"
READ_REASON = "截图和复现步骤指向 App 首页 Banner，先读取实现确认问题位置"
WRITE_REASON = "已读取 Banner 实现，确认只渲染首张图片，需要修改轮播逻辑"


class RepositorySelectionTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.repos = {}
        for name, role, branch in ((WEB, "frontend", "master"), (APP, "mobile", "dev/1.12_branches")):
            remote, seed = self.root / f"{name}.git", self.root / name
            git(self.root, "init", "--bare", "--initial-branch", branch, str(remote))
            git(self.root, "clone", str(remote), str(seed))
            (seed / "banner.txt").write_text("first-image-only", encoding="utf-8")
            git(seed, "add", "banner.txt")
            git(seed, "commit", "-m", "fixture")
            git(seed, "push", "origin", branch)
            self.repos[name] = Repository(name, role, role, seed, str(remote), branch, True, auto_read=True)
        self.store = Store(self.root / "state")
        self.addCleanup(self.store.close)
        self.router = Mock()
        self.router.route.return_value = RoutingDecision("new", None, "新任务")
        self.worker = Mock()
        self.permission_changes = [(WEB, "allow", "allow"), (APP, "allow", "allow")]
        self.worker.interpret_permissions.side_effect = self.interpret
        self.service = TaskService(
            self.store,
            self.router,
            Workers(lambda identity, tools: Mock(wraps=self.worker)),
            RepositoryCatalog({"project": self.repos}),
        )
        self.service.workspaces.source_projects["coding:team/project"] = "project"
        self.service.workspaces.clone_root = self.root / "task-clones"
        self.executor = Mock()
        self.executor.read_file.side_effect = self.read_file
        self.executor.apply_patch.side_effect = self.apply_patch
        self.tools = WorkspaceTools(self.service.workspaces, self.executor)
        self.sessions = []

    def interpret(self, task, context, save):
        return {
            "decisions": [
                {
                    "message_id": message["id"],
                    "question": "",
                    "changes": [
                        {"repository_id": repo, "read": read, "write": write, "evidence": message["text"]}
                        for repo, read, write in self.permission_changes
                    ],
                }
                for message in context["messages"]
            ]
        }

    @staticmethod
    def read_file(task_id, environment, mounts, repository_id, path, offset, limit):
        mount = next(item for item in mounts if item.repository_id == repository_id)
        return {"text": (mount.path / path).read_text(encoding="utf-8")[offset : offset + limit]}

    @staticmethod
    def apply_patch(task_id, environment, mounts, repository_id, path, old_text, new_text):
        mount = next(item for item in mounts if item.repository_id == repository_id)
        if mount.access != "write":
            raise AssertionError("A read-only mount reached the mutation executor")
        target = mount.path / path
        content = target.read_text(encoding="utf-8")
        if content.count(old_text) != 1:
            raise AssertionError("The fixture patch did not match exactly once")
        target.write_text(content.replace(old_text, new_text), encoding="utf-8")
        return {"changed": True}

    def accept(self):
        self.service.accept(command(text="修复 Banner 轮播问题"))
        self.assertTrue(self.service.route_next())
        self.task_id = self.store.tasks()[0]["id"]

    def task(self):
        tasks = self.store.tasks()
        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0]["id"], self.task_id)
        return tasks[0]

    def step(self, action):
        def respond(task, text, session, save):
            self.sessions.append(session)
            save(session or "worker-session")
            save(session or "worker-session", "turn-" + task["runId"])
            try:
                return action(task)
            except WorkerToolDeferred as deferred:
                return deferred.output

        self.worker.run_turn.side_effect = respond
        run = self.service.claim(True)
        self.assertIsNotNone(run)
        self.service.execute(run)
        self.assertNotIn(self.task()["status"], ("failed", "uncertain"), self.task())
        return run

    def request(self, access, reason, before=None):
        def action(task):
            if before:
                before(task)
            self.tools.call(
                task,
                "workspace_request",
                {
                    "repository_id": APP,
                    "access": access,
                    "reason": reason,
                },
                "request-" + access,
            )
            return WorkerOutput("result", "工作区已就绪")

        return self.step(action)

    def prepare(self):
        run = self.service.claim(True)
        self.assertIsNotNone(run)
        self.assertEqual(run.event.source_instance, "sa:prepare")
        self.service.execute(run)
        task = self.task()
        self.assertEqual(task["status"], "queued", task)
        self.assertEqual(task["repositories"][0]["status"], "ready")
        return task["repositories"][0]

    def patch(self, task):
        return self.tools.call(
            task,
            "workspace_apply_patch",
            {
                "repository_id": APP,
                "path": "banner.txt",
                "old_text": "first-image-only",
                "new_text": "carousel",
            },
            "patch-banner",
        )

    def test_app_read_then_write_preserves_task_session_branch_and_local_changes(self):
        self.accept()
        self.request("read", READ_REASON)
        waiting = self.task()
        self.assertEqual(waiting["repositories"][0]["reason"], READ_REASON)
        self.assertEqual(waiting["repositories"][0]["access"], "read")
        initial = self.prepare()
        path = Path(initial["worktreePath"])
        (path / "existing-note.txt").write_text("retain this task's material", encoding="utf-8")

        def inspect(task):
            ready = self.tools.call(
                task,
                "workspace_request",
                {
                    "repository_id": APP,
                    "access": "read",
                    "reason": READ_REASON,
                },
                "confirm-read",
            )
            self.assertEqual((ready["status"], ready["access"], ready["path"]), ("ready", "read", "/workspace/" + APP))
            listing = self.tools.call(task, "workspace_list", {}, "list-candidates")
            self.assertEqual(
                {item["id"]: item["role"] for item in listing["repositories"]}, {WEB: "frontend", APP: "mobile"}
            )
            app_info = next(item for item in listing["repositories"] if item["id"] == APP)
            self.assertEqual(app_info["effectiveAccess"], "read")
            self.assertEqual(listing["requests"][0]["repoId"], APP)
            self.assertEqual(listing["requests"][0]["reason"], READ_REASON)
            self.assertEqual(listing["requests"][0]["grantedAccess"], "read")
            self.assertNotIn("worktreePath", listing["requests"][0])
            payload = json.dumps(listing, ensure_ascii=False).replace("\\\\", "\\")
            for repository in self.repos.values():
                self.assertNotIn(str(repository.clone_path), payload)
                self.assertNotIn(repository.remote_url, payload)
            self.assertNotIn(str(path), payload)
            result = self.tools.call(
                task,
                "workspace_read",
                {
                    "repository_id": APP,
                    "path": "banner.txt",
                },
                "read-banner",
            )
            self.assertEqual(result["result"]["text"], "first-image-only")
            with self.assertRaisesRegex(ValueError, "读取权限"):
                self.patch(task)
            self.executor.apply_patch.assert_not_called()

        self.request("write", WRITE_REASON, before=inspect)
        upgraded = self.prepare()
        self.assertEqual(upgraded["worktreePath"], initial["worktreePath"])
        self.assertEqual(upgraded["branch"], initial["branch"])
        self.assertEqual(upgraded["baseSha"], initial["baseSha"])
        self.assertEqual(upgraded["grantedAccess"], "write")
        self.assertEqual((path / "existing-note.txt").read_text(encoding="utf-8"), "retain this task's material")

        def repair(task):
            self.assertEqual(self.patch(task)["status"], "completed")
            return WorkerOutput("result", "已修复轮播实现")

        self.step(repair)
        final = self.task()
        self.assertEqual(final["status"], "completed")
        self.assertEqual(final["threadId"], "worker-session")
        self.assertEqual(self.sessions, [None, "worker-session", "worker-session"])
        self.assertEqual((path / "banner.txt").read_text(encoding="utf-8"), "carousel")
        self.assertEqual((self.repos[APP].clone_path / "banner.txt").read_text(encoding="utf-8"), "first-image-only")
        self.assertEqual([item["repoId"] for item in final["repositories"]], [APP])
        self.router.route.assert_called_once()

    def test_app_write_outside_current_scope_asks_once_and_approval_resumes_same_task(self):
        self.permission_changes = [(WEB, "allow", "allow"), (APP, "allow", "deny")]
        self.accept()
        self.request("read", READ_REASON)
        initial = self.prepare()
        self.request("write", WRITE_REASON)
        pending = self.task()
        self.assertEqual(pending["status"], "waiting")
        question = pending["questionId"]
        with self.store.transaction() as db:
            self.service.workspaces.request(db, self.task_id, APP, WRITE_REASON, "write")
        self.assertEqual(self.task()["questionId"], question)
        self.assertEqual(len([m for m in self.task()["messages"] if "是否允许" in m["text"]]), 1)
        self.service.apply_repository_decision(self.task_id, question, "approve")
        self.service.apply_repository_decision(self.task_id, question, "approve")
        ready = self.prepare()
        self.assertEqual(ready["worktreePath"], initial["worktreePath"])
        self.assertEqual(ready["grantedAccess"], "write")
        self.step(lambda task: WorkerOutput("result", "收到批准，继续原任务"))
        self.assertEqual(self.task()["threadId"], "worker-session")
        self.assertEqual(self.task()["workerId"], pending["workerId"])
        self.assertEqual(self.task()["assignmentId"], pending["assignmentId"])

    def test_read_denial_and_unregistered_or_host_selected_repository_cannot_bypass_checks(self):
        self.permission_changes = [(WEB, "allow", "allow"), (APP, "deny", "deny")]
        self.accept()

        def rejected(task):
            for name, arguments in (
                ("workspace_read", {"repository_id": APP, "path": "banner.txt"}),
                (
                    "workspace_apply_patch",
                    {
                        "repository_id": APP,
                        "path": "banner.txt",
                        "old_text": "first-image-only",
                        "new_text": "forbidden",
                    },
                ),
                ("workspace_exec", {"repository_id": APP, "argv": ["cat", "banner.txt"]}),
                ("workspace_request", {"repository_id": "unknown", "access": "read", "reason": READ_REASON}),
                (
                    "workspace_request",
                    {"repository_id": str(self.repos[APP].clone_path), "access": "read", "reason": READ_REASON},
                ),
                (
                    "workspace_request",
                    {"repository_id": APP, "access": "read", "reason": READ_REASON, "task_id": "another-task"},
                ),
                (
                    "workspace_request",
                    {"repository_id": APP, "access": "read", "reason": READ_REASON, "clone_path": str(self.root)},
                ),
            ):
                with self.subTest(tool=name, arguments=arguments), self.assertRaises(ValueError):
                    self.tools.call(task, name, arguments, "rejected-" + name)
            self.tools.call(
                task,
                "workspace_request",
                {
                    "repository_id": APP,
                    "access": "read",
                    "reason": READ_REASON,
                },
                "read-needs-approval",
            )
            self.fail("Read denial unexpectedly returned a ready workspace")

        self.step(rejected)
        pending = self.task()
        self.assertEqual(pending["status"], "waiting")
        self.assertEqual(pending["repositories"][0]["status"], "pending")
        self.assertFalse(pending["repositories"][0]["worktreePath"])
        self.executor.read_file.assert_not_called()
        self.executor.execute.assert_not_called()
        self.executor.apply_patch.assert_not_called()

    def test_write_request_is_pending_until_prepared_then_ready_allows_patch(self):
        self.accept()

        def request_write(task):
            with self.assertRaisesRegex(ValueError, "有效权限"):
                self.patch(task)
            with self.assertRaises(WorkerToolDeferred) as pending:
                self.tools.call(
                    task,
                    "workspace_request",
                    {
                        "repository_id": APP,
                        "access": "write",
                        "reason": WRITE_REASON,
                    },
                    "request-write",
                )
            self.assertEqual(pending.exception.output, WorkerOutput("repository_request", WRITE_REASON, APP, "write"))
            with self.store.transaction() as db:
                operation = db.execute("SELECT * FROM workspace_operations WHERE task_id=?", (task["id"],)).fetchone()
                self.assertEqual(operation["state"], "pending")
                self.assertEqual(json.loads(operation["arguments"])["access"], "write")
            # A published request is not a mounted write grant, even in this same Turn.
            with self.assertRaisesRegex(ValueError, "有效权限"):
                self.patch(task)
            self.executor.apply_patch.assert_not_called()
            return pending.exception.output

        self.step(request_write)
        queued = self.task()
        self.assertEqual(queued["repositories"][0]["status"], "preparing")
        self.assertFalse(queued["repositories"][0]["worktreePath"])
        ready_record = self.prepare()

        def continue_write(task):
            ready = self.tools.call(
                task,
                "workspace_request",
                {
                    "repository_id": APP,
                    "access": "write",
                    "reason": WRITE_REASON,
                },
                "confirm-write",
            )
            self.assertEqual(
                ready,
                {
                    "status": "ready",
                    "repositoryId": APP,
                    "access": "write",
                    "path": "/workspace/" + APP,
                    "environment": "default",
                },
            )
            self.assertEqual(self.patch(task)["status"], "completed")
            return WorkerOutput("result", "写入权限就绪后完成修改")

        self.step(continue_write)
        self.assertEqual(self.task()["status"], "completed")
        self.assertEqual(Path(ready_record["worktreePath"], "banner.txt").read_text(encoding="utf-8"), "carousel")
        self.executor.apply_patch.assert_called_once()

    def claim_worktree_preparation(self, issue, repo_id):
        self.service.accept(replace(command(event=issue, issue=issue), workspace_kind="worktree"))
        self.assertTrue(self.service.route_next())
        self.worker.run_turn.return_value = WorkerOutput("repository_request", READ_REASON, repo_id, "read")
        self.service.execute(self.service.claim(True))
        run = self.service.claim(True)
        self.assertIsNotNone(run)
        self.assertEqual(run.event.source_instance, "sa:prepare")
        return run

    def await_repository_status(self, run, expected):
        deadline = monotonic() + 4
        while True:
            task = next(t for t in self.store.tasks() if t["id"] == run.task["id"])
            if task["repositories"][0]["status"] == expected:
                return task
            if monotonic() >= deadline:
                self.fail(f"Expected {expected} for {run.task['issue']}, got {task['repositories']}")
            sleep(0.02)

    def test_busy_worktree_waits_while_another_clone_prepares(self):
        self.tools.worktree_enabled = True
        runs = [
            self.claim_worktree_preparation(issue, repo_id)
            for issue, repo_id in [("123", APP), ("124", APP), ("125", WEB)]
        ]
        app_git = self.repos[APP].clone_path / ".git"
        with ThreadPoolExecutor(max_workers=3) as pool:
            with _clone_lock(app_git):
                pending = []
                for run in runs[:2]:
                    pending.append(pool.submit(self.service.execute, run))
                    task = self.await_repository_status(run, "waiting_workspace")
                    self.assertFalse(task["retryable"])
                web = pool.submit(self.service.execute, runs[2])
                web.result(timeout=10)
                self.await_repository_status(runs[2], "ready")
                self.assertTrue(all(not job.done() for job in pending))
            for job in pending:
                job.result(timeout=12)

        app_a, app_b = (self.await_repository_status(run, "ready")["repositories"][0] for run in runs[:2])
        self.assertNotEqual(app_a["worktreePath"], app_b["worktreePath"])
        self.assertNotEqual(app_a["branch"], app_b["branch"])
        self.assertEqual(app_a["baseSha"], app_b["baseSha"])

    def test_stopping_while_waiting_for_worktree_preserves_preparation_for_restart(self):
        run = self.claim_worktree_preparation("123", APP)
        app_git = self.repos[APP].clone_path / ".git"
        with ThreadPoolExecutor() as pool:
            with _clone_lock(app_git):
                pending = pool.submit(self.service.execute, run)
                self.await_repository_status(run, "waiting_workspace")
                self.service.workspaces.stop()
                pending.result(timeout=3)
                self.assertEqual(self.store.tasks()[0]["status"], "queued")

        self.store.close()
        self.store = Store(self.root / "state")
        self.addCleanup(self.store.close)
        restarted = TaskService(self.store, self.router, self.service.workers, self.service.workspaces.catalog)
        restarted.workspaces.source_projects["coding:team/project"] = "project"
        resumed = restarted.claim(True)
        self.assertEqual(resumed.event.event_id, run.event.event_id)
        restarted.execute(resumed)
        task = self.await_repository_status(resumed, "ready")
        self.assertEqual(task["id"], run.task["id"])

    def test_two_active_tasks_write_same_repository_in_separate_clones(self):
        self.accept()
        task_a = self.task_id
        self.request("write", WRITE_REASON)
        record_a = self.prepare()
        run_a = self.service.claim(True)
        self.assertEqual(run_a.task["id"], task_a)
        self.assertTrue(self.service.resolve_permissions(run_a))

        self.service.accept(command(event="2", issue="124", text="修复另一张 App BUG"))
        self.assertTrue(self.service.route_next())
        task_b = next(task["id"] for task in self.store.tasks() if task["issue"] == "124")

        def request_second(task, text, session, save):
            self.assertEqual(task["id"], task_b)
            save("worker-session-b")
            save("worker-session-b", "turn-" + task["runId"])
            with self.assertRaises(WorkerToolDeferred) as pending:
                self.tools.call(
                    task,
                    "workspace_request",
                    {
                        "repository_id": APP,
                        "access": "write",
                        "reason": "独立 BUG 的 App 修复",
                    },
                    "request-write",
                )
            return pending.exception.output

        self.worker.run_turn.side_effect = request_second
        request_b = self.service.claim(True)
        self.assertEqual(request_b.task["id"], task_b)
        self.service.execute(request_b)
        prepare_b = self.service.claim(True)
        self.assertEqual(prepare_b.task["id"], task_b)
        self.assertEqual(prepare_b.event.source_instance, "sa:prepare")
        self.service.execute(prepare_b)
        record_b = next(task for task in self.store.tasks() if task["id"] == task_b)["repositories"][0]
        self.assertEqual(record_b["status"], "ready", record_b)
        self.assertEqual(record_b["grantedAccess"], "write")
        self.assertNotEqual(record_a["worktreePath"], record_b["worktreePath"])
        self.assertNotEqual(record_a["branch"], record_b["branch"])
        run_b = self.service.claim(True)
        self.assertEqual(run_b.task["id"], task_b)
        self.assertTrue(self.service.resolve_permissions(run_b))
        self.assertEqual(
            {task["id"]: task["status"] for task in self.store.tasks()}, {task_a: "running", task_b: "running"}
        )

        tools_a = BoundWorkerTools(WorkerIdentity.from_task(run_a.task), self.tools)
        tools_b = BoundWorkerTools(WorkerIdentity.from_task(run_b.task), self.tools)
        for run, bound, own_record, other_record, text in (
            (run_a, tools_a, record_a, record_b, "task-a-carousel"),
            (run_b, tools_b, record_b, record_a, "task-b-carousel"),
        ):
            ready = bound.call(
                run.task,
                "workspace_request",
                {
                    "repository_id": APP,
                    "access": "write",
                    "reason": WRITE_REASON,
                },
                "confirm-write",
            )
            self.assertEqual((ready["status"], ready["access"], ready["path"]), ("ready", "write", "/workspace/" + APP))
            # Identical model-visible paths resolve only through this Task's mount table.
            result = bound.call(
                run.task,
                "workspace_apply_patch",
                {
                    "repository_id": APP,
                    "path": "banner.txt",
                    "old_text": "first-image-only",
                    "new_text": text,
                },
                "same-call-id",
            )
            self.assertEqual(result["status"], "completed")
            call = self.executor.apply_patch.call_args
            self.assertEqual(call.args[0], run.task["id"])
            self.assertEqual(
                [(mount.repository_id, str(mount.path), mount.access) for mount in call.args[2]],
                [(APP, own_record["worktreePath"], "write")],
            )
            for key, value in (
                ("task_id", task_b if run.task["id"] == task_a else task_a),
                ("clone_path", other_record["worktreePath"]),
            ):
                with self.assertRaisesRegex(ValueError, "额外字段"):
                    bound.call(
                        run.task,
                        "workspace_read",
                        {
                            "repository_id": APP,
                            "path": "banner.txt",
                            key: value,
                        },
                        "foreign-" + key,
                    )
            with self.assertRaisesRegex(ValueError, "未登记"):
                bound.call(
                    run.task,
                    "workspace_read",
                    {
                        "repository_id": other_record["worktreePath"],
                        "path": "banner.txt",
                    },
                    "foreign-repository",
                )
            for index, cwd in enumerate((other_record["worktreePath"], "../other-task", "/workspace/other-task")):
                rejected = bound.call(
                    run.task,
                    "workspace_exec",
                    {
                        "repository_id": APP,
                        "argv": ["cat", "banner.txt"],
                        "cwd": cwd,
                    },
                    "foreign-cwd-" + str(index),
                )
                self.assertEqual(rejected["status"], "failed")
            self.executor.execute.assert_not_called()
        with self.assertRaisesRegex(BackendError, "身份"):
            tools_a.call(run_b.task, "workspace_read", {"repository_id": APP, "path": "banner.txt"}, "foreign-task")
        for record, expected in ((record_a, "task-a-carousel"), (record_b, "task-b-carousel")):
            self.assertEqual(Path(record["worktreePath"], "banner.txt").read_text(encoding="utf-8"), expected)
        self.assertEqual((self.repos[APP].clone_path / "banner.txt").read_text(encoding="utf-8"), "first-image-only")


if __name__ == "__main__":
    unittest.main()
