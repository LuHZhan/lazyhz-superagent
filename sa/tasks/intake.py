"""受理信源事件和本地答复，按事件身份去重并与材料一起保存。"""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Callable
from dataclasses import dataclass, replace

from ..db import verification_dao as verification_records
from ..db.conversation_dao import ConversationDAO
from ..db.event_dao import EventDAO
from ..db.issue_dao import IssueDAO
from ..db.permission_dao import PermissionDAO
from ..db.store import Store, identifier, now
from ..db.task_dao import TaskDAO
from ..db.verification_schema import is_verification_locked
from ..db.workspace_dao import WorkspaceDAO
from ..observability import TraceSink, trace_emit_safe
from ..sources.coding.inbox import approval_event
from ..sources.trigger import Trigger
from ..workers.catalog import DEFAULT_WORKER_TYPE_ID, WorkerTypeCatalog
from .materials import LocalImage, TaskMaterials
from .rules import can_follow_up, get_block_reason
from .trace_timing import TraceTaskTiming


def _normalize_local_request(trigger: Trigger) -> Trigger:
    """本地创建重试时，旧请求的缺省值与显式选择 Codex 等价。

    Args:
        trigger: 待比较的历史或当前事件。

    Returns:
        补齐默认执行类型的事件，不修改原始请求。
    """
    if trigger.worker_type_id is None:
        return replace(trigger, worker_type_id=DEFAULT_WORKER_TYPE_ID)
    return trigger


def _get_accepted_task_id(db: sqlite3.Connection, trigger: Trigger) -> str | None:
    """返回重复请求的任务 ID，拒绝复用本地提交标识改写内容。

    Args:
        db: 查询历史投递的事务。
        trigger: 本次收到的事件。

    Returns:
        原任务标识，首次提交时为空。

    Raises:
        ValueError: 同一请求标识对应不同的本地指令。
    """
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


@dataclass(frozen=True)
class TaskIntake:
    """只在受理成功并提交之后唤醒路由线程。"""

    store: Store
    materials: TaskMaterials
    get_worker_types: Callable[[], WorkerTypeCatalog]
    route_ready: threading.Event
    trace_timing: TraceTaskTiming
    trace: TraceSink | None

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
        if not all(
            isinstance(v, str) and v.strip()
            for v in (
                trigger.source,
                trigger.source_instance,
                trigger.event_id,
                trigger.thread_id,
                trigger.actor_id,
                trigger.content,
            )
        ):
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
        trace_emit_safe(
            self.trace,
            f"task.{kind}",
            task_id=task_id,
            data={
                "title": trigger.title,
                "text": trigger.content,
                "source": trigger.source,
                "sourceInstance": trigger.source_instance,
                "threadId": trigger.thread_id,
                "eventId": trigger.event_id,
                "questionId": trigger.reply_to,
                "receivedAt": received_at,
            },
        )
        if is_reply:
            self.trace_timing.reply(self.store, self.trace, task_id, trigger.reply_to, editing, received_at)
        self.trace_timing.observe(self.store, self.trace, task_id, reason=kind)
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
        blocked = get_block_reason(db, trigger.source_instance, trigger.issue, initial=True)
        if trigger.source == "coding" and trigger.event_id == approval_event(trigger.issue):
            visible = IssueDAO.is_visible_in_inbox(db, trigger.source_instance, trigger.issue)
            if blocked or not visible:
                raise ValueError(blocked or "缺陷已离开当前监听范围，请刷新后查看")
        TaskDAO.create(
            db,
            task_id,
            trigger,
            worker_type_id=worker_type_id,
            worker_type_name=worker_type.name,
            worker_config_id=worker_type.config_id,
            stage="skipped" if blocked else "route",
            status="paused" if blocked else "queued",
            error=blocked,
        )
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
        return f"继续执行以下待办指令：\n{original}\n\n权限澄清：\n{question['text']}\n\n你的答复：\n{trigger.content}"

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
        blocked = get_block_reason(db, row["source_instance"], row["issue"])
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
