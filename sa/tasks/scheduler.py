"""Local scheduling of routing and Worker turns."""

import logging
import threading

from .service import TaskService


class Scheduler:
    def __init__(self, service: TaskService):
        self.service = service
        self._wake = threading.Event()
        self._stopping = threading.Event()
        self._workers: set[threading.Thread] = set()
        self._thread = threading.Thread(target=self._run, name="sa-scheduler", daemon=True)
        self._router = threading.Thread(target=self._run_router, name="sa-router", daemon=True)

    def start(self) -> None:
        self._thread.start()
        self._router.start()
        self.service.route_ready.set()
        self.wake()

    def wake(self) -> None:
        self._wake.set()

    def _run_router(self) -> None:
        while not self._stopping.is_set():
            self.service.route_ready.wait()
            self.service.route_ready.clear()
            while not self._stopping.is_set() and self.service.route_next():
                self.wake()

    def _run(self) -> None:
        while not self._stopping.is_set():
            self._wake.wait()
            self._wake.clear()
            self._workers = {worker for worker in self._workers if worker.is_alive()}
            while not self._stopping.is_set() and self._start_turn():
                pass

    def _start_turn(self) -> bool:
        claimed = threading.Event()
        has_work = False

        def run_turn() -> None:
            nonlocal has_work
            # 线程成功启动后才领取任务，线程资源不足时任务会保留在队列。
            try:
                owner = self.service
                work = None if self._stopping.is_set() else owner.claim(allow_new=True)
                if work is None and not self._stopping.is_set() and getattr(owner, "verification", None):
                    owner = owner.verification
                    work = owner.claim()
                has_work = work is not None
            finally:
                claimed.set()
            if work is not None:
                try:
                    owner.execute(work)
                finally:
                    self.wake()

        worker = threading.Thread(target=run_turn, name="sa-worker")
        try:
            worker.start()
        except RuntimeError:
            logging.getLogger(__name__).warning("无法启动 Worker 线程，将重试领取任务", exc_info=True)
            if not self._stopping.wait(1):
                self.wake()
            return False
        self._workers.add(worker)
        claimed.wait()
        return has_work

    def stop(self) -> None:
        self._stopping.set()
        self.service.workspaces.stop()
        self.service.route_ready.set()
        self.wake()

    def close(self) -> None:
        self.stop()
        if self._thread.ident is not None:
            self._thread.join()
        if self._router.ident is not None:
            self._router.join()
        for worker in self._workers:
            worker.join()
        self._workers.clear()
