"""协调任务受理、路由、领取、权限解析、执行和恢复。"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable

from ..db.event_dao import EventDAO
from ..db.issue_dao import IssueDAO
from ..db.store import Store, identifier
from ..db.task_dao import TaskDAO
from ..db.task_views import TaskView, build_task_view, iter_task_views
from ..db.workspace_dao import WorkspaceDAO
from ..observability import TraceSink, trace_emit_safe
from ..repositories import RepositoryCatalog
from ..routing.router import Router
from ..sources.trigger import Trigger
from ..workers.catalog import WorkerTypeCatalog
from ..workers.worker import Workers
from .dispatch import TaskDispatcher
from .execution import TaskExecution
from .intake import TaskIntake
from .materials import LocalImage, TaskMaterials
from .models import Run
from .permission_resolution import PermissionResolution
from .recovery import TaskRecovery
from .rules import check_block_reason
from .trace_timing import TraceTaskTiming
from .workspaces import PREPARE, TaskWorkspaces


class TaskService:
    def __init__(
        self,
        store: Store,
        router: Router,
        workers: Workers,
        repositories: RepositoryCatalog | None = None,
        *,
        trace: TraceSink | None = None,
        get_worker_types: Callable[[], WorkerTypeCatalog] = WorkerTypeCatalog.codex,
    ) -> None:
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
        self.trace_timing = TraceTaskTiming()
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
        self.trace_timing.observe_issue(self.store, self.trace, source_instance, issue)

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
            waiting = self.verification.get_waiting_attempts()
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
            trace_emit_safe(
                self.trace, "permission.decision", task_id=task_id, data={"questionId": question, "decision": decision}
            )
            self.trace_timing.observe(self.store, self.trace, task_id, reason="repository_decision")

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
        intake = TaskIntake(
            self.store, self.materials, self.get_worker_types, self.route_ready, self.trace_timing, self.trace
        )
        return intake.accept(trigger, editing=editing, uploads=uploads)

    def route_next(self) -> bool:
        """按任务原始信源分派最早的待处理输入，澄清回复仍使用原 Router。

        Returns:
            本轮是否处理了待分派的任务。
        """
        dispatcher = TaskDispatcher(
            self.store,
            self.router,
            self.routers_by_source,
            self.get_worker_types,
            self.trace_timing,
            self.trace,
        )
        return dispatcher.route_next()

    def _permission_resolution(self) -> PermissionResolution:
        """使用本次调用的观察器处理权限回合。"""
        return PermissionResolution(self.store, self.workers, self.workspaces, self.trace_timing, self.trace)

    def _recovery(self) -> TaskRecovery:
        """使用当前工作区和 Worker 注册表核对原运行。"""
        return TaskRecovery(self.store, self.workers, self.workspaces, self.route_ready, self.trace_timing, self.trace)

    def retry(self, task_id: str) -> str:
        """仅对明确失败的任务重新排队，路由阶段同时唤醒 Router。

        Args:
            task_id: 请求重试的任务。

        Returns:
            已重新排队的任务 ID。

        Raises:
            ValueError: 任务不存在或上次投递尚未确认失败。
        """
        return self._recovery().retry(task_id)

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
        permission_result = self._permission_resolution().reconcile(task_id)
        if permission_result is not None:
            return permission_result
        return self._recovery().reconcile(task_id)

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
        return self._recovery().retry_interrupted(task_id, expected_turn_id)

    def resolve_permissions(self, run: Run) -> bool:
        """在工作区操作前单独解析用户指令，并处理未确认的投递。

        Args:
            run: 刚领取的任务执行。

        Returns:
            当前执行能否继续使用工作区工具。
        """
        return self._permission_resolution().resolve(run)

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
        self.trace_timing.claimed(
            self.trace,
            task["id"],
            run_id,
            phase="work",
            source_instance=event["source_instance"],
            event_id=event["event_id"],
        )
        self.trace_timing.observe(self.store, self.trace, task["id"], reason="claimed")
        return run

    def execute(self, run: Run) -> None:
        """执行已领取的任务，所有退出分支均观察最终状态。

        Args:
            run: 当前运行，权限变更时会原地刷新其中的工作区信息。
        """
        try:
            if not self.resolve_permissions(run):
                return
            if run.event.source_instance == PREPARE:
                self.workspaces.prepare(run)
                return
            execution = TaskExecution(self.store, self.workers, self.workspaces, self.materials, self.trace)
            execution.execute(run)
        finally:
            # 包括权限提问、工作区准备、暂停与过期结果，不依赖某条成功路径。
            self.trace_timing.observe(self.store, self.trace, run.task["id"], reason="execution_returned")
