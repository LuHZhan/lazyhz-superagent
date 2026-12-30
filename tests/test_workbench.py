import http.client
import json
import tempfile
import threading
import time
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import Mock, patch

from sa.app import Application
from sa.errors import BackendError
from sa.routing.router import RoutingDecision
from sa.web import Workbench


@contextmanager
def workbench(directory):
    app = Application("demo", directory, {})
    with Workbench(app, 0) as server:
        app.start()
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join()
            server.server_close()
            app.close()


def request(server, path, data=None, headers=None):
    client = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=3)
    arguments = {"Content-Type": "application/json"}
    arguments.update(headers or {})
    try:
        client.request(
            "GET" if data is None else "POST", path, None if data is None else json.dumps(data).encode(), arguments
        )
        response = client.getresponse()
        raw = response.read()
        if response.getheader("Content-Type", "").startswith("application/json"):
            return response.status, json.loads(raw)
        return response.status, raw.decode()
    finally:
        client.close()


def await_task(server, status, task_id=None, *, timeout=5):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        code, data = request(server, "/api/state")
        if code != 200:
            raise AssertionError(data)
        matches = [task for task in data["tasks"] if task_id is None or task["id"] == task_id]
        if len(matches) == 1 and matches[0]["status"] == status:
            return matches[0]
        time.sleep(0.025)
    raise AssertionError(f"未达到 {status}：{data}")


class WorkbenchTest(unittest.TestCase):
    def test_demo_worker_type_is_fixed(self) -> None:
        with tempfile.TemporaryDirectory() as directory, workbench(Path(directory)) as server:
            state = request(server, "/api/state")[1]
            self.assertEqual(state["defaultWorkerTypeId"], "demo")
            self.assertEqual(state["workerTypes"], [{"id": "demo", "name": "Demo", "available": True}])
            data = {"issue": "10", "title": "演示", "instruction": "排查", "eventId": "demo"}
            self.assertEqual(request(server, "/api/demo", data | {"workerTypeId": "codex"})[0], 400)
            self.assertEqual(request(server, "/api/demo", data)[0], 200)
            task = request(server, "/api/state")[1]["tasks"][0]
            self.assertEqual((task["workerTypeId"], task["workerTypeName"]), ("demo", "Demo"))

    def test_verification_draft(self):
        """验收项和计划按任务隔离，浏览清单不会启动测试或补造验证结论。"""
        with tempfile.TemporaryDirectory() as directory, workbench(Path(directory)) as server:
            status, task = request(
                server,
                "/api/demo",
                {
                    "issue": "10",
                    "title": "界面检查",
                    "instruction": "排查",
                    "eventId": "verify-draft",
                    "criteria": "标题可见\n\n按钮可点击",
                },
            )
            self.assertEqual(status, 200)
            base = "/api/tasks/" + task["taskId"]
            for asset in (
                "/verification",
                "/verification.css",
                "/verification.js",
                "/verification-knowledge.js",
                "/api/verification/skills",
            ):
                self.assertEqual(request(server, asset)[0], 200)
            draft = request(server, base + "/verification")[1]
            self.assertIsNone(draft["run"])
            self.assertFalse(draft["confirmed"])
            self.assertEqual(
                request(
                    server,
                    base + "/verification/ontology",
                    {
                        "repository_id": "app",
                        "domains": ["react"],
                    },
                )[0],
                400,
            )
            self.assertEqual(
                request(
                    server,
                    base + "/verification/ontology/domains",
                    {
                        "domains": ["react"],
                        "previous": {"react": None},
                        "terms": {},
                    },
                )[0],
                400,
            )
            self.assertEqual([c["id"] for c in draft["criteria"]], ["AC-1", "AC-2"])
            self.assertEqual(request(server, base + "/verification/start", {})[0], 400)
            self.assertEqual(request(server, base + "/verification/steps/code/retry", {"attemptId": "old"})[0], 400)
            self.assertEqual(request(server, base + "/verification/plan", {"steps": []})[0], 400)
            self.assertEqual(draft["steps"], [])
            steps = [{"role": "coding_test", "id": "code"}]
            self.assertEqual(request(server, base + "/verification/plan", {"steps": steps, "revision": 0})[0], 400)
            status, data = request(
                server,
                base + "/acceptance-criteria",
                {"criteria": draft["criteria"][1:], "confirm": True, "revision": draft["revision"]},
            )
            self.assertEqual(status, 200)
            self.assertTrue(data["confirmed"])
            self.assertEqual(data["criteria"], [{"id": "AC-2", "description": "按钮可点击"}])
            self.assertIsNone(data["run"])
            self.assertEqual(request(server, base + "/verification/start", {})[0], 400)
            path = base + "/acceptance-criteria"
            body = {"criteria": data["criteria"], "revision": data["revision"]}
            self.assertEqual(request(server, path, {**body, "confirm": "false"})[0], 400)
            status, saved = request(server, path, body)
            self.assertEqual(status, 200)
            self.assertFalse(saved["confirmed"])
            self.assertEqual(saved["revision"], data["revision"] + 1)
            status, cleared = request(server, path, {"criteria": [], "confirm": False, "revision": saved["revision"]})
            self.assertEqual(status, 200)
            self.assertFalse(cleared["confirmed"])
            self.assertEqual(cleared["criteria"], [])
            self.assertEqual(request(server, base + "/verification/artifacts/unknown")[0], 404)

    def test_image_reply_validates_and_stores_material_with_the_original_question(self):
        with tempfile.TemporaryDirectory() as temp, workbench(Path(temp)) as server:
            status, created = request(
                server,
                "/api/demo",
                {
                    "issue": "3",
                    "title": "图片回复",
                    "instruction": "排查",
                    "eventId": "image-test",
                },
            )
            self.assertEqual(status, 200)
            task_id = created["taskId"]
            task = await_task(server, "waiting", task_id)
            path = f"/api/tasks/{task_id}/reply"
            body = {"text": "", "questionId": task["questionId"]}
            status, _ = request(server, path, dict(body, images=[{"name": "invalid.png", "data": "aGVsbG8="}]))
            self.assertEqual(status, 400)
            self.assertEqual(await_task(server, "waiting", task_id)["attachments"], [])

            encoded = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jOGQAAAAASUVORK5CYII="
            body["images"] = [{"name": "expected.png", "data": encoded}]
            for _ in range(2):
                self.assertEqual(request(server, path, body), (200, {"taskId": task_id}))
            finished = await_task(server, "completed", task_id)
            (material,) = finished["attachments"]
            self.assertEqual(
                (material["name"], material["mimeType"], material["status"]), ("expected.png", "image/png", "ready")
            )
            self.assertTrue(material["url"].startswith(f"/api/tasks/{task_id}/attachments/"))
            self.assertNotIn(encoded, json.dumps(finished))

    def test_router_thinking_defaults_to_enabled_and_persists_across_restart(self):
        path = "/api/settings/router"
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            with workbench(directory) as server:
                self.assertEqual(request(server, path, {"thinking": False})[0], 404)
                self.assertEqual(request(server, "/api/state")[1]["inboxSources"], ["demo"])
                server.app.mode = "live"
                state = request(server, "/api/state")[1]
                self.assertEqual(state["inboxSources"], [])
                self.assertIs(state["routerThinking"], True)
                self.assertEqual(request(server, path, {"thinking": "false"})[0], 400)
                self.assertEqual(request(server, path, {"thinking": False}, {"Origin": "https://example.org"})[0], 403)
                self.assertEqual(request(server, path, {"thinking": False}), (200, {"thinking": False}))
            with workbench(directory) as server:
                server.app.mode = "live"
                self.assertIs(request(server, "/api/state")[1]["routerThinking"], False)

    def test_non_object_json_returns_client_error_without_creating_task(self):
        with tempfile.TemporaryDirectory() as temp, workbench(Path(temp)) as server:
            for body in ([], "text", 42, True):
                with self.subTest(body=body):
                    self.assertEqual(request(server, "/api/demo", body), (400, {"error": "请求正文应为 JSON 对象"}))
            self.assertEqual(server.app.store.tasks(), [])

    def test_clarification_response_identifies_the_assigned_task(self):
        with tempfile.TemporaryDirectory() as temp, workbench(Path(temp)) as server:
            data = {"issue": "3", "title": "标题", "instruction": "排查", "eventId": "first"}
            request(server, "/api/demo", data)
            original = await_task(server, "waiting")
            router = Mock()
            router.route.side_effect = [
                RoutingDecision("clarify", None, "这条补充是给原任务的吗？"),
                RoutingDecision("existing", original["id"], "归入原任务"),
            ]
            server.app.service.router = router
            supplement = "复现步骤：从第二章的存档进入后退出"
            status, draft = request(server, "/api/demo", dict(data, eventId="second", instruction=supplement))
            self.assertEqual(status, 200)
            task = await_task(server, "waiting", draft["taskId"])
            answer = {"text": "是", "questionId": task["questionId"]}
            status, result = request(server, f"/api/tasks/{task['id']}/reply", answer)
            self.assertEqual((status, result["taskId"]), (200, draft["taskId"]))
            # The answer identifies the target; the actual reproduction steps
            # must continue the original Worker session, without asking again.
            existing = await_task(server, "completed")
            self.assertEqual(existing["id"], original["id"])
            self.assertEqual(existing["threadId"], original["threadId"])
            self.assertIsNone(existing["questionId"])
            self.assertIn(result["taskId"], existing["mergedTaskIds"])
            self.assertIn(supplement, existing["messages"][-1]["text"])
            self.assertIn("user：是", existing["messages"][-1]["text"])
            texts = [message["text"] for message in existing["messages"]]
            self.assertEqual(texts.count(original["messages"][-1]["text"]), 1)
            self.assertEqual(texts.count("这条补充是给原任务的吗？"), 1)
            self.assertEqual(sum(message["role"] == "assistant" for message in existing["messages"]), 3)
            status, duplicate = request(server, f"/api/tasks/{task['id']}/reply", answer)
            self.assertEqual((status, duplicate["taskId"]), (200, original["id"]))
            after_duplicate = await_task(server, "completed", original["id"])
            self.assertEqual(after_duplicate["messages"], existing["messages"])
            self.assertEqual(router.route.call_count, 2)

    def test_access_and_restart_with_pending_question(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            with workbench(directory) as server:
                self.assertEqual(server.server_address[0], "127.0.0.1")
                self.assertEqual(server.access_url, server.origin + "/")
                self.assertEqual(request(server, "/")[0], 200)
                self.assertEqual(request(server, "/api/state")[0], 200)
                self.assertEqual(request(server, "/api/state", headers={"Origin": server.origin})[0], 200)
                self.assertEqual(request(server, "/api/state", headers={"Origin": "https://example.org"})[0], 403)
                self.assertEqual(request(server, "/api/state", headers={"Origin": "null"})[0], 403)
                self.assertEqual(request(server, "/api/state", headers={"Host": "other.local"})[0], 403)
                self.assertIn('id="module-flow"', request(server, "/architecture")[1])
                payload = {
                    "issue": "123",
                    "title": "读档后角色位置错误",
                    "instruction": "排查复现条件",
                    "eventId": "c1",
                }
                self.assertEqual(request(server, "/api/demo", payload)[0], 200)
                self.assertEqual(request(server, "/api/demo", payload)[0], 200)
                before = await_task(server, "waiting")
            with workbench(directory) as server:
                self.assertEqual(request(server, "/api/state")[0], 200)
                reopened = await_task(server, "waiting")
                self.assertEqual(reopened["questionId"], before["questionId"])
                reply_path = f"/api/tasks/{before['id']}/reply"
                self.assertEqual(request(server, reply_path, {"text": "缺少问题标识"})[0], 400)
                answer = {"text": "从第二章的存档进入", "questionId": reopened["questionId"]}
                self.assertEqual(request(server, reply_path, answer)[0], 200)
                self.assertEqual(request(server, reply_path, answer)[0], 200)
                done = await_task(server, "completed")
                self.assertEqual(done["id"], before["id"])
                self.assertEqual(done["threadId"], before["threadId"])
                self.assertIn(answer["text"], done["messages"][-1]["text"])
                self.assertEqual(sum(m["role"] == "assistant" for m in done["messages"]), 2)

    def test_demo_distinguishes_two_tasks_in_the_same_thread(self):
        def submit(server, event_id, instruction):
            code, result = request(
                server,
                "/api/demo",
                {
                    "issue": "17",
                    "title": "读档",
                    "instruction": instruction,
                    "eventId": event_id,
                },
            )
            self.assertEqual(code, 200)
            return result["taskId"]

        def wait_for(server, predicate):
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                code, data = request(server, "/api/state")
                self.assertEqual(code, 200)
                tasks = {t["id"]: t for t in data["tasks"]}
                if predicate(tasks):
                    return tasks
                time.sleep(0.025)
            self.fail(f"演示任务未达到预期状态：{tasks}")

        with tempfile.TemporaryDirectory() as temp, workbench(Path(temp)) as server:
            first = submit(server, "first", "排查读档闪退")
            await_task(server, "waiting")
            second = submit(server, "second", "另建任务：排查读档丢失音量设置")
            tasks = wait_for(server, lambda ts: second in ts and ts[second]["status"] == "waiting")
            self.assertNotEqual(tasks[first]["threadId"], tasks[second]["threadId"])
            draft = submit(server, "third", "补充操作系统信息")
            tasks = wait_for(server, lambda ts: draft in ts and ts[draft]["status"] == "waiting")
            self.assertIn(second, tasks[draft]["messages"][-1]["text"])
            code, _ = request(
                server, f"/api/tasks/{draft}/reply", {"text": second, "questionId": tasks[draft]["questionId"]}
            )
            self.assertEqual(code, 200)
            tasks = wait_for(server, lambda ts: draft in ts[second]["mergedTaskIds"])
            self.assertEqual(set(tasks), {first, second})
            self.assertFalse(tasks[first]["mergedTaskIds"])

    def test_reconcile_returns_backend_reason_and_logs_unexpected_failure(self):
        with tempfile.TemporaryDirectory() as temp, workbench(Path(temp)) as server:
            path = "/api/tasks/test/reconcile"
            with patch.object(server.app.service, "reconcile", side_effect=BackendError("请先登录专用 CLI")):
                self.assertEqual(request(server, path, {}), (502, {"error": "请先登录专用 CLI"}))
            for error_type in (RuntimeError, TypeError):
                with self.subTest(error_type=error_type):
                    with (
                        self.assertLogs("sa.web", level="ERROR") as logs,
                        patch.object(server.app.service, "reconcile", side_effect=error_type("internal detail")),
                    ):
                        status, response = request(server, path, {})
                    self.assertEqual(status, 500)
                    self.assertNotIn("internal detail", response["error"])
                    self.assertIn(f"{error_type.__name__}: internal detail", logs.output[0])


if __name__ == "__main__":
    unittest.main()
