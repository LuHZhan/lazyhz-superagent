"""各信源共用的任务受理与工单状态同步入口。"""

from ..tasks.materials import LocalImage
from ..tasks.service import TaskService
from .trigger import Trigger


class SourcePipeline:
    def __init__(self, service: TaskService) -> None:
        self.service = service

    def ensure_worker_type_available(self, worker_type_id: str | None) -> None:
        """信源访问远端前预检类型，受理时仍需复核。"""
        self.service.get_worker_types().ensure_available(worker_type_id)

    def accept(self, trigger: Trigger, *, editing: object = None, uploads: list[LocalImage] | None = None) -> str:
        """校验信源事件的基本身份，再交给任务服务在事务中去重和受理。

        Args:
            trigger: 已规范化的指令或回复。
            editing: 浏览器估算的编辑区间。
            uploads: 本地随消息提交的图片。

        Returns:
            新任务或原有任务的 ID。

        Raises:
            ValueError: 来源或正文不完整，或本地回复没有关联任务。
        """
        if not all(
            (
                trigger.source,
                trigger.source_instance,
                trigger.thread_id,
                trigger.event_id,
                trigger.actor_id,
                trigger.content.strip(),
            )
        ):
            raise ValueError("输入缺少来源、事件身份或正文")
        if trigger.source == "localhost" and not trigger.task_id:
            raise ValueError("本地输入必须关联原任务")
        return self.service.accept(trigger, editing=editing, uploads=uploads)

    def observe_issue(self, source_instance: str, issue: str, in_scope: bool, closed: bool) -> None:
        """同步工单的处理范围和关闭状态，由任务服务更新关联任务。

        Args:
            source_instance: 工单所属信源实例。
            issue: 工单编号。
            in_scope: 处理人是否仍在监听范围。
            closed: 工单是否已关闭。
        """
        self.service.sync_issue_status(source_instance, issue, in_scope, closed)
