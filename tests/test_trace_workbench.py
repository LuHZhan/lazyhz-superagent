"""Trace observes durable task flow without controlling execution or authorization."""

import importlib.util
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock

from sa.app import Application
from sa.sources.trigger import Trigger
from sa.web import Workbench
from tests.test_workbench import request

HAS_TRACE = importlib.util.find_spec("sa_trace") is not None


def trigger(event="one", content="排查标题空白"):
    return Trigger(
        source="demo",
        source_instance="demo",
        event_id=event,
        thread_id="bug:123",
        issue="123",
        title="标题处理",
        actor_id="owner",
        content=content,
    )


def advance(app):
    while app.service.route_next():
        pass
    run = app.service.claim(True)
    if run:
        app.service.execute(run)


class TraceWorkbenchTests(unittest.TestCase):
    def test_task_question_reply_and_restart_with_optional_or_broken_observer(self):
        for enabled, broken in ((False, False), (True, False), (True, True)):
            with self.subTest(enabled=enabled, broken=broken), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                env = {"SA_TRACE_ENABLED": "1" if enabled else "0"}
                app = Application("demo", root / "data", env, project_root=root)
                try:
                    if broken:
                        app.service.trace = Mock(emit=Mock(side_effect=RuntimeError("observer failed")))
                    task_id = app.service.accept(trigger())
                    advance(app)
                    task = app.service.list_tasks()[0]
                    self.assertEqual(task["status"], "waiting")
                    question = task["questionId"]
                finally:
                    app.close()
                app = Application("demo", root / "data", env, project_root=root)
                try:
                    if broken:
                        app.service.trace = Mock(emit=Mock(side_effect=RuntimeError("observer failed")))
                    app.service.accept(
                        Trigger(
                            source="localhost",
                            source_instance="localhost",
                            event_id=question,
                            thread_id="localhost:" + task_id,
                            issue="",
                            title="",
                            actor_id="owner",
                            content="从设置页输入空白标题即可复现",
                            task_id=task_id,
                            reply_to=question,
                        )
                    )
                    advance(app)
                    task = app.service.list_tasks()[0]
                    self.assertEqual(task["status"], "completed")
                    self.assertIn("从设置页输入空白标题即可复现", task["messages"][-1]["text"])
                    self.assertEqual(len(task["messages"]), 4)
                    self.assertTrue(app.trace.flush(2))
                    rows = app.trace.query(task_id)["events"]
                    if enabled and HAS_TRACE and not broken:
                        self.assertIn("task.accepted", [row["kind"] for row in rows])
                        self.assertIn("task.reply", [row["kind"] for row in rows])
                        self.assertEqual(sum(row["kind"] == "worker.completed" for row in rows), 2)
                    else:
                        self.assertEqual(rows, [])
                finally:
                    app.close()

    @unittest.skipUnless(HAS_TRACE, "独立 Trace 扩展未安装")
    def test_trace_http_local_access_pagination_alias_and_no_execution(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            app = Application("demo", root / "data", {"SA_TRACE_ENABLED": "1"}, project_root=root)
            try:
                task_id = app.service.accept(trigger())
                advance(app)
                draft_id = app.service.accept(trigger("two", "补充说明"))
                app.service.route_next()
                self.assertTrue(app.trace.flush(2))
                with Workbench(app, 0) as server:
                    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
                    thread.start()
                    try:
                        path = f"/api/tasks/{task_id}/trace"
                        self.assertEqual(request(server, path)[0], 200)
                        self.assertEqual(request(server, path, headers={"Origin": "https://example.com"})[0], 403)
                        self.assertEqual(request(server, path, headers={"Host": "other.local"})[0], 403)
                        self.assertEqual(request(server, path + "?limit=501")[0], 400)
                        self.assertEqual(request(server, path + "?after=bad")[0], 400)
                        self.assertEqual(request(server, "/api/tasks/missing/trace")[0], 404)
                        before = app.store.tasks()
                        code, first = request(server, path + "?limit=2")
                        self.assertEqual(code, 200)
                        self.assertEqual(len(first["events"]), 2)
                        self.assertTrue(first["hasMore"])
                        code, rest = request(server, path + f"?after={first['cursor']}&limit=500")
                        self.assertEqual(code, 200)
                        self.assertTrue(all(row["id"] > first["cursor"] for row in rest["events"]))
                        all_rows = first["events"] + rest["events"]
                        self.assertIn(draft_id, {row["taskId"] for row in all_rows})
                        self.assertEqual(request(server, f"/api/tasks/{draft_id}/trace")[1]["taskId"], task_id)
                        self.assertEqual(app.store.tasks(), before)
                        for asset in ("/trace", "/trace.js", "/trace.css"):
                            self.assertEqual(request(server, asset)[0], 200)
                    finally:
                        server.shutdown()
                        thread.join()
            finally:
                app.close()


if __name__ == "__main__":
    unittest.main()
