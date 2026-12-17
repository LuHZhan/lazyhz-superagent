"""Shared ingress for normalized source events."""

from ..tasks.materials import LocalImage
from ..tasks.service import TaskService
from .trigger import Trigger


class SourcePipeline:
    def __init__(self, service: TaskService):
        self.service = service

    def accept(self, trigger: Trigger, *, editing: object = None, uploads: list[LocalImage] | None = None) -> str:
        if not all((trigger.source, trigger.source_instance, trigger.thread_id,
                    trigger.event_id, trigger.actor_id, trigger.content.strip())):
            raise ValueError("输入缺少来源、事件身份或正文")
        if trigger.source == "localhost" and not trigger.task_id:
            raise ValueError("本地输入必须关联原任务")
        return self.service.accept(trigger, editing=editing, uploads=uploads)

    def observe_issue(self, source_instance: str, issue: str, in_scope: bool, closed: bool):
        self.service.sync_issue_status(source_instance, issue, in_scope, closed)
