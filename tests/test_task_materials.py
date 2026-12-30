"""附件跨受理、持久化、归并、Worker 输入和本地访问的回归。"""

import http.client
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from sa.db.store import Store
from sa.errors import BackendError
from sa.routing.demo import DemoRouter
from sa.routing.router import RoutingDecision
from sa.sources.trigger import Trigger
from sa.tasks.materials import MAX_ATTACHMENT_BYTES, TaskMaterials
from sa.tasks.service import TaskService
from sa.web import Workbench
from sa.workers.runtime import WorkerOutput
from sa.workers.worker import Workers

PNG = b"\x89PNG\r\n\x1a\nimage-fixture"


def reference(index=1):
    return {
        "name": f"image-{index}.png",
        "kind": "image",
        "sourceUrl": f"/private/image/{index}",
        "origin": "description",
        "issueCode": "4617",
        "imageCount": 1,
    }


class CaptureRuntime:
    def __init__(self):
        self.calls = []

    def run_turn(self, task, text, session_id, save_session):
        self.calls.append(task)
        save_session("test-session", "test-turn")
        return WorkerOutput("result", "材料分析完成")

    def close(self):
        pass


class TaskMaterialsTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.store = Store(self.directory)
        self.addCleanup(self.store.close)
        self.runtime = CaptureRuntime()
        self.workers = Workers(lambda identity, tools: self.runtime)
        self.addCleanup(self.workers.close)
        self.service = TaskService(self.store, DemoRouter(), self.workers)
        self.loader = Mock(return_value=("image/png", PNG))
        self.service.materials.loaders["coding:test"] = self.loader

    def accept(self, event_id="1", attachments=None):
        return self.service.accept(
            Trigger(
                source="coding",
                source_instance="coding:test",
                event_id=event_id,
                thread_id="coding:test/bugs/4617",
                issue="4617",
                title="BUG",
                actor_id="owner",
                content="分析图片",
                description="![图片](/private/image/1)",
                attachments=[reference()] if attachments is None else attachments,
            )
        )

    def test_ingress_is_immediate_and_worker_receives_bytes_not_credentials(self) -> None:
        """只有本轮 Worker 输入携带图片字节，已领取的任务仍保留原始附件视图。"""
        task_id = self.accept()
        self.loader.assert_not_called()
        before = self.service.list_tasks()[0]
        self.assertEqual(before["attachments"][0]["status"], "pending")
        self.assertNotIn("sourceUrl", json.dumps(before))
        self.service.route_next()
        run = self.service.claim(True)
        self.assertIsNotNone(run)
        original_attachments = run.task.get("attachments")
        self.service.execute(run)
        self.assertNotIn("inputImages", run.task)
        self.assertEqual(run.task.get("attachments"), original_attachments)
        supplied = self.runtime.calls[0]
        self.assertEqual(supplied["inputImages"][0]["data"], PNG)
        self.assertNotIn("url", supplied["attachments"][0])
        for field in ("messages", "verification", "workspaceOperations", "repositories", "error"):
            self.assertNotIn(field, supplied)
        after = self.service.list_tasks()[0]
        self.assertEqual(after["attachments"][0]["status"], "ready")
        self.assertNotIn("inputImages", after)
        attachment_id = after["attachments"][0]["id"]
        self.assertEqual(after["messages"][0]["attachmentIds"], [attachment_id])
        self.assertEqual(self.service.materials.read(task_id, attachment_id), ("image/png", PNG))
        self.assertIsNone(self.service.materials.read("different-task", attachment_id))
        self.service.materials.prepare(task_id)
        self.loader.assert_called_once()

    def test_local_follow_up_stores_image_once_and_delivers_it_to_existing_worker(self):
        task_id = self.accept(attachments=[])
        self.service.route_next()
        self.service.execute(self.service.claim(True))
        trigger = Trigger(
            "localhost",
            "localhost",
            "follow-up:photo",
            f"localhost:{task_id}",
            "",
            "",
            "owner",
            "请按截图核对",
            task_id=task_id,
        )
        uploads = [("expected.png", "image/png", PNG)]
        for _ in range(2):
            self.assertEqual(self.service.accept(trigger, uploads=uploads), task_id)
        (task,) = self.service.list_tasks()
        (material,) = task["attachments"]
        self.assertEqual((material["name"], material["status"]), ("expected.png", "ready"))
        self.assertNotIn("attachmentIds", task["messages"][0])
        self.assertEqual(task["messages"][-1]["attachmentIds"], [material["id"]])
        self.assertNotIn("upload:", json.dumps(task))
        self.assertEqual(self.service.materials.read(task_id, material["id"]), ("image/png", PNG))
        self.service.execute(self.service.claim(True))
        self.assertEqual(self.runtime.calls[-1]["threadId"], "test-session")
        self.assertEqual(self.runtime.calls[-1]["inputImages"][0]["data"], PNG)
        self.assertIsNone(self.service.claim(True))
        with self.store.transaction() as db:
            event = db.execute("SELECT data FROM events WHERE event_id='follow-up:photo'").fetchone()["data"]
        self.assertNotIn("image-fixture", event)

    def test_reused_message_images(self):
        """两轮上传同一张图，重开数据库后仍能按消息找到同一材料。"""
        task_id = self.accept(attachments=[])
        self.service.route_next()
        self.service.execute(self.service.claim(True))
        for index in range(2):
            trigger = Trigger(
                "localhost",
                "localhost",
                f"event:{index}",
                f"localhost:{task_id}",
                "",
                "",
                "owner",
                f"对照图片 {index}",
                task_id=task_id,
            )
            self.service.accept(trigger, uploads=[("expected.png", "image/png", PNG)])
            self.service.execute(self.service.claim(True))
        self.store.close()
        reopened = Store(self.directory)
        self.addCleanup(reopened.close)
        (task,) = reopened.tasks()
        (file,) = task["attachments"]
        links = [msg["attachmentIds"] for msg in task["messages"] if "attachmentIds" in msg]
        self.assertEqual(links, [[file["id"]], [file["id"]]])

    def test_failure_is_explicit_and_does_not_claim_image_was_read(self):
        self.loader.side_effect = BackendError("CODING 附件权限不足")
        task_id = self.accept()
        self.service.route_next()
        self.service.execute(self.service.claim(True))
        material = self.runtime.calls[0]["attachments"][0]
        self.assertEqual((material["status"], material["error"]), ("failed", "CODING 附件权限不足"))
        self.assertEqual(self.runtime.calls[0]["inputImages"], [])
        self.assertIsNone(self.service.materials.read(task_id, material["id"]))

    def test_reply_saved_before_attachment_field_stays_idempotent(self):
        task_id = self.accept()
        self.service.route_next()
        with patch.object(self.runtime, "run_turn", return_value=WorkerOutput("question", "版本？")):
            self.service.execute(self.service.claim(True))
        question_id = self.service.list_tasks()[0]["questionId"]
        reply = Trigger(
            "localhost",
            "localhost",
            question_id,
            f"localhost:{task_id}",
            "",
            "",
            "owner",
            "v1",
            task_id=task_id,
            reply_to=question_id,
        )
        self.service.accept(reply)
        with self.store.transaction() as db:
            event = db.execute(
                "SELECT data FROM events WHERE source_instance='localhost' AND event_id=?", (question_id,)
            ).fetchone()
            value = json.loads(event["data"])
            value.pop("attachments")
            db.execute(
                "UPDATE events SET data=? WHERE source_instance='localhost' AND event_id=?",
                (json.dumps(value), question_id),
            )
        self.assertEqual(self.service.accept(reply), task_id)

    def test_private_exception_details_are_not_exposed(self):
        self.loader.side_effect = RuntimeError("secret signed URL")
        task_id = self.accept()
        self.service.materials.prepare(task_id)
        self.assertNotIn("secret", json.dumps(self.service.list_tasks()))

    def test_limits_unsupported_types_and_duplicate_ingress(self):
        refs = [reference(i) for i in range(12)]
        task_id = self.accept(attachments=refs)
        self.assertEqual(self.accept(attachments=refs), task_id)
        self.assertEqual(len(self.service.list_tasks()[0]["attachments"]), 9)
        self.service.materials.prepare(task_id)
        self.assertEqual(self.loader.call_count, 8)
        material = self.service.list_tasks()[0]["attachments"][-1]
        self.assertEqual(material["status"], "unsupported")

    def test_bad_type_and_size_do_not_reach_worker(self):
        for mime, value in (("text/html", b"<script>bad</script>"), ("image/png", b"a" * (MAX_ATTACHMENT_BYTES + 1))):
            with self.subTest(mime=mime):
                self.loader.return_value = mime, value
                task_id = self.accept(str(len(self.service.list_tasks()) + 1))
                self.service.materials.prepare(task_id)
                _, images = self.service.materials.worker_input(task_id)
                self.assertEqual(images, [])

    def test_new_command_refreshes_failed_reference_after_merge(self):
        target = self.accept(attachments=[{**reference(), "imageCount": 2}])
        self.service.route_next()
        self.loader.side_effect = BackendError("多图无法核对")
        self.service.materials.prepare(target)
        self.accept("2", [reference()])
        self.service.router = Mock()
        self.service.router.route.return_value = RoutingDecision("existing", target, "同任务")
        self.service.route_next()
        self.loader.side_effect = None
        self.service.materials.prepare(target)
        self.assertEqual(self.loader.call_args.args[0]["imageCount"], 1)
        self.assertEqual(self.service.list_tasks()[0]["attachments"][0]["status"], "ready")

    def test_material_survives_restart_and_task_merge(self):
        target = self.accept()
        self.service.route_next()
        self.service.materials.prepare(target)
        draft = self.accept("2", [{**reference(), "name": "renamed.png", "ordinal": 4, "imageCount": 2}, reference(2)])
        self.service.router = Mock()
        self.service.router.route.return_value = RoutingDecision("existing", target, "同任务")
        self.service.route_next()
        self.assertEqual(len(self.service.list_tasks()), 1)
        self.assertEqual(len(self.service.list_tasks()[0]["attachments"]), 2)
        with self.store.transaction() as db:
            self.assertEqual(
                db.execute("SELECT count(*) FROM task_attachments WHERE task_id=?", (draft,)).fetchone()[0], 0
            )
        self.store.close()
        reopened = Store(self.directory)
        self.addCleanup(reopened.close)
        material = reopened.tasks()[0]["attachments"][0]
        self.assertEqual(TaskMaterials(reopened).read(target, material["id"]), ("image/png", PNG))

    def test_http_serves_only_task_bound_ready_material(self):
        task_id = self.accept()
        self.service.materials.prepare(task_id)
        app = Mock(service=self.service)
        attachment = self.service.list_tasks()[0]["attachments"][0]
        with Workbench(app, 0) as server:
            thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
            thread.start()
            try:
                for path, status, headers in (
                    (attachment["url"], 200, {}),
                    (attachment["url"].replace(task_id, "other"), 404, {}),
                    (attachment["url"], 403, {"Origin": "https://evil.example"}),
                ):
                    connection = http.client.HTTPConnection("127.0.0.1", server.server_port)
                    try:
                        connection.request("GET", path, headers=headers)
                        response = connection.getresponse()
                        self.assertEqual(response.status, status)
                        body = response.read()
                        if status == 200:
                            self.assertEqual(body, PNG)
                            self.assertEqual(response.getheader("X-Content-Type-Options"), "nosniff")
                    finally:
                        connection.close()
            finally:
                server.shutdown()
                thread.join()
