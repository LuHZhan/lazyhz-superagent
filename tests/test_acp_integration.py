"""用真实 ACP 和 MCP 子进程验证任务入口与恢复，替换模型、Git 和 Docker 边界。"""

import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import TypedDict
from unittest.mock import patch

from sa.db.permission_dao import PermissionDAO
from sa.errors import BackendError
from sa.execution.docker import DockerExecutor
from sa.execution.environments import Environment, EnvironmentCatalog
from sa.repositories import Worktree
from sa.web import Workbench
from sa.workers.delivery import Delivery
from sa.workers.runtime import DeliveryUncertain
from tests.test_local_worker_workbench import local_workbench
from tests.test_workbench import request

AGENT = Path(__file__).resolve().parent / "fixtures" / "acp_agent.py"


class Task(TypedDict):
    id: str
    workerId: str
    assignmentId: str
    workerTypeId: str
    threadId: str | None
    questionId: str | None
    questionKind: str | None
    messages: list[dict[str, str]]
    status: str
    error: str | None
    workspaceOperations: list[dict[str, object]]


class Session(TypedDict):
    peer: str
    cwd: str
    turns: int
    loads: int
    tools: list[str]


class ACPIntegrationTest(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.config = self.root / ".sa"
        self.sessions = self.root / "sessions"
        self.config.mkdir()
        self.sessions.mkdir()
        self.enterContext(patch.dict(os.environ, SA_TEST_PRIVATE="not-for-the-agent"))
        (self.config / "environments.toml").write_text(
            '[environments.default]\nimage="fixture:local"\nnetwork="none"\n',
            encoding="utf-8",
        )
        (self.config / "repositories.toml").write_text(
            "[projects.test]\nauto_read=[]\nauto_repair=[]\n"
            '[projects.test.repositories.web]\nrole="frontend"\ndescription="测试仓库"\n'
            f"clone_path={json.dumps(str(self.root / 'seed'))}\n"
            f'remote_url={json.dumps(str(self.root / "remote.git"))}\nbase_branch="dev"\n',
            encoding="utf-8",
        )
        self.configure(claude="claude")

    def configure(self, **peers: str) -> None:
        """同一脚本模拟不同实现，更换 peer 参数会改变配置指纹。"""
        types = []
        for type_id, peer in peers.items():
            args = ["-B", str(AGENT), str(self.sessions), peer]
            types.append(
                f'[types.{type_id}]\nname="{type_id}"\nruntime="acp"\n'
                f"command={json.dumps(sys.executable)}\nargs={json.dumps(args)}\nisolation_verified=true\n"
            )
        (self.config / "workers.toml").write_text("\n".join(types), encoding="utf-8")

    def session(self, session_id: str | None) -> Session:
        assert session_id is not None
        return json.loads((self.sessions / (session_id + ".json")).read_text(encoding="utf-8"))

    @staticmethod
    def payload(event: str, worker_type: str = "claude") -> dict[str, str]:
        return {
            "workerTypeId": worker_type,
            "eventId": event,
            "project": "test",
            "title": event,
            "instruction": "开始检查 " + event,
        }

    def create(self, server: Workbench, event: str, worker_type: str = "claude") -> str:
        status, data = request(server, "/api/tasks", self.payload(event, worker_type))
        self.assertEqual(status, 200, data)
        return data["taskId"]

    def wait(self, server: Workbench, task_id: str, status: str, *, timeout: int = 15) -> Task:
        """等待调度线程处理来自两个子进程的消息，失败时给出任务的实际状态。"""
        deadline = time.monotonic() + timeout
        while True:
            code, state = request(server, "/api/state")
            self.assertEqual(code, 200)
            task = next(row for row in state["tasks"] if row["id"] == task_id)
            if task["status"] == status:
                return task
            if task["status"] in ("failed", "uncertain", "paused") or time.monotonic() > deadline:
                self.fail(f"{task_id} 预期 {status}，实际 {task['status']}，{task['error']}")
            time.sleep(0.03)

    def test_multiple_types_and_separate_verification_session_survive_restart(self) -> None:
        self.configure(claude="claude", other="opencode", incompatible="broken")
        with local_workbench(self.root) as (server, codex, *_):
            _, state = request(server, "/api/state")
            available = {entry["id"]: entry["available"] for entry in state["workerTypes"]}
            self.assertEqual(available, {"codex": True, "claude": True, "other": True, "incompatible": False})
            self.assertEqual(request(server, "/api/tasks", self.payload("blocked", "incompatible"))[0], 400)
            self.assertEqual(list(self.sessions.iterdir()), [])
            types = ["claude", "claude", "other", "codex"]
            with ThreadPoolExecutor(max_workers=4) as pool:
                futures = [pool.submit(self.create, server, str(i), type_id) for i, type_id in enumerate(types)]
                tasks = [self.wait(server, future.result(), "waiting") for future in futures]
            for field in ("workerId", "assignmentId", "threadId"):
                self.assertEqual(len({task[field] for task in tasks}), 4)
            self.assertEqual([task["workerTypeId"] for task in tasks], types)
            self.assertEqual(len(codex.calls), 1)
            self.assertEqual(codex.calls[0]["task"]["id"], tasks[-1]["id"])
            sessions = [self.session(task["threadId"]) for task in tasks[:-1]]
            self.assertEqual([s["peer"] for s in sessions], ["claude", "claude", "opencode"])
            self.assertEqual(len({s["cwd"] for s in sessions}), 3)
            original = tasks[0]
            self.assertEqual(self.create(server, "0"), original["id"])
            self.assertEqual(request(server, "/api/tasks", self.payload("0", "other"))[0], 400)

        with local_workbench(self.root) as (server, codex, *_):
            path = f"/api/tasks/{original['id']}/reply"
            reply = {"text": "按原计划继续", "questionId": original["questionId"]}
            self.assertEqual(request(server, path, reply)[0], 200)
            done = self.wait(server, original["id"], "completed")
            for field in ("workerTypeId", "workerId", "assignmentId", "threadId"):
                self.assertEqual(done[field], original[field])
            session = self.session(done["threadId"])
            self.assertEqual((session["loads"], session["turns"]), (1, 2))
            self.assertEqual(
                [m["text"] for m in done["messages"] if m["role"] == "assistant"], ["claude-question", "claude-result"]
            )
            recorded = []
            with server.app.service.verification.worker(done["id"], "attempt", "verify-step") as (worker, task):
                output = worker.execute(task, "verify-step", lambda sid, *_: recorded.append(sid))
            self.assertEqual(output.text, "claude-verification")
            self.assertNotEqual(recorded[0], original["threadId"])
            self.assertEqual(self.session(recorded[0])["tools"], ["sa_submit"])
            self.assertEqual(codex.calls, [])

    def test_session_new_rejects_reused_work_permission_and_verification_ids_after_restart(self) -> None:
        """新工作、权限及验证会话都不能接收发给其他会话的材料。"""
        with local_workbench(self.root) as (server, *_):
            first = self.create(server, "original")
            original = self.wait(server, first, "waiting")
            work_id = original["threadId"]
            assert work_id is not None
            (permission_id,) = [p.stem for p in self.sessions.glob("*.json") if p.stem != work_id]
            recorded = []
            with server.app.service.verification.worker(first, "original-check", "verify-step") as (worker, task):
                worker.execute(task, "verify-step", lambda sid, *_: recorded.append(sid))
            verification_id = recorded[0]
            before = {p: p.read_bytes() for p in self.sessions.glob("*.json")}
            self.assertEqual(len(before), 3)

        with local_workbench(self.root) as (server, codex, *_):
            collision = "ACP 新会话标识已被使用"
            execution = self.sessions / "new-execution-id"
            for event, occupied in (("duplicate-work", work_id), ("duplicate-verification", verification_id)):
                execution.write_text(occupied, encoding="ascii")
                failed = self.wait(server, self.create(server, event), "failed")
                self.assertIn(collision, failed["error"] or "")
                self.assertIsNone(failed["threadId"])

            execution.write_text(permission_id, encoding="ascii")
            with (
                server.app.service.verification.worker(first, "another-check", "verify-step") as (worker, task),
                self.assertRaisesRegex(BackendError, collision),
            ):
                worker.execute(task, "verify-step", lambda *_: self.fail("不应绑定已有权限会话"))

            (self.sessions / "new-permission-id").write_text(work_id, encoding="ascii")
            denied = self.wait(server, self.create(server, "duplicate-permission"), "failed")
            self.assertIn(collision, denied["error"] or "")
            self.assertIsNone(denied["threadId"])
            self.assertEqual({p: p.read_bytes() for p in before}, before)
            self.assertEqual(self.wait(server, first, "waiting")["threadId"], work_id)
            self.assertEqual(codex.calls, [])

    def _approve_read(self, *, real_docker: bool) -> Task:
        """仅替换远端 Git 准备。默认使用模拟执行器，显式启用后用本机 Docker 验证挂载。"""
        workspace = self.root / "state" / "workspaces" / "web"
        workspace.mkdir(parents=True)
        (workspace / "README.md").write_text("fixture-text", encoding="utf-8")
        clone = Worktree(workspace, "sa/fixture", "a" * 40)
        with (
            patch("sa.repositories.clones.prepare_clone", return_value=clone) as prepare,
            local_workbench(self.root) as (server, *_, docker),
        ):
            if real_docker:
                catalog = EnvironmentCatalog({"default": Environment("default", "python:3.13-slim")})
                executor = DockerExecutor(self.root / "containers", catalog)
                self.addCleanup(executor.close)
                server.app.workspace_tools.executor = executor
            else:
                docker.return_value.read_file.return_value = {"text": "fixture-text"}
            task_id = self.create(server, "read-only-docker" if real_docker else "read-only")
            before = self.wait(server, task_id, "waiting")
            self.assertEqual(before["questionKind"], "repository")
            docker.return_value.read_file.assert_not_called()
            prepare.assert_not_called()
            path = f"/api/tasks/{task_id}/repository-decision"
            answer = {"questionId": before["questionId"], "decision": "approve"}
            self.assertEqual(request(server, path, answer)[0], 200)
            self.assertEqual(request(server, path, answer)[0], 200)
            done = self.wait(server, task_id, "completed", timeout=90 if real_docker else 15)
            self.assertEqual(done["threadId"], before["threadId"])
            self.assertEqual(done["messages"][-1]["text"], "claude-result")
            prepare.assert_called_once()
            self.assertEqual((workspace / "README.md").read_text(encoding="utf-8"), "fixture-text")
            self.assertEqual([op["tool"] for op in done["workspaceOperations"]].count("workspace_read"), 1)
            if not real_docker:
                docker.return_value.read_file.assert_called_once()
                self.assertEqual(docker.return_value.read_file.call_args.args[2][0].access, "read")
                docker.return_value.apply_patch.assert_not_called()
            return done

    def test_workspace_approval_and_read_only_tool_deduplication(self) -> None:
        self._approve_read(real_docker=False)

    @unittest.skipUnless(os.environ.get("SA_DOCKER_TESTS") == "1", "需显式启用本机 Docker 验收")
    def test_read_only_workspace_blocks_native_container_write(self) -> None:
        done = self._approve_read(real_docker=True)
        (operation,) = [op for op in done["workspaceOperations"] if op["tool"] == "workspace_exec"]
        result = operation["result"]
        assert isinstance(result, dict)
        self.assertEqual(result["status"], "failed")
        self.assertNotEqual(result["exitCode"], 0)
        self.assertRegex(result["stderr"], "Read-only file system|Permission denied")

    def test_changed_executable_arguments_cannot_take_over_an_existing_session(self) -> None:
        with local_workbench(self.root) as (server, codex, *_):
            task_id = self.create(server, "first")
            before = self.wait(server, task_id, "waiting")
            self.configure(claude="changed")
            self.assertEqual(request(server, "/api/worker-types/reload", {})[0], 200)
            reply = {"text": "继续", "questionId": before["questionId"]}
            self.assertEqual(request(server, f"/api/tasks/{task_id}/reply", reply)[0], 200)
            blocked = self.wait(server, task_id, "failed")
            self.assertEqual(blocked["threadId"], before["threadId"])
            self.assertEqual(self.session(before["threadId"])["turns"], 1)
            fresh = self.wait(server, self.create(server, "second"), "waiting")
            self.assertEqual(self.session(fresh["threadId"])["peer"], "changed")
            self.configure(claude="claude")
            self.assertEqual(request(server, "/api/worker-types/reload", {})[0], 200)
            self.assertEqual(request(server, f"/api/tasks/{task_id}/retry", {})[0], 200)
            done = self.wait(server, task_id, "completed")
            self.assertEqual(done["threadId"], before["threadId"])
            self.assertEqual(codex.calls, [])

    def test_reconcile_publishes_confirmed_permission_and_work_once_after_restart(self) -> None:
        """分别在权限和工作回合收到终态后、发布结果前中断，重启后只核对已保存的结果。"""
        complete = Delivery.complete

        def interrupt(delivery: Delivery) -> None:
            complete(delivery)
            raise DeliveryUncertain("模拟终态已落库，尚未发布业务结果")

        with patch.object(Delivery, "complete", interrupt):
            with local_workbench(self.root) as (server, *_):
                task_id = self.create(server, "confirmed")
                path = f"/api/tasks/{task_id}/reconcile"
                permission = self.wait(server, task_id, "uncertain")
                self.assertIsNone(permission["threadId"])
            with local_workbench(self.root) as (server, *_):
                self.assertTrue(request(server, path, {})[1]["confirmed"])
                work = self.wait(server, task_id, "uncertain")
                self.assertIsNotNone(work["threadId"])
                self.assertFalse(any(m["role"] == "assistant" for m in work["messages"]))

        with local_workbench(self.root) as (server, codex, *_):
            self.assertTrue(request(server, path, {})[1]["confirmed"])
            self.assertFalse(request(server, path, {})[1]["confirmed"])
            waiting = self.wait(server, task_id, "waiting")
            self.assertEqual(waiting["threadId"], work["threadId"])
            self.assertEqual([m["text"] for m in waiting["messages"] if m["role"] == "assistant"], ["claude-question"])
            self.assertEqual([self.session(p.stem)["turns"] for p in self.sessions.glob("*.json")], [1, 1])
            self.assertEqual(codex.calls, [])

    def test_permission_transaction_rollback_recovers_receipt_without_sending_again(self) -> None:
        """权限解析已返回，回滚业务写入后只能重新核对旧结果。"""
        with local_workbench(self.root) as (server, *_):
            permissions = server.app.service.workspaces.permissions
            apply = permissions.apply

            def rollback(
                db: sqlite3.Connection, task: sqlite3.Row, batch: sqlite3.Row, value: dict[str, object]
            ) -> None:
                apply(db, task, batch, value)
                raise sqlite3.OperationalError("模拟权限处理事务提交前中断")

            with patch.object(permissions, "apply", side_effect=rollback) as attempt:
                task_id = self.create(server, "rollback")
                pending = self.wait(server, task_id, "uncertain")
                attempt.assert_called_once()
            self.assertIsNone(pending["threadId"])
            with server.app.store.transaction() as db:
                self.assertEqual(PermissionDAO.get_progress(db, task_id), 0)
            (permission,) = self.sessions.glob("*.json")
            before = permission.read_bytes()

        with local_workbench(self.root) as (server, codex, *_):
            path = f"/api/tasks/{task_id}"
            self.assertEqual(request(server, path + "/retry", {})[0], 400)
            self.assertTrue(request(server, path + "/reconcile", {})[1]["confirmed"])
            self.wait(server, task_id, "waiting")
            with server.app.store.transaction() as db:
                self.assertGreater(PermissionDAO.get_progress(db, task_id), 0)
            self.assertEqual(permission.read_bytes(), before)
            self.assertEqual(len(list(self.sessions.glob("*.json"))), 2)
            self.assertEqual(codex.calls, [])

    def test_disconnected_work_and_permission_prompts_are_not_resent_after_restart(self) -> None:
        with local_workbench(self.root) as (server, *_):
            ids = [self.create(server, event) for event in ("drop-permission", "drop-work")]
            permission, work = [self.wait(server, task_id, "uncertain") for task_id in ids]
            self.assertIsNone(permission["threadId"])
            self.assertIsNotNone(work["threadId"])
            self.assertFalse(any(m["role"] == "assistant" for m in work["messages"]))
            records = {path.name: path.read_bytes() for path in self.sessions.glob("*.json")}
            self.assertEqual(len(records), 3)

        with local_workbench(self.root) as (server, codex, *_):
            for task_id in ids:
                self.assertEqual(request(server, f"/api/tasks/{task_id}/retry", {})[0], 400)
                status, data = request(server, f"/api/tasks/{task_id}/reconcile", {})
                self.assertEqual((status, data.get("confirmed")), (200, False))
                self.wait(server, task_id, "uncertain")
            self.assertEqual({path.name: path.read_bytes() for path in self.sessions.glob("*.json")}, records)
            self.assertEqual(codex.calls, [])
