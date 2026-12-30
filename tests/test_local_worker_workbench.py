"""Local Worker HTTP flows with a fake model, real scheduler and durable store."""

import json
import tempfile
import threading
import tomllib
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import Mock, patch
from uuid import uuid4

from sa.__main__ import main
from sa.app import Application
from sa.verification.engine import Verification
from sa.web import Workbench
from sa.workers.runtime import WorkerOutput
from tests.test_repository_workflow import git
from tests.test_workbench import await_task, request


class RecordingWorker:
    """Replace only the model boundary; preserve task, permission and HTTP code."""

    def __init__(self, *, request_repository=False):
        self.request_repository = request_repository
        self.calls = []
        self.tools = None
        self.closed = False

    def set_tools(self, tools):
        self.tools = tools

    def interpret_permissions(self, task, context, save_session):
        session = "permission-" + uuid4().hex
        save_session(session)
        save_session(session, "turn-" + uuid4().hex)
        return {
            "decisions": [
                {"message_id": message["id"], "changes": [], "question": ""} for message in context["messages"]
            ]
        }

    def run_turn(self, task, text, session_id, save_session):
        session = session_id or "worker-" + uuid4().hex
        save_session(session)
        save_session(session, "turn-" + uuid4().hex)
        self.calls.append({"task": task, "text": text, "session": session})
        if self.request_repository and not session_id:
            return WorkerOutput("repository_request", "需要查看并修改本地测试仓库", "web")
        if not session_id:
            return WorkerOutput("question", "请提供复现步骤。")
        return WorkerOutput("result", "已在原任务处理：" + text)

    def close(self):
        self.closed = True


def configure_worker(worker, tools):
    worker.set_tools(tools)
    return worker


@contextmanager
def local_workbench(root, worker=None, *, mode="worker", execution="docker"):
    worker = worker or RecordingWorker()
    binary = root / "codex.exe"
    binary.touch()
    env = {
        "SA_CODEX_BIN": str(binary),
        "SA_CODEX_HOME": str(root / "codex-home"),
        "SA_CODEX_AUTH_MODE": "siwc",
        "SA_WORKSPACE_EXECUTION": execution,
    }
    auth = Mock()
    auth.status.return_value = {"authenticated": True, "planAuthorized": True, "suspended": False}
    with (
        patch(
            "sa.app.CodexWorkerRuntime", side_effect=lambda *args, **kwargs: configure_worker(worker, args[3])
        ) as constructor,
        patch("sa.app.siwc_auth", return_value=auth) as authentication,
        patch("sa.app.DeepSeekRouter") as deepseek,
        patch("sa.app.CodingSource.from_env") as coding,
        # Verification 已在模块顶部导入，避免引擎将这里的替身当作 isinstance 的类型。
        patch("sa.execution.docker.DockerExecutor") as docker,
    ):
        app = Application(mode, root / "state", env, project_root=root)
        try:
            with Workbench(app, 0) as server:
                app.start()
                thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.03})
                thread.start()
                try:
                    yield server, worker, constructor, authentication, deepseek, coding, docker
                finally:
                    server.shutdown()
                    thread.join()
        finally:
            app.close()


class LocalWorkerWorkbenchTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.clone = self.root / "web-seed"
        self.remote = self.root / "web.git"
        (self.root / ".sa").mkdir()
        (self.root / ".sa" / "environments.toml").write_text(
            '[environments.default]\nimage = "python:3.13-slim"\nnetwork = "none"\n', encoding="utf-8"
        )
        self.configure()

    def configure(self):
        lines = [
            "[projects.acceptance]",
            "auto_repair = []",
            "auto_read = []",
            "[projects.acceptance.repositories.web]",
            'description = "本地测试前端"',
            'role = "frontend"',
            f"clone_path = {json.dumps(str(self.clone))}",
            f"remote_url = {json.dumps(str(self.remote))}",
            'base_branch = "dev"',
        ]
        (self.root / ".sa" / "repositories.toml").write_text("\n".join(lines), encoding="utf-8")

    @staticmethod
    def payload(**changes):
        return {
            "eventId": "local-first",
            "project": "acceptance",
            "title": "本地排查",
            "instruction": "先确认复现步骤",
            **changes,
        }

    def test_reload_replaces_only_valid_catalog_and_never_starts_an_acp_agent(self) -> None:
        config = self.root / ".sa" / "workers.toml"
        reload_path = "/api/worker-types/reload"
        with local_workbench(self.root) as (server, _, constructor, *_):
            state = request(server, "/api/state")[1]
            self.assertEqual(state["defaultWorkerTypeId"], "codex")
            self.assertEqual(state["workerTypes"], [{"id": "codex", "name": "Codex", "available": True}])
            config.write_text(
                f'[types.claude]\nname="Claude Code"\nruntime="acp"\ncommand={json.dumps(str(self.root / "agent.exe"))}'
                '\nargs=["private-argument"]\n',
                encoding="utf-8",
            )
            self.assertEqual(request(server, reload_path, {"path": "other.toml"})[0], 400)
            self.assertEqual(request(server, reload_path, {}, {"Origin": "https://example.org"})[0], 403)
            status, catalog = request(server, reload_path, {})
            self.assertEqual(status, 200)
            self.assertEqual(catalog["defaultWorkerTypeId"], "codex")
            self.assertEqual(
                catalog["workerTypes"][1],
                {
                    "id": "claude",
                    "name": "Claude Code",
                    "available": False,
                    "reason": "尚未确认 ACP Agent 的原生工具隔离",
                },
            )
            config.write_text('[types.claude]\nname="broken"\nruntime="shell"', encoding="utf-8")
            status, error = request(server, reload_path, {})
            self.assertEqual(status, 400)
            self.assertIn("types.claude.runtime", error["error"])
            self.assertEqual(request(server, "/api/state")[1]["workerTypes"], catalog["workerTypes"])
            status, error = request(server, "/api/tasks", self.payload(workerTypeId="claude"))
            self.assertEqual(status, 400)
            self.assertIn("ACP", error["error"])
            config.unlink()
            self.assertEqual(request(server, reload_path, {})[1]["workerTypes"], state["workerTypes"])
            for choice in (None, False, 0, [], {}, "", " ", " codex", "claude", "demo", "CODEX"):
                with self.subTest(choice=choice):
                    self.assertEqual(request(server, "/api/tasks", self.payload(workerTypeId=choice))[0], 400)
            for field in ("command", "args", "runtime", "credentials", "workerType"):
                self.assertEqual(request(server, "/api/tasks", self.payload(**{field: "invalid"}))[0], 400)
            self.assertEqual(server.app.store.tasks(), [])
            constructor.assert_not_called()

    def test_worker_type_retries_precede_auth_and_legacy_event_checks(self) -> None:
        with local_workbench(self.root) as (server, worker, _, authentication, *_):
            explicit = self.payload(workerTypeId="codex")
            status, created = request(server, "/api/tasks", explicit)
            self.assertEqual(status, 200)
            task = await_task(server, "waiting", created["taskId"])
            self.assertEqual((task["workerTypeId"], task["workerTypeName"]), ("codex", "Codex"))
            self.assertEqual(request(server, "/api/tasks", self.payload()), (200, created))
            with server.app.store.transaction() as db:
                event = db.execute("SELECT data FROM events WHERE event_id='local-first'").fetchone()
                self.assertEqual(json.loads(event["data"])["worker_type_id"], "codex")
                db.execute("UPDATE events SET data=json_remove(data,'$.worker_type_id') WHERE event_id='local-first'")
            authentication.return_value.status.return_value = {"authenticated": False}
            state = request(server, "/api/state")[1]
            self.assertFalse(state["workerTypes"][0]["available"])
            authentication.return_value.status.reset_mock()
            self.assertEqual(request(server, "/api/tasks", explicit), (200, created))
            code, error = request(server, "/api/tasks", self.payload(workerTypeId="claude"))
            self.assertEqual(code, 400)
            self.assertIn("已提交其他任务内容", error["error"])
            authentication.return_value.status.assert_not_called()
            code, error = request(server, "/api/tasks", self.payload(eventId="second"))
            self.assertEqual(code, 400)
            self.assertEqual(error["error"], state["workerTypes"][0]["reason"])
            reply = {"questionId": task["questionId"], "text": "继续", "workerTypeId": "codex"}
            self.assertEqual(request(server, f"/api/tasks/{task['id']}/reply", reply)[0], 400)
            self.assertEqual(len(worker.calls), 1)
            self.assertEqual(len(server.app.store.tasks()), 1)

    def test_worker_mode_uses_isolated_codex_without_external_router_or_coding(self):
        with local_workbench(self.root) as (server, worker, constructor, authentication, deepseek, coding, docker):
            status, state = request(server, "/api/state")
            self.assertEqual(status, 200)
            self.assertEqual(state["mode"], "worker")
            self.assertEqual(state["inboxSources"], ["local"])
            self.assertIsInstance(server.app.service.verification, Verification)
            self.assertTrue(state["canCreateLocalTask"])
            self.assertEqual([item["id"] for item in state["localProjects"]], ["acceptance"])
            self.assertEqual(
                state["localProjects"][0]["repositories"],
                [
                    {"id": "web", "role": "frontend", "description": "本地测试前端"},
                ],
            )
            self.assertEqual(state["workspaceExecution"], "docker")
            constructor.assert_not_called()
            self.assertIsNone(worker.tools)
            _, result = request(server, "/api/tasks", self.payload())
            await_task(server, "waiting", result["taskId"])
            self.assertIsNotNone(worker.tools)
            self.assertIsNone(server.app.source)
            self.assertIsNone(server.app._poller)
            constructor.assert_called_once()
            self.assertEqual(constructor.call_args.args[1], self.root / "codex-home" / "siwc")
            authentication.assert_called_once()
            self.assertIs(constructor.call_args.kwargs["auth"], authentication.return_value)
            deepseek.assert_not_called()
            coding.assert_not_called()
            docker.assert_called_once()
        self.assertTrue(worker.closed)

    def test_local_task_question_reply_and_restart_keep_task_and_worker_session(self):
        with local_workbench(self.root) as (server, worker, *_):
            status, result = request(server, "/api/tasks", self.payload())
            self.assertEqual(status, 200, result)
            task = await_task(server, "waiting", result["taskId"])
            self.assertEqual([repo["id"] for repo in worker.calls[0]["task"]["repositoryCatalog"]], ["web"])
            self.assertEqual(task["messages"][-1]["text"], "请提供复现步骤。")
            self.assertEqual(task["source"], "local")
            duplicate = request(server, "/api/tasks", self.payload())
            self.assertEqual(duplicate, (200, result))
            self.assertEqual(len(worker.calls), 1)
        with local_workbench(self.root) as (server, worker, *_):
            self.assertEqual(request(server, "/api/state")[0], 200)
            reopened = await_task(server, "waiting", task["id"])
            self.assertEqual(reopened["questionId"], task["questionId"])
            answer = {"text": "输入带空格的标题后保存", "questionId": reopened["questionId"]}
            code, result = request(server, f"/api/tasks/{task['id']}/reply", answer)
            self.assertEqual((code, result["taskId"]), (200, task["id"]))
            done = await_task(server, "completed", task["id"])
            self.assertEqual(done["threadId"], task["threadId"])
            self.assertEqual(done["workerId"], task["workerId"])
            self.assertEqual(done["assignmentId"], task["assignmentId"])
            self.assertEqual(worker.calls[0]["session"], task["threadId"])
            self.assertIn(answer["text"], done["messages"][-1]["text"])
            self.assertEqual(request(server, f"/api/tasks/{task['id']}/reply", answer)[0], 200)
            self.assertEqual(len(worker.calls), 1)

    def test_unknown_project_and_changed_event_payload_are_rejected(self):
        with local_workbench(self.root) as (server, worker, *_):
            for project in ("missing", "../acceptance", "", None):
                with self.subTest(project=project):
                    self.assertEqual(request(server, "/api/tasks", self.payload(project=project))[0], 400)
            self.assertEqual(server.app.store.tasks(), [])
            code, result = request(server, "/api/tasks", self.payload())
            self.assertEqual(code, 200)
            await_task(server, "waiting", result["taskId"])
            for changes in ({"instruction": "改为修改代码"}, {"title": "另一个目标"}):
                with self.subTest(changes=changes):
                    self.assertEqual(request(server, "/api/tasks", self.payload(**changes))[0], 400)
            self.assertEqual(len(server.app.store.tasks()), 1)
            self.assertEqual(len(worker.calls), 1)

    def test_creation_requires_local_host_and_same_origin(self):
        with local_workbench(self.root) as (server, worker, *_):
            for headers in ({"Origin": "https://example.org"}, {"Origin": "null"}, {"Host": "other.local"}):
                with self.subTest(headers=headers):
                    self.assertEqual(request(server, "/api/tasks", self.payload(), headers)[0], 403)
            self.assertEqual(server.app.store.tasks(), [])
            self.assertEqual(worker.calls, [])
            self.assertEqual(request(server, "/api/tasks", self.payload(), {"Origin": server.origin})[0], 200)

    def test_no_configured_project_disables_local_creation(self):
        (self.root / ".sa" / "repositories.toml").unlink()
        with local_workbench(self.root) as (server, *_):
            code, state = request(server, "/api/state")
            self.assertEqual(code, 200)
            self.assertFalse(state["canCreateLocalTask"])
            self.assertEqual(state["localProjects"], [])
            self.assertEqual(request(server, "/api/tasks", self.payload())[0], 400)

    def test_worker_mode_rejects_disabled_workspace_isolation(self):
        with self.assertRaises(ValueError), local_workbench(self.root, execution="disabled"):
            self.fail("真实 Worker 不能在禁用工作区隔离的模式下启动")

    def test_save_coding_token_uses_selected_project_directory(self):
        selected = self.root / "selected-project"
        selected.mkdir()
        self.assertNotEqual(selected.resolve(), Path.cwd().resolve())
        with (
            patch("sys.argv", ["sa", "--project-dir", str(selected), "--save-coding-token"]),
            patch("sa.__main__.prompt_project_token") as prompt,
            patch("sa.__main__.Application") as application,
        ):
            self.assertEqual(main(), 0)
            prompt.assert_called_once_with(selected.resolve())
            application.assert_not_called()

    def test_plan_form_only(self):
        """预览文本不能回写，表单修改共用节点必须指定同步目标。"""
        path = "/api/verification/plans"
        file = self.root / ".sa" / "verification-plans" / "web.toml"
        with local_workbench(self.root) as (server, worker, *_):
            (repo,) = request(server, path)[1]["repositories"]
            body = {"project": "acceptance", "repository": "web", "revision": repo["revision"]}
            config = repo["config"]
            config["plans"] = {key: {"name": key, "steps": ["code"]} for key in ("quick", "full")}
            config["steps"] = {"code": {"role": "coding_test", "name": "回归", "prompt": "检查\n页面"}}
            code, saved = request(server, path, body | {"config": config})
            self.assertEqual(code, 200, saved)
            self.assertEqual(tomllib.loads(saved["toml"]), config)
            self.assertEqual(file.read_text(encoding="utf8"), saved["toml"])
            body["revision"] = saved["revision"]
            config["steps"]["code"]["prompt"] = "检查列表"
            for change in (
                {"toml": saved["toml"]},
                {"config": config, "toml": saved["toml"]},
                {"config": config},
                {"config": config, "syncStep": "other"},
            ):
                self.assertEqual(request(server, path, body | change)[0], 400)
                self.assertEqual(file.read_text(encoding="utf8"), saved["toml"])
            code, updated = request(server, path, body | {"config": config, "syncStep": "code"})
            self.assertEqual(code, 200, updated)
            self.assertEqual(tomllib.loads(updated["toml"]), config)
            self.assertEqual(request(server, path, body | {"config": config})[0], 400)
            self.assertFalse(worker.calls)

    def test_repository_approval_resumes_same_task_through_http(self):
        git(self.root, "init", "--bare", "--initial-branch", "dev", str(self.remote))
        git(self.root, "clone", str(self.remote), str(self.clone))
        (self.clone / "README.md").write_text("local test repository\n", encoding="utf-8")
        git(self.clone, "add", "README.md")
        git(self.clone, "commit", "-m", "test: initialize local fixture")
        git(self.clone, "push", "origin", "dev")
        worker = RecordingWorker(request_repository=True)
        with local_workbench(self.root, worker) as (server, _, _, _, _, _, docker):
            code, result = request(server, "/api/tasks", self.payload(instruction="检查 web 仓库"))
            self.assertEqual(code, 200, result)
            before = await_task(server, "waiting", result["taskId"])
            self.assertEqual(before["questionKind"], "repository")
            self.assertEqual(before["repositories"][0]["status"], "pending")
            path = f"/api/tasks/{before['id']}/repository-decision"
            answer = {"questionId": before["questionId"], "decision": "approve"}
            self.assertEqual(request(server, path, answer)[0], 200)
            # 这里通过真实 Git 准备临时仓库，Windows 并发运行时可能超过普通工作台的等待时间。
            done = await_task(server, "completed", before["id"], timeout=30)
            self.assertEqual(done["threadId"], before["threadId"])
            self.assertEqual(done["repositories"][0]["status"], "ready")
            self.assertEqual(done["repositories"][0]["grantedAccess"], "write")
            self.assertEqual(len(worker.calls), 2)
            docker.return_value.ready.assert_called_once()
            self.assertEqual(request(server, path, answer)[0], 200)
            self.assertEqual(len(worker.calls), 2)
            self.assertTrue(Path(done["repositories"][0]["worktreePath"]).is_dir())


if __name__ == "__main__":
    unittest.main()
