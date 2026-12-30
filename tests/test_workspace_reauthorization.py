"""New Turns and owner instructions are distinct from retransmitted tool calls."""

import unittest

import tests.test_workspace_tools as fixtures
from sa.routing.router import RoutingDecision
from sa.workers.runtime import WorkerOutput
from tests.test_service import command


class WorkspaceReauthorization(unittest.TestCase):
    # Reuse setup/helpers without inheriting or importing another discovered TestCase.
    setUp = fixtures.WorkspaceToolsTest.setUp
    accept = fixtures.WorkspaceToolsTest.accept
    request = fixtures.WorkspaceToolsTest.request
    prepare = fixtures.WorkspaceToolsTest.prepare
    claim_tools = fixtures.WorkspaceToolsTest.claim_tools

    def finish_feedback(self):
        self.worker.run_turn.side_effect = None
        self.worker.run_turn.return_value = WorkerOutput("result", "保持已批准范围")
        run = self.service.claim(True)
        self.assertIsNotNone(run)
        self.service.execute(run)
        self.assertEqual(self.store.tasks()[0]["status"], "completed")

    def later_instruction(self, text, event="2"):
        task_id = self.store.tasks()[0]["id"]
        self.router.route.return_value = RoutingDecision("existing", task_id, "继续原任务")
        self.service.accept(command(event=event, text=text))
        while self.service.route_next():
            pass
        self.assertEqual(len(self.store.tasks()), 1)
        self.assertEqual(self.store.tasks()[0]["id"], task_id)

    def assert_single_current_question(self, task, total):
        question = task["questionId"]
        self.assertEqual(task["status"], "waiting")
        self.assertIsNotNone(question)
        with self.store.transaction() as db:
            self.service.workspaces.request(db, task["id"], "api", "重传同一次申请", "write")
        current = self.store.tasks()[0]
        self.assertEqual(current["questionId"], question)
        self.assertEqual(len([m for m in current["messages"] if "是否允许" in m["text"]]), total)
        return question

    def test_same_call_id_in_new_turn_executes_again_but_retransmission_does_not(self):
        self.accept()
        self.request("web")
        self.prepare()
        responses = []

        def execute(task, text, session, save):
            args = {"repository_id": "web", "argv": ["python3", "-V"]}
            first = self.tools.call(task, "workspace_exec", args, "call-1")
            second = self.tools.call(task, "workspace_exec", args, "call-1")
            self.assertEqual(second, first)
            responses.append(first)
            return WorkerOutput("result", "验证结束")

        self.worker.run_turn.side_effect = execute
        first_run = self.service.claim(True)
        self.service.execute(first_run)
        self.executor.execute.return_value = {"status": "completed", "exitCode": 0, "stdout": "second run"}
        self.later_instruction("修这张 BUG")
        second_run = self.service.claim(True)
        self.assertNotEqual(second_run.id, first_run.id)
        self.service.execute(second_run)
        self.assertEqual(self.executor.execute.call_count, 2)
        self.assertNotEqual(responses[0]["operationId"], responses[1]["operationId"])
        self.assertEqual(responses[1]["result"]["stdout"], "second run")
        self.assertEqual(len(self.store.tasks()[0]["workspaceOperations"]), 3)  # Initial request + two executions.

    def test_denied_upgrade_can_ask_again_only_after_new_owner_instruction(self):
        self.accept("只改前端")
        self.request("api", "read")
        self.prepare()
        self.request("api", "write")
        initial = self.store.tasks()[0]
        first_question = self.assert_single_current_question(initial, 1)
        self.service.apply_repository_decision(initial["id"], first_question, "deny")
        self.finish_feedback()

        self.later_instruction("修改 api")
        self.request("api", "write")
        task = self.store.tasks()[0]
        second_question = self.assert_single_current_question(task, 2)
        self.assertNotEqual(second_question, first_question)
        self.assertEqual(task["repositories"][0]["grantedAccess"], "read")
        self.service.apply_repository_decision(task["id"], second_question, "approve")
        self.prepare()
        self.assertEqual(self.store.tasks()[0]["repositories"][0]["grantedAccess"], "write")

    def test_new_instruction_invalidating_ready_grant_has_renewal_question(self):
        self.accept()
        self.request("api", "write")
        self.prepare()
        self.finish_feedback()
        original_path = self.store.tasks()[0]["repositories"][0]["worktreePath"]

        self.later_instruction("只改前端")
        self.request("api", "write")
        task = self.store.tasks()[0]
        question = self.assert_single_current_question(task, 1)
        self.service.apply_repository_decision(task["id"], question, "approve")
        self.prepare()
        task = self.store.tasks()[0]
        self.assertEqual(task["repositories"][0]["worktreePath"], original_path)
        run = self.claim_tools()
        result = self.tools.call(
            run.task,
            "workspace_apply_patch",
            {
                "repository_id": "api",
                "path": "app.txt",
                "old_text": "before",
                "new_text": "after",
            },
            "patch-after-renewal",
        )
        self.assertEqual(result["status"], "completed")
        self.executor.apply_patch.assert_called_once()


if __name__ == "__main__":
    unittest.main()
