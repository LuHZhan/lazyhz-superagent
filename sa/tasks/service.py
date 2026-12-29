"""任务受理、分派、输入投递和中断恢复。"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import traceback
from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from functools import partial
from time import monotonic

from ..db import verification_dao as verification_records
from ..db.attachment_dao import AttachmentDAO
from ..db.conversation_dao import ConversationDAO
from ..db.delivery_dao import DeliveryDAO
from ..db.event_dao import EventDAO
from ..db.issue_dao import IssueDAO
from ..db.permission_dao import PermissionBatch, PermissionDAO
from ..db.store import Store, identifier, now
from ..db.task_dao import TaskDAO
from ..db.task_views import TaskView, build_task_view, iter_task_views
from ..db.verification_schema import is_verification_locked
from ..db.workspace_dao import WorkspaceDAO
from ..errors import BackendError
from ..observability import TraceSink, safe_emit
from ..repositories import RepositoryCatalog
from ..routing.router import Router, RoutingDecision
from ..sources.coding.inbox import approval_event
from ..sources.trigger import Trigger
from ..workers.catalog import DEFAULT_WORKER_TYPE_ID, WorkerTypeCatalog
from ..workers.permissions import PermissionResult
from ..workers.runtime import DeliveryUncertain, WorkerInput, WorkerOutput
from ..workers.tools import WorkerIdentity
from ..workers.worker import Workers
from .materials import LocalImage, TaskMaterials
from .rules import can_follow_up, check_block_reason
from .timing import TaskTiming
from .workspaces import PREPARE, TaskWorkspaces


@dataclass(frozen=True)
class Run:
    id: str
    task: TaskView
    event: Trigger
    text: str


def _normalize_local_request(trigger: Trigger) -> Trigger:
    """本地创建重试时，旧请求的缺省值与显式选择 Codex 等价。"""
    if trigger.worker_type_id is None:
        return replace(trigger, worker_type_id=DEFAULT_WORKER_TYPE_ID)
    return trigger


def _get_accepted_task_id(db: sqlite3.Connection, trigger: Trigger) -> str | None:
    """返回重复请求的任务 ID，拒绝复用本地提交标识改写内容。"""
    old = EventDAO.get_by_key(db, trigger.source_instance, trigger.event_id)
    if old is None:
        return None
    if trigger.source == "local":
        previous = Trigger(**json.loads(old["data"]))
        if _normalize_local_request(previous) != _normalize_local_request(trigger):
            raise ValueError("此请求已提交其他任务内容，请刷新后重新创建")
    elif trigger.source == "localhost" and Trigger(**json.loads(old["data"])) != trigger:
        raise ValueError("原问题已收到其他答复" if trigger.reply_to else "此后续指令的请求标识已使用")
    return old["task_id"]


def _build_worker_input(view: TaskView) -> WorkerInput:
    """按执行契约摘取当前任务字段，不向 Runtime 传递工作台历史和操作记录。

    Args:
        view: 已按当前仓库配置补充有效权限和申请进度的任务视图。

    Returns:
        供执行或只读核对的输入。执行前单独加载最新材料，恢复时无需重新下载。

    Raises:
        BackendError: 任务缺少可核对的委派身份。
    """
    binding = WorkerIdentity.from_task(view).as_binding()
    return {
        **binding,
        "workerTypeId": view["workerTypeId"],
        "workerConfigId": view.get("workerConfigId"),
        "runId": view["runId"],
        "threadId": view["threadId"],
        "issue": view["issue"],
        "title": view["title"],
        "description": view["description"],
        "instruction": view["instruction"],
        "labels": view["labels"],
        "workspaceKind": view["workspaceKind"],
        "repositoryCatalog": view.get("repositoryCatalog", []),
        "repositoryRequests": view.get("repositoryRequests", []),
        "permissions": [
            {"repositoryId": item["repositoryId"], "read": item["read"], "write": item["write"]}
            for item in view["permissions"]
        ],
    }


def _get_block_reason(db: sqlite3.Connection, instance: str, issue: str, initial: bool = False) -> str | None:
    """查询指定 BUG 的任务阻塞原因。

    Args:
        db: 当前事务的 SQLite 数据库连接。
        instance: 信源实例标识。
        issue: 该信源实例中的 BUG 编号。
        initial: 是否处于首次受理阶段，仅影响 BUG 已关闭时的提示文案。

    Returns:
        BUG 已关闭或处理人已转出范围时，返回对应的阻塞原因。两者同时成立时优先提示已关闭。
        未查到记录或没有阻塞原因时返回 None。
    """
    status = IssueDAO.get_status(db, instance, issue)
    if status is None:
        return None
    return check_block_reason(status.in_scope, status.closed, initial)


def _is_delivery_uncertain(error: Exception, delivery: sqlite3.Row) -> bool:
    """判断失败后能否排除 Worker 已收到输入的可能。

    Args:
        error: 本次材料准备、执行或输出校验抛出的异常。
        delivery: 同一事务内读取的当前尝试的原生会话和回合记录。

    Returns:
        可能已送达时返回 True，必须先核对原回合，不能直接重发。
    """
    if isinstance(error, DeliveryUncertain) or delivery["native_turn"] is not None:
        return True
    # 后端可明确报告发送前失败。内部异常在会话已登记后无法提供相同保证。
    return not isinstance(error, BackendError) and delivery["native_session"] is not None


class TaskService:
    def __init__(self, store: Store, router: Router, workers: Workers,
                 repositories: RepositoryCatalog | None = None, *, trace: TraceSink | None = None,
                 get_worker_types: Callable[[], WorkerTypeCatalog] = WorkerTypeCatalog.codex) -> None:
        """装配任务受理、权限、材料和投递依赖，路由线程由调度器启动。

        Args:
            store: 持久化任务和事件的本地存储。
            router: 未单独配置信源路由时使用的分派器。
            workers: 按委派身份持有执行实例的注册表。
            repositories: 本机授权仓库目录，未启用仓库能力时为空。
            trace: 可选的执行事件观察器。
            get_worker_types: 事务外读取当前可用的 Worker 类型。
        """
        self.store = store
        self.trace = trace
        self.timing = TaskTiming()
        self.router = router
        self.routers_by_source: dict[str, Router] = {}
        self.workers = workers
        self.get_worker_types = get_worker_types
        self.workspaces = TaskWorkspaces(store, repositories)
        self.verification = None
        self.materials = TaskMaterials(store)
        # 受理方只负责保存输入并唤醒路由线程，分派顺序由路由线程控制。
        self.route_ready = threading.Event()

    def sync_issue_status(self, source_instance: str, issue: str, in_scope: bool, closed: bool) -> None:
        """同步外部 BUG 的最新状态，必要时暂停关联任务。

        BUG 已关闭或处理人已转出范围时，记录阻塞原因并暂停尚未完成的关联任务。
        已跳过的任务不受影响。状态为 uncertain 的任务仅记录阻塞原因，保留原状态和错误信息。
        阻塞条件解除后，本方法不会自动恢复任务。

        Args:
            source_instance: 信源实例标识。
            issue: 该信源实例中的 BUG 编号。
            in_scope: 当前处理人是否在监听范围内。
            closed: BUG 在信源中是否已关闭。
        """
        with self.store.transaction() as db:
            IssueDAO.upsert_status(db, source_instance, issue, in_scope, closed)
            reason = check_block_reason(in_scope, closed)
            if reason:
                TaskDAO.hold_by_issue(db, source_instance, issue, reason)
        self.timing.observe_issue(self.store, self.trace, source_instance, issue)

    def list_tasks(self) -> list[TaskView]:
        """列出所有任务，并为每个任务补充 Worker 执行上下文。

        Returns:
            按创建顺序排列的任务字典列表。每个字典包含任务详情、消息记录、
            仓库申请和当前生效的权限等信息。若任务有可用仓库，还会包含仓库目录。
        """
        with self.store.transaction() as db:
            tasks = []
            for row, task in iter_task_views(db):
                task["projectId"] = self.workspaces.source_projects.get(row["source_instance"])
                self.workspaces.worker_context(row, task, db)
                tasks.append(task)
        if self.verification:
            with self.verification.guard:
                waiting = self.verification.waiting.copy()
            for task in tasks:
                for step in (task["verification"] or {}).get("steps", []):
                    if step["status"] == "running" and step["attemptId"] in waiting:
                        step["status"] = "waiting_device"
        return tasks

    def apply_repository_decision(self, task_id: str, question: str, decision: str) -> None:
        """按问题提交仓库决定，事务提交后只为发生变化的决定记录事件。

        Args:
            task_id: 仓库申请所属任务。
            question: 待答复的申请问题编号。
            decision: 本人通过工作台提交的决定。

        Raises:
            ValueError: 申请已失效或决定不符合当前授权范围。
        """
        with self.store.transaction() as db:
            before = WorkspaceDAO.get_request_decision(db, task_id, question)
            self.workspaces.decide(db, task_id, question, decision)
        if before != decision:
            safe_emit(self.trace, "permission.decision", task_id=task_id,
                      data={"questionId": question, "decision": decision})
            self.timing.observe(self.store, self.trace, task_id, reason="repository_decision")

    def accept(self, trigger: Trigger, *, editing: object = None, uploads: list[LocalImage] | None = None) -> str:
        """接收事件，将新任务或回复及其材料保存在同一事务中。

        Args:
            trigger: 带来源标识的事件。
            editing: 本地回复携带的编辑计时信息。
            uploads: 本地用户提交的图片。

        Returns:
            新建或已接收过的任务 ID。

        Raises:
            ValueError: 事件无效或相同标识对应不同内容。
        """
        received_at = now()
        if not all(isinstance(v, str) and v.strip() for v in
                   (trigger.source, trigger.source_instance, trigger.event_id, trigger.thread_id,
                    trigger.actor_id, trigger.content)):
            raise ValueError("事件缺少身份、来源或正文")
        is_local = trigger.source == "localhost"
        if is_local and trigger.worker_type_id is not None:
            raise ValueError("已有任务不能更换 Worker 类型")
        if uploads:
            if not is_local or trigger.attachments:
                raise ValueError("图片上传只接受本地任务回复")
            trigger = replace(trigger, attachments=self.materials.upload_refs(uploads))
        is_reply = is_local and bool(trigger.reply_to)
        kind = "accepted"
        if is_local:
            kind = "reply" if is_reply else "input"
        worker_input = trigger.content
        if trigger.workspace_kind not in (None, "clone", "worktree") or trigger.merge_mode not in ("review", "auto"):
            raise ValueError("工作区模式或 MR 交付方式无效")
        # 读取本机授权可能需要文件锁。已受理请求直接返回，新请求在事务外读取授权。
        if not is_local:
            with self.store.transaction() as db:
                previous_id = _get_accepted_task_id(db, trigger)
            if previous_id is not None:
                return previous_id
            worker_types = self.get_worker_types()
        with self.store.transaction() as db:
            # 授权读取期间可能有另一个请求先完成受理。
            previous_id = _get_accepted_task_id(db, trigger)
            if previous_id is not None:
                return previous_id
            if is_local:
                task_id = self._reply(db, trigger) if is_reply else self._follow_up(db, trigger)
                if is_reply:
                    worker_input = self._build_permission_reply_input(db, trigger, task_id)
                priority = 1
            else:
                task_id = self._create_incoming_task(db, trigger, worker_types)
                priority = 0
            if uploads:
                keys = self.materials.add_uploads(db, task_id, trigger.attachments, uploads)
            else:
                keys = self.materials.add(db, task_id, trigger.source_instance, trigger.attachments)
            message_id = self.store.add_message(db, task_id, "user", trigger.content)
            if keys:
                ConversationDAO.link_attachments(db, message_id, keys)
            ConversationDAO.link_thread(db, task_id, trigger.source_instance, trigger.thread_id)
            EventDAO.append_ready(db, task_id, trigger, priority, worker_input)
        safe_emit(self.trace, f"task.{kind}", task_id=task_id,
                  data={"title": trigger.title, "text": trigger.content, "source": trigger.source,
                        "sourceInstance": trigger.source_instance, "threadId": trigger.thread_id,
                        "eventId": trigger.event_id, "questionId": trigger.reply_to, "receivedAt": received_at})
        if is_reply:
            self.timing.reply(self.store, self.trace, task_id, trigger.reply_to, editing, received_at)
        self.timing.observe(self.store, self.trace, task_id, reason=kind)
        if not is_local or is_reply:
            self.route_ready.set()
        return task_id

    @staticmethod
    def _create_incoming_task(db: sqlite3.Connection, trigger: Trigger, worker_types: WorkerTypeCatalog) -> str:
        """检查新任务的来源和监听范围，在路由前保存验收草稿。

        Args:
            db: 接收事件的事务。
            trigger: 尚未归属已有任务的指令。
            worker_types: 当前可用的 Worker 目录。

        Returns:
            新建的任务 ID。

        Raises:
            ValueError: 来源指定了归属、缺陷不可见或验收条件格式无效。
        """
        if trigger.task_id or trigger.reply_to:
            raise ValueError("外部指令须由 Router 确定归属")
        worker_type_id = worker_types.ensure_available(trigger.worker_type_id)
        worker_type = worker_types.get(worker_type_id)
        task_id = identifier()
        blocked = _get_block_reason(db, trigger.source_instance, trigger.issue, initial=True)
        if trigger.source == "coding" and trigger.event_id == approval_event(trigger.issue):
            visible = IssueDAO.is_visible_in_inbox(db, trigger.source_instance, trigger.issue)
            if blocked or not visible:
                raise ValueError(blocked or "缺陷已离开当前监听范围，请刷新后查看")
        TaskDAO.create(db, task_id, trigger, worker_type_id=worker_type_id,
                       worker_type_name=worker_type.name, worker_config_id=worker_type.config_id,
                       stage="skipped" if blocked else "route",
                       status="paused" if blocked else "queued", error=blocked)
        if trigger.criteria_draft:
            if not isinstance(trigger.criteria_draft, str):
                raise ValueError("验收条件应为每行一条的文本")
            items = [{"description": line.strip()} for line in trigger.criteria_draft.splitlines() if line.strip()]
            verification_records.save_criteria_draft(db, task_id, items)
        return task_id

    @staticmethod
    def _build_permission_reply_input(db: sqlite3.Connection, trigger: Trigger, task_id: str) -> str:
        """将权限澄清与尚未传给执行会话的原指令关联，普通问题直接使用答复。

        Args:
            db: 受理答复的事务。
            trigger: 本人提交的答复事件。
            task_id: 已核对的任务编号。

        Returns:
            待投递给执行会话的完整正文。

        Raises:
            ValueError: 无法还原被权限澄清暂时拦下的指令。
        """
        question = PermissionDAO.get_applied_question(db, task_id, trigger.reply_to)
        if question is None:
            return trigger.content
        original = EventDAO.get_held_input(db, task_id, question["run_id"])
        if original is None:
            raise ValueError("无法核对权限澄清对应的原指令，已保留原问题")
        return (f"继续执行以下待办指令：\n{original}\n\n"
                f"权限澄清：\n{question['text']}\n\n"
                f"你的答复：\n{trigger.content}")

    @staticmethod
    def _follow_up(db: sqlite3.Connection, trigger: Trigger) -> str:
        """复核会话、验证占用和工单状态，将可继续的原任务重新排队。

        Args:
            db: 受理后续指令的事务。
            trigger: 关联原任务的本地指令。

        Returns:
            已重新排队的任务 ID。

        Raises:
            ValueError: 任务不可继续、已进入验证或工单受阻。
        """
        task_id = trigger.task_id
        if not task_id:
            raise ValueError("请在原任务内发送后续指令")
        row = TaskDAO.get_by_id(db, task_id)
        if is_verification_locked(db, task_id):
            raise ValueError("当前任务正在验证，请先中止验证再继续编码")
        if not row or not can_follow_up(row):
            raise ValueError("当前任务无法继续处理，请刷新任务状态")
        blocked = _get_block_reason(db, row["source_instance"], row["issue"])
        if blocked:
            raise ValueError(blocked)
        TaskDAO.requeue(db, task_id)
        return task_id

    @staticmethod
    def _reply(db: sqlite3.Connection, trigger: Trigger) -> str:
        """核对答复与待处理问题的绑定，按原阶段恢复路由或执行。

        Args:
            db: 受理该答复的事务。
            trigger: 带任务和原问题编号的本地答复。

        Returns:
            已接受答复的任务 ID。

        Raises:
            ValueError: 问题已变化或必须通过专用仓库审批入口处理。
        """
        task_id = trigger.task_id
        if not task_id or not trigger.reply_to:
            raise ValueError("答复必须关联任务和原问题")
        row = TaskDAO.get_by_id(db, task_id)
        if not row or row["status"] not in ("waiting", "paused") or row["question_id"] != trigger.reply_to:
            raise ValueError("该任务当前没有此待答问题")
        if WorkspaceDAO.has_pending_request(db, task_id, trigger.reply_to):
            raise ValueError("请在仓库授权问题上为本任务选择允许或拒绝")
        stage = "route" if row["stage"] == "clarify" else "work"
        TaskDAO.apply_reply(db, task_id, stage)
        return task_id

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
        self.timing.claimed(self.trace, task_id, routing_id, phase="route",
                            source_instance=routed_event["source_instance"], event_id=routed_event["event_id"])
        safe_emit(self.trace, "router.started", component="router", task_id=task_id, run_id=routing_id,
                  data={"instruction": request.content, "title": request.title, "candidates": candidates,
                        "backend": type(router).__name__})
        try:
            observed = getattr(type(router), "route_observed", None)
            decision = (observed(router, request, candidates, self.trace, task_id) if callable(observed)
                        else router.route(request, candidates))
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
            safe_emit(self.trace, "router.failed", component="router", task_id=task_id, run_id=routing_id,
                      data={"errorType": type(error).__name__, "durationMs": round((monotonic() - started) * 1000)})
            self.timing.observe(self.store, self.trace, task_id, reason="router_failed")
            return True
        reply = (routed_event["source_instance"], routed_event["event_id"]) if len(events) > 1 else None
        target, applied, decision = self._apply_routing(
            task_id, decision, request.content, reply, explicit_worker=original.worker_type_id is not None,
        )
        safe_emit(self.trace, "router.completed", component="router", task_id=task_id, run_id=routing_id,
                  data={"decision": asdict(decision), "applied": applied, "targetTaskId": target,
                        "durationMs": round((monotonic() - started) * 1000)})
        self.timing.observe(self.store, self.trace, target, reason="router_completed")
        return True

    def _apply_routing(
        self, task_id: str, decision: RoutingDecision, content: str, reply: tuple[str, str] | None,
        *, explicit_worker: bool,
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
                different_type = existing["worker_type_id"] != row["worker_type_id"]
                different_config = (existing["worker_config_id"] is not None and row["worker_config_id"] is not None
                                    and existing["worker_config_id"] != row["worker_config_id"])
                if different_type or different_config:
                    difference = (f"与你选择的 {row['worker_type_id']} 不同" if different_type
                                  else "与本次选择的执行配置不同")
                    decision = RoutingDecision(
                        "clarify", None,
                        f"已有任务「{existing['title']}」使用 {existing['worker_type_id']}，"
                        f"{difference}。是否独立新建任务？"
                        "如需沿用原类型，请在已有任务中补充指令。",
                    )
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
                self._merge_input(db, task_id, decision.task_id)
                return decision.task_id, True, decision
            TaskDAO.assign_worker(db, task_id, worker_id=identifier(), assignment_id=identifier())
            return task_id, True, decision

    @staticmethod
    def _merge_input(db: sqlite3.Connection, draft: str, target: str) -> None:
        """在同一事务内合并附件、对话和事件，再按阻塞状态恢复目标任务。

        Args:
            db: 当前事务的连接。
            draft: 待合并的草稿任务 ID。
            target: 目标任务 ID。
        """
        AttachmentDAO.merge(db, draft, target)
        task = TaskDAO.get_by_id(db, target)
        if task["status"] in ("paused", "failed"):
            # Keep undelivered context together with the instruction that resumes this task.
            pending = EventDAO.supersede_pending_inputs(db, target, exclude_source=PREPARE)
            if pending:
                history = "\n".join(pending)
                EventDAO.prepend_latest_input(db, draft, f"此前待处理输入：\n{history}\n本次指令：\n")
        ConversationDAO.transfer_history(db, draft, target)
        EventDAO.transfer_to_task(db, draft, target)
        verification_records.transfer_draft(db, draft, target)
        TaskDAO.replace_draft_with_alias(db, draft, target)
        if _get_block_reason(db, task["source_instance"], task["issue"]):
            return
        TaskDAO.clear_hold(db, target)
        question = WorkspaceDAO.get_pending_question(db, target)
        if question:
            TaskDAO.wait_for_repository_decision(db, target, question["question_id"])
            return
        # An earlier uncertain send must be reconciled before any later input can run.
        TaskDAO.requeue_after_merge(db, target)

    def retry(self, task_id: str) -> str:
        """仅对明确失败的任务重新排队，路由阶段同时唤醒 Router。

        Args:
            task_id: 请求重试的任务。

        Returns:
            已重新排队的任务 ID。

        Raises:
            ValueError: 任务不存在或上次投递尚未确认失败。
        """
        with self.store.transaction() as db:
            task = TaskDAO.get_by_id(db, task_id)
            if not task or task["status"] != "failed":
                raise ValueError("仅能重试已确认失败且可重新投递的任务")
            TaskDAO.requeue(db, task_id)
        if task["stage"] == "route":
            self.route_ready.set()
        safe_emit(self.trace, "task.retry", task_id=task_id, data={"stage": task["stage"]})
        self.timing.observe(self.store, self.trace, task_id, reason="retry")
        return task_id

    def reconcile(self, task_id: str) -> bool:
        """优先核对权限批次，再只读查询执行回合，写入前复核任务归属。

        Args:
            task_id: 需要核对未知结果的任务。

        Returns:
            原投递已确认且结果已落库时为 True，无法确认时不会重新发送。

        Raises:
            ValueError: 任务不存在。
            BackendError: 绑定身份或后端输出无效。
        """
        permission_result = self._reconcile_permissions(task_id)
        if permission_result is not None:
            return permission_result
        with self.store.transaction() as db:
            task = TaskDAO.get_by_id(db, task_id)
            if task is None:
                raise ValueError("任务不存在")
            if task["status"] != "uncertain":
                return False
            event = EventDAO.get_uncertain_delivery(db, task_id, task["session_id"])
            if not event:
                return False
            receipt = DeliveryDAO.get_completed(db, task_id, event["run_id"],
                                                event["native_session"], event["native_turn"])
            snapshot = build_task_view(db, task)
            self.workspaces.worker_context(task, snapshot, db)
        if receipt is not None:
            output = WorkerOutput(**json.loads(receipt))
        elif event["native_turn"]:
            worker_input = _build_worker_input(snapshot)
            output = self.workers.get(worker_input).recover(worker_input, event["native_session"], event["native_turn"])
        else:
            return False
        if output is None:
            return False
        self._validate_output(output)
        with self.store.transaction() as db:
            task = TaskDAO.get_by_id(db, task_id)
            if task["status"] != "uncertain" or task["session_id"] != event["native_session"]:
                return False
            if receipt is not None and receipt != DeliveryDAO.get_completed(
                    db, task_id, event["run_id"], event["native_session"], event["native_turn"]):
                return False
            if not EventDAO.confirm_delivery(
                db, task_id, event["run_id"], event["native_session"], event["native_turn"]
            ):
                return False
            reason = task["hold_reason"] or _get_block_reason(db, task["source_instance"], task["issue"])
            if reason:
                TaskDAO.end_run(db, task_id, status="paused", error=reason)
            elif self.workspaces.permissions.pending(db, task):
                self.store.add_message(db, task_id, "system", "原回合已核对；先处理新指令的权限意图。")
                TaskDAO.end_run(db, task_id, status="queued")
            else:
                self._publish_output(db, task_id, output)
        safe_emit(self.trace, "worker.reconciled", task_id=task_id, run_id=event["run_id"],
                  session_id=event["native_session"], turn_id=event["native_turn"],
                  data={"reason": "history_verified", "originalEndAt": None})
        self.timing.observe(self.store, self.trace, task_id, reason="reconciled")
        return True

    def retry_interrupted(self, task_id: str, expected_turn_id: str) -> str:
        """仅在本人确认后继续中断回合，保留旧投递，用内部事件避免重复解释权限。

        Args:
            task_id: 待继续的任务。
            expected_turn_id: 本人明确选择继续的原生回合标识。

        Returns:
            已重新排队的任务 ID。

        Raises:
            ValueError: 回合不匹配、已有副作用或核对期间任务和权限发生变化。
            BackendError: 后端无法确认原回合仅包含用户输入。
        """
        if not isinstance(expected_turn_id, str) or not expected_turn_id.strip():
            raise ValueError("必须指定本人确认继续的原生回合 ID")

        def capture_retry_snapshot(
            db: sqlite3.Connection,
        ) -> tuple[sqlite3.Row, sqlite3.Row, TaskView, dict[str, object]]:
            """核对重发前提并保留两次事务之间必须保持不变的业务记录。

            Args:
                db: 读取重试依据的当前事务。

            Returns:
                任务、唯一待核对事件、工作台视图和用于比较的快照。

            Raises:
                ValueError: 任务不可继续或原回合已有操作和权限变更。
            """
            task = TaskDAO.get_by_id(db, task_id)
            if (not task or task["status"] != "uncertain" or task["stage"] != "work"
                    or task["run_id"] is not None or not task["worker_id"] or not task["assignment_id"]
                    or not task["session_id"] or task["hold_reason"]
                    or _get_block_reason(db, task["source_instance"], task["issue"])):
                raise ValueError("任务已改变或暂停，不能继续原中断回合")
            event_rows = EventDAO.list_by_task(db, task_id)
            pending = [row for row in event_rows if row["state"] not in ("done", "superseded")]
            if (len(pending) != 1 or pending[0]["state"] != "uncertain" or not pending[0]["run_id"]
                    or pending[0]["native_session"] != task["session_id"]
                    or pending[0]["native_turn"] != expected_turn_id):
                raise ValueError("待恢复投递不唯一、原回合不匹配或已有新输入，不能重新发送")
            event = pending[0]
            if (WorkspaceDAO.has_run_operations(db, task_id, event["run_id"])
                    or WorkspaceDAO.has_active_requests(db, task_id)
                    or PermissionDAO.has_unresolved_batches(db, task_id)
                    or self.workspaces.permissions.pending(db, task)):
                raise ValueError("原回合含操作、待处理申请或未核对权限，不能重新发送")
            view = build_task_view(db, task)
            self.workspaces.worker_context(task, view, db)
            version = {"task": dict(task), "events": [dict(row) for row in event_rows], "view": view}
            version["permissions"] = PermissionDAO.get_retry_snapshot(db, task_id)
            version["requests"] = WorkspaceDAO.get_retry_snapshot(db, task_id)
            return task, event, view, version

        with self.store.transaction() as db:
            _, event, view, before = capture_retry_snapshot(db)
        worker_input = _build_worker_input(view)
        worker = self.workers.get(worker_input)
        if worker.confirm_interrupted(worker_input, event["native_session"], expected_turn_id) is not True:
            raise BackendError("原回合尚未确认中断、历史不完整或已有执行内容，不能重新发送")
        with self.store.transaction() as db:
            task, event, _, current = capture_retry_snapshot(db)
            if current != before:
                raise ValueError("核对期间任务或权限已改变，不能重新发送")
            EventDAO.set_delivery_state(db, event["source_instance"], event["event_id"], "superseded")
            self.workspaces._enqueue(db, task, "sa:continuation", event["worker_input"])
            self.store.add_message(db, task_id, "system",
                "已按本人明确要求继续；原回合已确认中断且无执行内容，保留原投递记录及已核对权限。")
        self.timing.observe(self.store, self.trace, task_id, reason="retry_interrupted")
        return task_id

    def _reconcile_permissions(self, task_id: str) -> bool | None:
        """在事务外只读核对权限回合，重新检查批次状态后才应用结果。

        Args:
            task_id: 可能存在未知权限投递的任务。

        Returns:
            成功处理时为 True，仍无法确认时为 False，没有待核对的权限批次时为 None。
        """
        with self.store.transaction() as db:
            task = TaskDAO.get_by_id(db, task_id)
            if not task or task["status"] != "uncertain":
                return None
            batch = PermissionDAO.get_uncertain_batch(db, task_id)
            if batch is None:
                return None
            if not batch["native_session"]:
                return False
            batch = dict(batch)
            receipt = DeliveryDAO.get_completed(db, task_id, batch["run_id"], batch["native_session"],
                                                batch["native_turn"], batch["id"])
            snapshot = build_task_view(db, task)
        if receipt is not None:
            value = json.loads(receipt)
        elif batch["native_turn"]:
            value = self.workers.get(snapshot).read_permissions(snapshot, batch["native_session"], batch["native_turn"])
        else:
            return False
        if value is None:
            return False
        with self.store.transaction() as db:
            task = TaskDAO.get_by_id(db, task_id)
            latest = PermissionDAO.get_batch(db, batch["id"])
            if task["status"] != "uncertain" or latest is None or dict(latest) != batch:
                return False
            if receipt is not None and receipt != DeliveryDAO.get_completed(
                    db, task_id, batch["run_id"], batch["native_session"], batch["native_turn"], batch["id"]):
                return False
            question = self.workspaces.permissions.apply(db, task, batch, value)
            EventDAO.set_run_state(db, task_id, batch["run_id"], "done" if question else "ready",
                                   expected="uncertain")
            reason = task["hold_reason"] or _get_block_reason(db, task["source_instance"], task["issue"])
            if reason:
                status = "paused"
            elif question:
                status = "waiting"
            else:
                status = "queued"
            TaskDAO.apply_run_result(db, task_id, status=status, question_id=question, error=reason)
        self.timing.observe(self.store, self.trace, task_id, reason="permissions_reconciled")
        return True

    def claim(self, allow_new: bool) -> Run | None:
        """在同一事务中领取事件和任务，提交后才记录排队结束时间。

        Args:
            allow_new: 为 False 时只领取高优先级续聊事件。

        Returns:
            包含任务快照、原事件和投递正文的尝试，队列没有可领取事件时为 None。
        """
        with self.store.transaction() as db:
            event = EventDAO.get_next_ready(db, allow_new)
            if not event:
                return None
            row = TaskDAO.get_by_id(db, event["task_id"])
            task = build_task_view(db, row)
            self.workspaces.worker_context(row, task, db)
            task["continuation"] = bool(event["priority"])
            run_id = identifier()
            task["runId"] = run_id
            TaskDAO.start_run(db, task["id"], run_id)
            EventDAO.start_run(db, event["source_instance"], event["event_id"], run_id)
            run = Run(run_id, task, Trigger(**json.loads(event["data"])), event["worker_input"])
        self.timing.claimed(self.trace, task["id"], run_id, phase="work",
                            source_instance=event["source_instance"], event_id=event["event_id"])
        self.timing.observe(self.store, self.trace, task["id"], reason="claimed")
        return run

    def execute(self, run: Run) -> None:
        """执行已领取的任务，所有退出分支均观察最终状态。

        Args:
            run: 当前运行，权限变更时会原地刷新其中的工作区信息。
        """
        try:
            self._execute(run)
        finally:
            # 包括权限提问、工作区准备、暂停与过期结果，不依赖某条成功路径。
            self.timing.observe(self.store, self.trace, run.task["id"], reason="execution_returned")

    def _execute(self, run: Run) -> None:
        """先解决授权和工作区准备，再执行并提交当前回合。

        Args:
            run: 已领取的尝试，权限解释可能刷新其中的任务视图。
        """
        if not self.resolve_permissions(run):
            return
        if run.event.source_instance == PREPARE:
            self.workspaces.prepare(run)
            return

        try:
            answer = self._run_worker(run)
        except Exception as error:  # noqa: BLE001 - 所有后端异常都必须核对是否已经投递。
            self._record_worker_failure(run, error)
            return
        # Worker 已返回，提交失败不能改记为发送失败。
        self._commit_worker_output(run, answer)

    def _save_worker_session(self, run: Run, session_id: str, native_turn_id: str | None = None) -> None:
        """先登记会话，再在收到回执时补记回合 ID。暂停后仍需保留已发送的回执。

        Args:
            run: 需要绑定会话的执行尝试。
            session_id: 后端确认的会话。
            native_turn_id: 已接收输入的原生回合，发送前为空。

        Raises:
            BackendError: 会话标识无效、与任务不符或已禁止继续投递。
            DeliveryUncertain: 后端确认的回合标识无效。
        """
        task_id = run.task["id"]
        if not isinstance(session_id, str) or not session_id.strip():
            raise BackendError("未取得有效 Worker 会话标识")
        if native_turn_id is not None and (not isinstance(native_turn_id, str) or not native_turn_id.strip()):
            raise DeliveryUncertain("原生回合标识无法核对")
        with self.store.transaction() as db:
            row = TaskDAO.get_by_id(db, task_id)
            if row["session_id"] and row["session_id"] != session_id:
                raise BackendError("返回的 Worker 会话与原任务不一致")
            if row["run_id"] != run.id or (native_turn_id is None and row["status"] != "running"):
                raise BackendError("任务已暂停，停止投递")
            TaskDAO.save_session(db, task_id, session_id)
            EventDAO.save_session(db, task_id, run.id, session_id, native_turn_id)
        safe_emit(self.trace, "worker.session", component="worker", task_id=task_id,
                  run_id=run.id, session_id=session_id, turn_id=native_turn_id)

    def _run_worker(self, run: Run) -> WorkerOutput:
        """在数据库事务外准备材料，单独组装本轮输入并校验返回值。

        Args:
            run: 已完成权限核对的尝试。

        Returns:
            仍需检查任务状态后才能发布的 Worker 输出。

        Raises:
            BackendError: 无法准备输入、执行失败或输出不符合契约。
        """
        task_id = run.task["id"]
        self.materials.prepare(task_id)
        manifest, images = self.materials.worker_input(task_id)
        worker_input = _build_worker_input(run.task)
        worker_input["attachments"] = manifest
        worker_input["inputImages"] = images
        worker = self.workers.get(worker_input)
        save_session = partial(self._save_worker_session, run)
        started = monotonic()
        safe_emit(self.trace, "worker.started", component="worker", task_id=task_id, run_id=run.id,
                  session_id=run.task.get("threadId"),
                  data={"text": run.text, "backend": worker.runtime_name,
                        "assignmentId": run.task.get("assignmentId")})
        returned = False
        try:
            answer = worker.execute(worker_input, run.text, save_session)
            self._validate_output(answer)
            returned = True
            return answer
        finally:
            # 本地调用已结束不等于模型成功，也不意味着随后结果一定被业务采用。
            safe_emit(self.trace, "worker.ended", component="worker", task_id=task_id, run_id=run.id,
                      session_id=run.task.get("threadId"),
                      data={"durationMs": round((monotonic() - started) * 1000),
                            "status": "returned" if returned else "error", "boundary": "runtime_call"})

    def _record_worker_failure(self, run: Run, error: Exception) -> None:
        """仅更新当前尝试，区分明确失败、投递不确定和已被取代的输入。

        Args:
            run: 失败的执行尝试。
            error: 本次调用抛出的异常，内部异常只记录类型和代码位置。
        """
        task_id = run.task["id"]
        with self.store.transaction() as db:
            task = TaskDAO.get_run_delivery(db, task_id, run.id)
            if task is None or task["run_id"] != run.id:
                return
            uncertain = _is_delivery_uncertain(error, task)
            if isinstance(error, BackendError):
                message = str(error)
            else:
                frame = traceback.extract_tb(error.__traceback__)[-1]
                logging.getLogger(__name__).error(
                    "Worker %s at %s:%d (%s), task %s",
                    type(error).__name__, frame.filename, frame.lineno, frame.name, task_id)
                detail = "请核对原回合的投递结果" if uncertain else "本轮输入尚未投递"
                message = f"Worker 内部错误（{type(error).__name__}），{detail}"
            if task["status"] != "running" and not uncertain:
                EventDAO.set_delivery_state(db, run.event.source_instance, run.event.event_id, "superseded")
                TaskDAO.release_run(db, task_id)
                return
            EventDAO.set_delivery_state(db, run.event.source_instance, run.event.event_id,
                                        "uncertain" if uncertain else "ready")
            status = "uncertain" if uncertain else "failed"
            TaskDAO.end_run(db, task_id, status=status, error=message)
        safe_emit(self.trace, "worker.failed", component="worker", task_id=task_id, run_id=run.id,
                  session_id=task["native_session"], turn_id=task["native_turn"],
                  data={"status": status, "error": message})

    def _commit_worker_output(self, run: Run, answer: WorkerOutput) -> None:
        """在同一事务内确认投递并复核权限，丢弃已过期的输出。

        Args:
            run: 已返回的执行尝试。
            answer: 校验通过的输出。
        """
        task_id = run.task["id"]
        with self.store.transaction() as db:
            task = TaskDAO.get_by_id(db, task_id)
            if task["run_id"] != run.id:
                return
            EventDAO.set_delivery_state(db, run.event.source_instance, run.event.event_id, "done")
            if task["status"] != "running":
                TaskDAO.release_run(db, task_id)
                return
            if self.workspaces.permissions.pending(db, task):
                # 后来的用户指令优先，旧回合的提问或仓库申请不能恢复已收紧的权限。
                self.store.add_message(db, task_id, "system", "旧回合已结束；先核对新指令的权限意图，再继续任务。")
                TaskDAO.end_run(db, task_id, status="queued")
                return
            self._publish_output(db, task_id, answer)
        safe_emit(self.trace, "worker.completed", component="worker", task_id=task_id, run_id=run.id,
                  session_id=task["session_id"], data={"output": asdict(answer)})

    def _save_permission_session(
        self, run: Run, batch_id: str, session_id: str, turn_id: str | None = None,
    ) -> None:
        """先绑定权限会话，再记录投递回执，避免暂停后误发或重发。

        Args:
            run: 权限解析所属的执行。
            batch_id: 待投递批次。
            session_id: 独立权限会话。
            turn_id: 后端确认投递后返回的回合 ID。

        Raises:
            BackendError: 会话标识错误或任务已暂停。
            DeliveryUncertain: 投递回执中的回合标识不可用。
        """
        if not isinstance(session_id, str) or not session_id.strip():
            raise BackendError("权限解析缺少有效会话标识")
        if turn_id is not None and (not isinstance(turn_id, str) or not turn_id.strip()):
            raise DeliveryUncertain("权限解析回合标识无效")
        with self.store.transaction() as db:
            current = PermissionDAO.get_batch(db, batch_id)
            task = TaskDAO.get_by_id(db, run.task["id"])
            if current["native_session"] and current["native_session"] != session_id:
                raise BackendError("权限解析会话不匹配")
            if task["run_id"] != run.id or (turn_id is None and task["status"] != "running"):
                raise BackendError("任务已暂停，停止权限解析投递")
            PermissionDAO.save_batch_session(db, batch_id, session_id, turn_id)
        safe_emit(self.trace, "permission.session", component="permission_interpreter", task_id=run.task["id"],
                  run_id=run.id, session_id=session_id, turn_id=turn_id, data={"batchId": batch_id})

    def resolve_permissions(self, run: Run) -> bool:
        """在工作区操作前单独解析用户指令，并处理未确认的投递。

        Args:
            run: 刚领取的任务执行。

        Returns:
            当前执行能否继续使用工作区工具。
        """
        with self.store.transaction() as db:
            row = TaskDAO.get_by_id(db, run.task["id"])
            if row["run_id"] != run.id:
                return False
            if row["status"] != "running":
                # A pause/reopen can happen between claim and execution. Release
                # this stale claim so the explicit continuation can be selected.
                EventDAO.set_run_state(db, row["id"], run.id, "superseded", expected="running")
                TaskDAO.release_run(db, row["id"])
                return False
            try:
                # 已受理的任务可能在等待期间被禁用，准备工作区之前也要检查。
                if self.workers.ensure_active:
                    self.workers.ensure_active(WorkerIdentity.from_task(run.task))
                batch = self.workspaces.permissions.begin(db, row, run.id)
            except (BackendError, ValueError) as error:
                EventDAO.set_run_state(db, row["id"], run.id, "ready")
                TaskDAO.end_run(db, row["id"], status="failed", error=f"权限解析未发送：{error}")
                return False
        if batch is None:
            return True
        completed = False
        safe_emit(self.trace, "permission.started", component="permission_interpreter", task_id=run.task["id"],
                  run_id=run.id, data={"batchId": batch["id"], "context": json.loads(batch["context"])})

        save_permission = partial(self._save_permission_session, run, batch["id"])
        try:
            # 解析回合使用独立身份，既不接收 BUG 描述，也不继承执行会话及历史。
            interpreter = self.workers.get(run.task).interpret_permissions
            value = interpreter(run.task, json.loads(batch["context"]), save_permission)
            completed = True
            proceed, question = self._apply_permissions(run, batch, value)
            # 业务事务提交后才报告权限应用结果。
            safe_emit(self.trace, "permission.completed", component="permission_interpreter",
                      task_id=run.task["id"], run_id=run.id,
                      data={"batchId": batch["id"], "result": value, "questionId": question})
            return proceed
        except Exception as error:
            with self.store.transaction() as db:
                current = PermissionDAO.get_batch(db, batch["id"])
                task = TaskDAO.get_by_id(db, run.task["id"])
                if current["state"] == "applied":
                    raise
                # ACP 已封存的终态可用于核对。业务事务回滚后不能重新投递同一权限批次。
                confirmed = completed and current["native_session"] is not None and DeliveryDAO.get_completed(
                    db, run.task["id"], run.id, current["native_session"], current["native_turn"], batch["id"]
                ) is not None
                uncertain = confirmed or (not completed and (
                    current["native_session"] is not None or isinstance(error, DeliveryUncertain)))
                detail = str(error) if isinstance(error, BackendError) else f"权限意图结果无法通过校验（{type(error).__name__}）"
                PermissionDAO.record_batch_error(db, batch["id"], "uncertain" if uncertain else "failed", detail)
                EventDAO.set_run_state(db, run.task["id"], run.id, "uncertain" if uncertain else "ready")
                status = "uncertain" if uncertain else ("paused" if task["hold_reason"] else "failed")
                TaskDAO.end_run_if_current(db, run.task["id"], run.id, status=status,
                                           error=task["hold_reason"] or detail)
            safe_emit(self.trace, "permission.failed", component="permission_interpreter", task_id=run.task["id"],
                      run_id=run.id, data={"batchId": batch["id"], "error": detail, "uncertain": uncertain})
            return False

    def _apply_permissions(
        self, run: Run, batch: PermissionBatch, value: PermissionResult,
    ) -> tuple[bool, str | None]:
        """在同一事务应用授权并判断本次执行能否继续。

        Args:
            run: 已领取的任务执行。
            batch: 交给 Worker 解析的原始批次。
            value: 需要结合最新任务状态复核的解析结果。

        Returns:
            是否继续当前执行，以及需要用户回答的问题 ID。

        Raises:
            BackendError: 解析期间原执行已被替换。
            ValueError: 权限结果或仓库配置未通过校验。
        """
        with self.store.transaction() as db:
            row = TaskDAO.get_by_id(db, run.task["id"])
            if row["run_id"] != run.id:
                raise BackendError("权限解析对应的任务执行已改变")
            question = self.workspaces.permissions.apply(db, row, batch, value)
            pending = self.workspaces.permissions.pending(db, row)
            reason = row["hold_reason"] or _get_block_reason(db, row["source_instance"], row["issue"])
            if question or pending or reason or row["status"] != "running":
                EventDAO.set_run_state(db, row["id"], run.id, "done" if question else "ready")
                paused = reason or row["status"] == "paused"
                status = "paused" if paused else ("waiting" if question else "queued")
                TaskDAO.apply_run_result(db, row["id"], status=status, question_id=question, error=reason)
                return False, question
            run.task.update(build_task_view(db, row))
            self.workspaces.worker_context(row, run.task, db)
            return True, None

    @staticmethod
    def _validate_output(output: WorkerOutput) -> None:
        """检查回合输出及仓库申请字段，不合规时保留投递记录供核对。

        Args:
            output: 后端已结束的回合结果。

        Raises:
            DeliveryUncertain: 回合可能已执行，但输出不能安全发布。
        """
        if (not isinstance(output, WorkerOutput) or output.kind not in ("question", "result", "repository_request")
                or not isinstance(output.text, str) or not output.text.strip()):
            raise DeliveryUncertain("Worker 已执行，但返回内容无法确认为问题或结果")
        if output.kind == "repository_request" and (
                not isinstance(output.repository_id, str) or not 0 < len(output.repository_id) <= 128
                or len(output.text) > 4000 or output.access not in ("read", "write")):
            raise DeliveryUncertain("Worker 的仓库请求缺少有效仓库标识或原因过长")

    def _publish_output(self, db: sqlite3.Connection, task_id: str, answer: WorkerOutput) -> None:
        """在同一事务中提交仓库申请或助手消息，并根据问题和剩余输入决定后续状态。

        Args:
            db: 原运行归属已复核的提交事务。
            task_id: 接收回合结果的任务。
            answer: 已校验的 Worker 输出。
        """
        if answer.kind == "repository_request":
            self.workspaces.request(db, task_id, answer.repository_id, answer.text, answer.access)
            WorkspaceDAO.complete_request_operations(db, task_id, now())
            return
        message_id = self.store.add_message(db, task_id, "assistant", answer.text)
        waiting = answer.kind == "question"
        more = EventDAO.has_ready_events(db, task_id)
        status = "waiting" if waiting else ("queued" if more else "completed")
        TaskDAO.apply_run_result(db, task_id, status=status, question_id=message_id if waiting else None)
