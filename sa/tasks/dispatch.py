"""为待路由任务选择目标，复核 Worker 配置并合并指令或请求澄清。"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from time import monotonic

from ..db import verification_dao as verification_records
from ..db.attachment_dao import AttachmentDAO
from ..db.conversation_dao import ConversationDAO
from ..db.event_dao import EventDAO
from ..db.store import Store, identifier
from ..db.task_dao import TaskDAO
from ..db.workspace_dao import WorkspaceDAO
from ..observability import TraceSink, trace_emit_safe
from ..routing.router import Router, RoutingDecision
from ..sources.trigger import Trigger
from ..workers.catalog import WorkerTypeCatalog
from .rules import get_block_reason
from .trace_timing import TraceTaskTiming
from .workspaces import PREPARE


def _check_worker_choice(draft: sqlite3.Row, existing: sqlite3.Row, decision: RoutingDecision) -> RoutingDecision:
    """显式选择与已有委派冲突时，先向用户澄清。

    Args:
        draft: 用户本次新建的任务。
        existing: 路由选中的目标任务。
        decision: 通过候选范围校验的路由结果。

    Returns:
        配置相容时沿用原决定，否则改为请求澄清。
    """
    different_type = existing["worker_type_id"] != draft["worker_type_id"]
    different_config = (
        existing["worker_config_id"] is not None
        and draft["worker_config_id"] is not None
        and existing["worker_config_id"] != draft["worker_config_id"]
    )
    if different_type or different_config:
        difference = f"与你选择的 {draft['worker_type_id']} 不同" if different_type else "与本次选择的执行配置不同"
        return RoutingDecision(
            "clarify",
            None,
            f"已有任务「{existing['title']}」使用 {existing['worker_type_id']}，"
            f"{difference}。是否独立新建任务？"
            "如需沿用原类型，请在已有任务中补充指令。",
        )
    return decision


def merge_input(db: sqlite3.Connection, draft: str, target: str) -> None:
    """在同一事务内合并附件、对话和事件，再按阻塞状态恢复目标任务。

    Args:
        db: 当前事务的连接。
        draft: 待合并的草稿任务 ID。
        target: 目标任务 ID。
    """
    AttachmentDAO.merge(db, draft, target)
    task = TaskDAO.get_by_id(db, target)
    if task["status"] in ("paused", "failed"):
        # 暂停期间未投递的上下文与本次恢复指令一起发送。
        pending = EventDAO.supersede_pending_inputs(db, target, exclude_source=PREPARE)
        if pending:
            history = "\n".join(pending)
            EventDAO.prepend_latest_input(db, draft, f"此前待处理输入：\n{history}\n本次指令：\n")
    ConversationDAO.transfer_history(db, draft, target)
    EventDAO.transfer_to_task(db, draft, target)
    verification_records.transfer_draft(db, draft, target)
    TaskDAO.replace_draft_with_alias(db, draft, target)
    if get_block_reason(db, task["source_instance"], task["issue"]):
        return
    TaskDAO.clear_hold(db, target)
    question = WorkspaceDAO.get_pending_question(db, target)
    if question:
        TaskDAO.wait_for_repository_decision(db, target, question["question_id"])
        return
    # An earlier uncertain send must be reconciled before any later input can run.
    TaskDAO.requeue_after_merge(db, target)


@dataclass(frozen=True)
class TaskDispatcher:
    """在事务外等待 Router，再在新事务内应用路由决定。"""

    store: Store
    router: Router
    routers_by_source: dict[str, Router]
    get_worker_types: Callable[[], WorkerTypeCatalog]
    trace_timing: TraceTaskTiming
    trace: TraceSink | None

    def route_next(self) -> bool:
        """按任务原始信源分派最早的待处理输入，澄清回复仍使用原 Router。

        Returns:
            本轮是否处理了待分派的任务。
        """
        with self.store.transaction() as db:
            task_id = TaskDAO.get_next_routing_id(db)
            if task_id is None:
                return False
            events = EventDAO.list_trigger_data(db, task_id)
            original = Trigger(**json.loads(events[0]["data"]))
            request = original
            if len(events) > 1:
                messages = ConversationDAO.list_messages(db, task_id)
                request = replace(original, content="\n".join(m["role"] + "：" + m["text"] for m in messages))
            candidates = TaskDAO.list_routing_candidates(db, task_id, original)
            draft = TaskDAO.get_by_id(db, task_id)
        router = self.routers_by_source.get(original.source, self.router)
        started = monotonic()
        routing_id = identifier()
        routed_event = json.loads(events[-1]["data"])
        self.trace_timing.claimed(
            self.trace,
            task_id,
            routing_id,
            phase="route",
            source_instance=routed_event["source_instance"],
            event_id=routed_event["event_id"],
        )
        trace_emit_safe(
            self.trace,
            "router.started",
            component="router",
            task_id=task_id,
            run_id=routing_id,
            data={
                "instruction": request.content,
                "title": request.title,
                "candidates": candidates,
                "backend": type(router).__name__,
            },
        )
        try:
            observed = getattr(type(router), "route_observed", None)
            decision = (
                observed(router, request, candidates, self.trace, task_id)
                if callable(observed)
                else router.route(request, candidates)
            )
            if decision.action not in {"new", "existing", "clarify"}:
                raise ValueError("Router 返回了无效的任务分派")
            if decision.action == "existing" and decision.task_id not in {c["id"] for c in candidates}:
                raise ValueError("Router 返回了不在候选范围内的任务")
            if decision.action == "clarify" and not decision.summary.strip():
                raise ValueError("Router 缺少需要澄清的问题")
            if decision.action == "new":
                # Router 可能等待过澄清或配置重载，在事务外重新核对待委派的配置。
                self.get_worker_types().get_bound(draft["worker_type_id"], draft["worker_config_id"])
        except Exception as error:  # noqa: BLE001 - Router failures become durable task failures.
            with self.store.transaction() as db:
                TaskDAO.mark_routing_failed(db, task_id, str(error))
            trace_emit_safe(
                self.trace,
                "router.failed",
                component="router",
                task_id=task_id,
                run_id=routing_id,
                data={"errorType": type(error).__name__, "durationMs": round((monotonic() - started) * 1000)},
            )
            self.trace_timing.observe(self.store, self.trace, task_id, reason="router_failed")
            return True
        reply = (routed_event["source_instance"], routed_event["event_id"]) if len(events) > 1 else None
        target, applied, decision = self._apply_routing(
            task_id,
            decision,
            request.content,
            reply,
            explicit_worker=original.worker_type_id is not None,
        )
        trace_emit_safe(
            self.trace,
            "router.completed",
            component="router",
            task_id=task_id,
            run_id=routing_id,
            data={
                "decision": asdict(decision),
                "applied": applied,
                "targetTaskId": target,
                "durationMs": round((monotonic() - started) * 1000),
            },
        )
        self.trace_timing.observe(self.store, self.trace, target, reason="router_completed")
        return True

    def _apply_routing(
        self,
        task_id: str,
        decision: RoutingDecision,
        content: str,
        reply: tuple[str, str] | None,
        *,
        explicit_worker: bool,
    ) -> tuple[str, bool, RoutingDecision]:
        """在路由返回后重新核对任务状态，再等待澄清、合并输入或分配 Worker。

        Args:
            task_id: 等待分派的任务。
            decision: 已检查过候选范围的路由决定。
            content: 包含原指令和澄清答复的完整输入。
            reply: 澄清事件的信源实例和事件编号，首次分派时为空。
            explicit_worker: 创建请求是否显式指定了执行类型。

        Returns:
            最终归属的任务 ID，是否已应用及最终路由决定。
        """
        with self.store.transaction() as db:
            row = TaskDAO.get_by_id(db, task_id)
            if decision.action == "existing" and explicit_worker:
                existing = TaskDAO.get_by_id(db, decision.task_id)
                decision = _check_worker_choice(row, existing, decision)
            if row["status"] != "queued":
                return task_id, False, decision
            if decision.action == "clarify":
                question = self.store.add_message(db, task_id, "assistant", decision.summary)
                TaskDAO.wait_for_clarification(db, task_id, question)
                return task_id, True, decision
            if reply is not None:
                source, event_id = reply
                EventDAO.consolidate_clarification(db, task_id, source, event_id, content)
            if decision.action == "existing":
                merge_input(db, task_id, decision.task_id)
                return decision.task_id, True, decision
            TaskDAO.assign_worker(db, task_id, worker_id=identifier(), assignment_id=identifier())
            return task_id, True, decision
