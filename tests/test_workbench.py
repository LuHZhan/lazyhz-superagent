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
    arguments = {"Authorization": f"Bearer {server.access_token}", "Content-Type": "application/json"}
    arguments.update(headers or {})
    try:
        client.request("GET" if data is None else "POST", path,
                       None if data is None else json.dumps(data).encode(), arguments)
        response = client.getresponse()
        raw = response.read()
        if response.getheader("Content-Type", "").startswith("application/json"):
            return response.status, json.loads(raw)
        return response.status, raw.decode()
    finally:
        client.close()


def await_task(server, status, task_id=None):
    until = time.monotonic() + 5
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
            status, draft = request(server, "/api/demo", dict(data, eventId="second", instruction="补充说明"))
            self.assertEqual(status, 200)
            task = await_task(server, "waiting", draft["taskId"])
            answer = {"text": "是", "questionId": task["questionId"]}
            status, result = request(server, f"/api/tasks/{task['id']}/reply",
                                     answer)
            self.assertEqual((status, result["taskId"]), (200, draft["taskId"]))
            existing = await_task(server, "waiting")
            self.assertEqual(existing["id"], original["id"])
            self.assertIn(result["taskId"], existing["mergedTaskIds"])
            status, duplicate = request(server, f"/api/tasks/{task['id']}/reply", answer)
            self.assertEqual((status, duplicate["taskId"]), (200, original["id"]))

    def test_access_and_restart_with_pending_question(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            with workbench(directory) as server:
                self.assertEqual(request(server, "/api/state", headers={"Origin": "https://example.org"})[0], 403)
                self.assertEqual(request(server, "/api/state", headers={"Authorization": ""})[0], 403)
                self.assertEqual(request(server, "/api/state", headers={"Host": "other.local"})[0], 403)
                self.assertIn('id="module-flow"', request(server, "/architecture")[1])
                payload = {"issue": "123", "title": "读档后角色位置错误", "instruction": "排查复现条件", "eventId": "c1"}
                self.assertEqual(request(server, "/api/demo", payload)[0], 200)
                self.assertEqual(request(server, "/api/demo", payload)[0], 200)
                before = await_task(server, "waiting")
                first_token = server.access_token
            with workbench(directory) as server:
                self.assertEqual(request(server, "/api/state", headers={"Authorization": "Bearer " + first_token})[0], 403)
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
            code, result = request(server, "/api/demo", {
                "issue": "17", "title": "读档", "instruction": instruction, "eventId": event_id,
            })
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
            code, _ = request(server, f"/api/tasks/{draft}/reply",
                              {"text": second, "questionId": tasks[draft]["questionId"]})
            self.assertEqual(code, 200)
            tasks = wait_for(server, lambda ts: draft in ts[second]["mergedTaskIds"])
            self.assertEqual(set(tasks), {first, second})
            self.assertFalse(tasks[first]["mergedTaskIds"])

    def test_reconcile_returns_backend_reason_and_logs_unexpected_failure(self):
        with tempfile.TemporaryDirectory() as temp, workbench(Path(temp)) as server:
            path = "/api/tasks/test/reconcile"
            with patch.object(server.app.service, "reconcile", side_effect=BackendError("请先登录专用 CLI")):
                self.assertEqual(request(server, path, {}), (502, {"error": "请先登录专用 CLI"}))
            with self.assertLogs("sa.web", level="ERROR") as logs, patch.object(
                    server.app.service, "reconcile", side_effect=RuntimeError("internal detail")):
                status, response = request(server, path, {})
            self.assertEqual(status, 500)
            self.assertNotIn("internal detail", response["error"])
            self.assertIn("RuntimeError: internal detail", logs.output[0])


if __name__ == "__main__":
    unittest.main()
