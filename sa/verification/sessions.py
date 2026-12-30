"""隔离验证 Worker，管理设备排队、尝试写入与取消的互斥关系。"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from sqlite3 import Connection, Row

from ..db import verification_dao as dbs
from ..db.store import Store, identifier
from ..workers.runtime import WorkerInput
from ..workers.tools import WorkerTools
from ..workers.worker import Worker, Workers
from .protocol import (
    PlanStep,
    check,
)


def get_bound_attempt(db: Connection, task_id: str, attempt: str, status: str) -> tuple[Row, Row]:
    """在读写结果前核对当前运行和尝试仍然有效。

    Args:
        db: 当前事务。
        task_id: 受测任务。
        attempt: 尝试 ID。
        status: 当前操作要求的尝试状态。

    Returns:
        运行与尝试两条记录。

    Raises:
        ValueError: 已取消、被后续尝试取代或状态已变化。
    """
    run = dbs.get_latest_run(db, task_id)
    step = dbs.get_latest_attempt(db, run["id"]) if run else None
    check(
        step and step["id"] == attempt and step["status"] == status and run["status"] == "running",
        "本次验证已结束或尝试已失效",
    )
    return run, step


class VerificationSessions:
    """按尝试登记活动 Worker，共享设备互斥锁和写入锁。"""

    def __init__(self, store: Store, parent: Workers) -> None:
        """创建进程内的会话登记表。

        Args:
            store: 核对当前尝试和 Worker 配置的存储。
            parent: 提供运行时工厂和当前绑定检查的 Worker 注册表。
        """
        self.store = store
        self.parent = parent
        self.guard = threading.Lock()
        self.active: dict[str, Workers] = {}
        self.writes: dict[str, threading.Lock] = {}
        self.closed = False
        self.instances: dict[tuple[str, int], threading.Lock] = {}
        self.waiting: set[str] = set()

    def get_busy_instances(self) -> set[tuple[str, int]]:
        """读取此时已取得设备锁的实例，不将等待者计为占用者。

        Returns:
            执行端使用的管理程序路径与实例编号组合。
        """
        with self.guard:
            return {key for key, gate in self.instances.items() if gate.locked()}

    def get_waiting_attempts(self) -> set[str]:
        """返回设备等待队列的快照，调用方无需持锁读取任务视图。"""
        with self.guard:
            return self.waiting.copy()

    @contextmanager
    def worker(
        self,
        task_id: str,
        attempt: str,
        prompt: str,
        tools: WorkerTools | None = None,
    ) -> Iterator[tuple[Worker, WorkerInput]]:
        """每次创建独立的身份及 Runtime，退出时关闭会话并释放占用。

        Args:
            task_id: 验证所属任务。
            attempt: 正在处理的尝试，供取消和记录会话使用。
            prompt: 当前角色的指令。
            tools: 该角色可用的工具，不传时禁止调用工具。

        Yields:
            新建的 Worker 以及与其身份匹配的任务上下文。
        """
        with self.store.transaction() as db:
            owner = dbs.get_task_row(db, task_id)
            type_id, config_id = owner["worker_type_id"], owner["worker_config_id"]
        parent = self.parent
        registry = Workers(parent.factory, tools, ensure_active=parent.ensure_active)
        with self.guard:
            check(not self.closed, "后台已停止")
            self.active[attempt] = registry
        try:
            task: WorkerInput = {
                "id": task_id,
                "workerId": identifier(),
                "assignmentId": attempt,
                "runId": attempt,
                "workerTypeId": type_id,
                "workerConfigId": config_id,
                "issue": task_id,
                "title": "任务验证",
                "verificationPrompt": prompt,
            }
            yield registry.get(task), task
        finally:
            with self.guard:
                self.active.pop(attempt, None)
            registry.close()

    def record_turn(self, task: WorkerInput, session: str, turn: str | None) -> None:
        """记录本回合的会话位置并更新传入任务的 threadId。

        Args:
            task: 当前会话的专属任务上下文。
            session: 模型会话 ID。
            turn: 本轮执行 ID。
        """
        task["threadId"] = session
        attempt = task["assignmentId"]
        with self.store.transaction() as db:
            get_bound_attempt(db, task["id"], attempt, "running")
            dbs.record_session(db, attempt, session, turn)

    def reviewer(self, author: WorkerInput, prompt: str) -> tuple[Worker, WorkerInput]:
        """为同一验证尝试申请独立的 Reviewer，共用中止与资源清理机制。

        Args:
            author: 尚未启动编写回合的 Worker 输入。
            prompt: 本次尝试冻结的审查指令。

        Returns:
            新的 Worker 及隔离的会话输入，继承宿主选择的 Worker 类型和配置。
        """
        reviewer: WorkerInput = {
            **author,
            "workerId": identifier(),
            "vacRole": "reviewer",
            "verificationPrompt": prompt,
        }
        with self.guard:
            registry = self.active.get(author["assignmentId"])
            check(registry and not self.closed, "验证会话已关闭")
            return registry.get(reviewer), reviewer

    @contextmanager
    def reserve_device(self, job: dbs.VerificationJob, config: PlanStep) -> Iterator[None]:
        """按实例互斥，等待期间仍能响应任务中止。

        Args:
            job: 已领取的尝试。
            config: 冻结的节点参数。

        Yields:
            设备独占时间段，非设备节点直接继续。
        """
        runtime = config.get("runtime")
        if not runtime:
            yield
            return
        key = (runtime["manager"].casefold(), runtime["index"])
        with self.guard:
            gate = self.instances.setdefault(key, threading.Lock())
            self.waiting.add(job["id"])
        try:
            while not gate.acquire(timeout=0.5):
                check(not self.closed, "验证服务已关闭")
                with self.store.transaction() as db:
                    get_bound_attempt(db, job["task_id"], job["id"], "running")
        finally:
            with self.guard:
                self.waiting.discard(job["id"])
        try:
            yield
        finally:
            gate.release()

    @contextmanager
    def register_writer(self, attempt: str) -> Iterator[threading.Lock]:
        """登记本次写入使用的锁，让取消操作可以等候已开始的写入。

        Args:
            attempt: 运行中的尝试 ID。

        Yields:
            供工具在实际写入时获取的锁。
        """
        with self.guard:
            lock = self.writes.setdefault(attempt, threading.Lock())
        try:
            yield lock
        finally:
            with self.guard:
                self.writes.pop(attempt, None)

    @contextmanager
    def wait_for_writes(self, attempt: str) -> Iterator[None]:
        """等待当前尝试的写入完成，再进入取消事务。

        Args:
            attempt: 将要取消的尝试。

        Yields:
            不与工具写入并发的取消范围。
        """
        with self.guard:
            lock = self.writes.get(attempt)
        with lock or nullcontext():
            yield

    def stop_worker(self, attempt: str) -> bool:
        """在登记锁之外中止当前 Worker。

        Args:
            attempt: 待中止的尝试。

        Returns:
            存在活动 Worker 且需要停止相应工作区时为 True。
        """
        with self.guard:
            active = self.active.get(attempt)
        if active is None:
            return False
        active.close()
        return True

    def close(self) -> None:
        """停止验证调度并释放活动节点。"""
        with self.guard:
            self.closed = True
            active = list(self.active.values())
        for registry in active:
            registry.close()
