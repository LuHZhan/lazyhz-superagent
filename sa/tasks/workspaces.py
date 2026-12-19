"""Authorize repository requests and schedule durable, task-scoped Git preparation."""

from __future__ import annotations

import json
import sqlite3
from collections import deque
from pathlib import Path
from threading import Condition, Event
from typing import TYPE_CHECKING

from ..db.event_dao import EventDAO
from ..db.store import Store, identifier
from ..db.task_dao import TaskDAO
from ..db.workspace_dao import WorkspaceDAO
from ..repositories import Repository, RepositoryCatalog, Worktree, prepare_worktree
from ..repositories.git import WorktreeLockBusy
from ..sources.trigger import Trigger
from .permissions import TaskPermissions

if TYPE_CHECKING:
    from .service import Run

PREPARE = "sa:prepare"
FEEDBACK = "sa:workspace"


class _PreparationDeferred(Exception):
    """The preparation was paused, requeued on shutdown, or needs authorization."""


def _config_identity(repo: Repository) -> str:
    # Local approvals must not follow a repository ID to another clone or base branch.
    return json.dumps([str(repo.clone_path), repo.remote_url, repo.base_branch], ensure_ascii=False)


class TaskWorkspaces:
    def __init__(self, store: Store, catalog: RepositoryCatalog | None):
        self.store = store
        self.catalog = catalog
        self.source_projects: dict[str, str] = {}
        self.clone_root: Path | None = None
        self.prepare_environment = None
        self.permissions = TaskPermissions(store, self._repositories)
        self._preparation_changed = Condition()
        self._preparations: dict[Path, deque[str]] = {}
        self._stopping = Event()

    def stop(self) -> None:
        self._stopping.set()
        with self._preparation_changed:
            self._preparation_changed.notify_all()

    def _repositories(self, task: sqlite3.Row) -> dict[str, Repository]:
        project = self.source_projects.get(task["source_instance"])
        return self.catalog.for_project(project) if project and self.catalog else {}

    def worker_context(self, row, task: dict, db=None) -> None:
        if db is None:
            with self.store.transaction() as connection:
                self.worker_context(row, task, connection)
            return
        repos = self._repositories(row)
        if repos:
            task["repositoryCatalog"] = [
                {"id": r.id, "description": r.description, "role": r.role, "environment": r.environment} for r in repos.values()
            ]
        task["permissions"] = [{"repositoryId": repo.id, **self.permissions.effects(db, row, repo)}
                               for repo in repos.values()]
        task["permissionsPending"] = self.permissions.pending(db, row)
        task["repositoryRequests"] = [
            {"repositoryId": r["repoId"], "status": r["status"], "reason": r["reason"],
             "access": r["access"], "grantedAccess": r["grantedAccess"]}
            for r in task["repositories"]
        ]

    def instruction_cursor(self, db, task) -> int:
        return self.permissions.head(db, task)

    def _permitted(self, db, task, repo, request) -> bool:
        if self.permissions.pending(db, task):
            return False
        approved = request is not None and request["decision"] == "approve"
        access = request["access"] if request is not None else "write"
        effects = self.permissions.effects(db, task, repo)
        if effects["read"] != "allow":
            return False
        if access == "read":
            return repo.auto_read or repo.auto_repair or approved
        return effects["write"] == "allow" and (repo.auto_repair or approved)

    @staticmethod
    def _enqueue(db, task, source: str, text: str) -> None:
        """将工作区事件加入队列并释放当前运行，保留已有暂停。

        Args:
            db: 当前事务的连接。
            task: 当前任务。
            source: 准备或反馈事件的内部来源。
            text: 待准备的仓库 ID 或面向 Worker 的反馈。
        """
        trigger = Trigger(source, source, identifier(), "task:" + task["id"], task["issue"],
                          task["title"], "sa", text, task_id=task["id"])
        EventDAO.append_ready(db, task["id"], trigger, priority=1, worker_input=text)
        TaskDAO.queue_workspace_input(db, task["id"])

    def _ask(self, db, task, repo_id: str, reason: str) -> None:
        """为仓库申请创建授权问题并让任务等待答复。

        Args:
            db: 当前事务的连接。
            task: 当前任务。
            repo_id: 仓库 ID。
            reason: 申请原因。
        """
        request = WorkspaceDAO.get_request(db, task["id"], repo_id)
        verb = "读取" if request["access"] == "read" else "修改"
        question = self.store.add_message(db, task["id"], "assistant",
            f"需要{verb}仓库 {repo_id}。原因：{reason}。是否允许这张任务{verb}该仓库？")
        WorkspaceDAO.ask_permission(db, task["id"], repo_id, question)
        TaskDAO.apply_run_result(db, task["id"], status="waiting", question_id=question)

    def request(self, db, task_id: str, repo_id: str, reason: str, access: str = "write") -> None:
        """登记仓库申请，按当前授权决定准备工作区或等待答复。

        Args:
            db: 当前事务的连接。
            task_id: 任务 ID。
            repo_id: 仓库 ID。
            reason: 申请原因。
            access: 申请的访问权限。

        Raises:
            ValueError: 申请范围不是 read 或 write。
        """
        if access not in ("read", "write"):
            raise ValueError("仓库权限只能是 read 或 write")
        task = TaskDAO.get_by_id(db, task_id)
        repo = self._repositories(task).get(repo_id)
        if repo is None:
            # Paths are resolved exclusively through the installed catalog.
            question = self.store.add_message(db, task_id, "assistant",
                f"本项目没有登记仓库 {repo_id}。这张任务应使用哪个已登记的仓库？")
            TaskDAO.apply_run_result(db, task_id, status="waiting", question_id=question)
            return
        existing = WorkspaceDAO.get_request(db, task_id, repo_id)
        cursor = self.instruction_cursor(db, task)
        upgrade = existing and existing["status"] == "ready" and existing["access"] == "read" and access == "write"
        renewed = existing and existing["status"] in ("ready", "denied") and cursor > existing["request_cursor"]
        if existing and not (upgrade or renewed):
            if existing["status"] == "pending":
                TaskDAO.resume_waiting(db, task_id, existing["question_id"])
            else:
                # A repeated model request is not a new approval or a new Git job.
                message = f"仓库 {repo_id} 已处理，状态为 {existing['status']}。"
                self.store.add_message(db, task_id, "system", message)
                more = EventDAO.has_ready_events(db, task_id)
                TaskDAO.end_run(db, task_id, status="queued" if more else "completed")
            return
        if existing:
            WorkspaceDAO.renew_request(db, task_id, repo_id, access, reason, cursor)
        else:
            kind = task["workspace_kind"] or ("clone" if self.clone_root else "worktree")
            WorkspaceDAO.create_request(db, task_id, repo_id, reason=reason, config=_config_identity(repo),
                                        access=access, workspace_kind=kind, cursor=cursor)
        current = WorkspaceDAO.get_request(db, task_id, repo_id)
        if self._permitted(db, task, repo, current):
            self._enqueue(db, task, PREPARE, repo_id)
        else:
            self._ask(db, task, repo_id, reason)

    def decide(self, db, task_id: str, question: str, decision: str) -> None:
        """处理仓库授权答复，重复提交相同决定不重复调度。

        Args:
            db: 当前事务的连接。
            task_id: 任务 ID。
            question: 仓库申请关联的问题 ID。
            decision: 用户选择的 approve 或 deny。

        Raises:
            ValueError: 答复无效、问题已变更或仓库配置不匹配。
        """
        if decision not in ("approve", "deny"):
            raise ValueError("请选择允许或拒绝")
        request = WorkspaceDAO.get_question_request(db, task_id, question)
        if not request:
            raise ValueError("找不到这张任务的仓库授权问题")
        if request["decision"] == decision:
            return
        task = TaskDAO.get_by_id(db, task_id)
        if request["status"] != "pending" or task["question_id"] != question:
            raise ValueError("该仓库请求已处理或问题已变更")
        repo_id = request["repo_id"]
        repo = self._repositories(task).get(repo_id)
        if repo is None or request["config"] != _config_identity(repo):
            raise ValueError("仓库配置已改变，不能将原申请批准到新的仓库配置")
        approved = decision == "approve"
        verb = "读取" if request["access"] == "read" else "修改"
        message = ("允许" if approved else "拒绝") + f"这张任务{verb}仓库 {repo_id}"
        self.store.add_message(db, task_id, "user", message)
        cursor = EventDAO.get_task_cursor(db, task_id)
        WorkspaceDAO.record_decision(db, task_id, repo_id, decision, cursor, "preparing" if approved else "denied")
        self.permissions.decide(db, task, repo, request["access"], approved)
        self._enqueue(db, task, PREPARE if approved else FEEDBACK, repo_id if approved else message)

    def _active_preparation(self, db: sqlite3.Connection, run: Run) -> sqlite3.Row | None:
        """核对准备任务的运行占用，暂停或停止时退回事件。

        Args:
            db: 当前事务的连接。
            run: 工作区准备任务。

        Returns:
            仍可准备的任务记录，本次运行已失效或应停止时为 None。
        """
        task = TaskDAO.get_by_id(db, run.task["id"])
        if task is None or task["run_id"] != run.id:
            return None
        if task["status"] == "running" and not self._stopping.is_set():
            return task
        EventDAO.set_run_state(db, task["id"], run.id, "ready")
        TaskDAO.defer_preparation(db, task["id"])
        return None

    def _queued_worktree(self, run: Run, repo: Repository, issue: str) -> Worktree:
        """按本地仓库排队创建 worktree，获得文件锁后再次核对授权。

        Args:
            run: 工作区准备任务。
            repo: 已登记的仓库配置。
            issue: 工单编号。

        Returns:
            该任务的工作区。

        Raises:
            _PreparationDeferred: 任务暂停、停止或需要重新授权。
        """
        task_id, repo_id = run.task["id"], repo.id
        clone = repo.clone_path.resolve()
        changed = self._preparation_changed

        def start_git() -> None:
            # The task or its authorization may have changed while waiting for the file lock.
            with self.store.transaction() as db:
                task = self._active_preparation(db, run)
                if task is not None:
                    request = WorkspaceDAO.get_request(db, task_id, repo_id)
                    if self._permitted(db, task, repo, request):
                        WorkspaceDAO.set_preparation_status(db, task_id, repo_id, "preparing")
                        return
                    EventDAO.set_run_state(db, task_id, run.id, "done")
                    self._ask(db, task, repo_id, request["reason"])
            raise _PreparationDeferred

        with changed:
            queue = self._preparations.setdefault(clone, deque())
            queue.append(run.id)
        try:
            waiting = False
            while True:
                with changed:
                    first = queue[0] == run.id
                if first and not self._stopping.is_set():
                    try:
                        return prepare_worktree(repo, task_id, issue, on_locked=start_git)
                    except WorktreeLockBusy:
                        # Another SA process can hold the OS lock. Retry without holding a DB transaction.
                        pass
                with self.store.transaction() as db:
                    if self._active_preparation(db, run) is None:
                        break
                    if not waiting:
                        WorkspaceDAO.set_preparation_status(db, task_id, repo_id, "waiting_workspace")
                        waiting = True
                with changed:
                    if not self._stopping.is_set() and (first or queue[0] != run.id):
                        changed.wait(timeout=1)
            raise _PreparationDeferred
        finally:
            with changed:
                queue.remove(run.id)
                if not queue:
                    del self._preparations[clone]
                changed.notify_all()

    def prepare(self, run: Run) -> None:
        """在事务外准备 Git 工作区，再记录授权结果或可重试的失败。

        Args:
            run: 工作区准备任务。
        """
        task_id, repo_id = run.task["id"], run.text
        with self.store.transaction() as db:
            task = self._active_preparation(db, run)
            if task is None:
                return
            request = WorkspaceDAO.get_request(db, task_id, repo_id)
            repo = self._repositories(task).get(repo_id)
            valid = repo and request and _config_identity(repo) == request["config"]
            if valid and not self._permitted(db, task, repo, request):
                EventDAO.set_run_state(db, task_id, run.id, "done")
                self._ask(db, task, repo_id, request["reason"])
                return
            WorkspaceDAO.set_preparation_status(db, task_id, repo_id, "preparing")
        # Git may fetch a remote; never hold the task database lock across that operation.
        try:
            if not valid:
                raise ValueError("仓库配置缺失或与受理时不同，请核对原 clone、远端和开发分支")
            if request["workspace_kind"] == "clone":
                from ..repositories.clones import prepare_clone
                if self.clone_root is None:
                    raise ValueError("原任务使用独立 clone，需要启用工作区执行配置后恢复")
                workspace = prepare_clone(repo, task_id, task["issue"], self.clone_root)
            else:
                workspace = self._queued_worktree(run, repo, task["issue"])
            if self.prepare_environment and (request["workspace_kind"] == "clone" or task["workspace_kind"] == "worktree"):
                self.prepare_environment(task_id, run.id, repo, workspace, request["access"])
        except _PreparationDeferred:
            return
        except (ValueError, OSError, RuntimeError) as exc:
            with self.store.transaction() as db:
                WorkspaceDAO.set_preparation_status(db, task_id, repo_id, "failed", str(exc))
                EventDAO.set_run_state(db, task_id, run.id, "ready")
                TaskDAO.fail_preparation(db, task_id, run.id, str(exc))
            return
        with self.store.transaction() as db:
            task = TaskDAO.get_by_id(db, task_id)
            WorkspaceDAO.finish_preparation(db, task_id, repo_id, workspace.branch, workspace.base_sha,
                                            str(workspace.path))
            EventDAO.set_run_state(db, task_id, run.id, "done")
            self._enqueue(db, task, FEEDBACK,
                          f"仓库 {repo_id} 的工作区已准备，已批准 {request['access']} 权限。基线 {workspace.base_sha}。")
