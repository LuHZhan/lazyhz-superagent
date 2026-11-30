"""Local scheduling of routing and Worker turns."""

import threading
from concurrent.futures import ThreadPoolExecutor

from .service import TaskService


class Scheduler:
    def __init__(self, service: TaskService, slots: int = 3):
        if slots < 1:
            raise ValueError("普通执行名额至少为 1")
        self.service = service
        self.slots = slots
        self._wake = threading.Event()
        self._stopping = threading.Event()
        self._pool = ThreadPoolExecutor(max_workers=slots + 1, thread_name_prefix="sa-worker")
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
        running = set()
        while not self._stopping.is_set():
            self._wake.wait()
            self._wake.clear()
            running = {future for future in running if not future.done()}
            while len(running) <= self.slots and not self._stopping.is_set():
                work = self.service.claim(allow_new=len(running) < self.slots)
                if work is None:
                    break
                future = self._pool.submit(self.service.execute, work)
                running.add(future)
                future.add_done_callback(lambda _: self.wake())

    def stop(self) -> None:
        self._stopping.set()
        self.service.route_ready.set()
        self.wake()

    def close(self) -> None:
        self.stop()
        if self._thread.ident is not None:
            self._thread.join()
        if self._router.ident is not None:
            self._router.join()
        self._pool.shutdown(wait=True)
