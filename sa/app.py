"""Assemble the local task service, its backends and its input sources."""

import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from time import monotonic

from .routing.deepseek import DeepSeekRouter
from .routing.demo import DemoRouter
from .sources.coding.source import CodingSource
from .sources.pipeline import SourcePipeline
from .tasks.scheduler import Scheduler
from .tasks.service import TaskService
from .tasks.store import Store
from .workers.codex import CodexWorker
from .workers.demo import DemoWorker


def state_root() -> Path:
    if os.name == "nt":
        return Path(os.environ["LOCALAPPDATA"]) / "LazyHzSuperAgent"
    return Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state")) / "lazyhz-superagent"


def codex_settings(env) -> tuple[Path, Path]:
    binary = Path(env.get("SA_CODEX_BIN") or "")
    if not binary.is_absolute() or not binary.is_file() or (os.name == "nt" and binary.suffix.lower() != ".exe"):
        raise ValueError("SA_CODEX_BIN 需要指向独立安装的 Codex CLI 可执行文件")
    home = Path(env.get("SA_CODEX_HOME") or state_root() / "codex-home").resolve()
    desktop_homes = {(Path.home() / ".codex").resolve()}
    if env.get("CODEX_HOME"):
        desktop_homes.add(Path(env["CODEX_HOME"]).resolve())
    if any(home == path or home.is_relative_to(path) for path in desktop_homes):
        raise ValueError("SA_CODEX_HOME 需要使用 SA 的独立目录")
    return binary, home


class Application:
    def __init__(self, mode: str, directory: Path, env):
        self.mode = mode
        if mode == "demo":
            router, worker = DemoRouter(), DemoWorker()
        elif mode == "live":
            if not env.get("DEEPSEEK_API_KEY") or not env.get("SA_CODEX_BIN"):
                raise ValueError("live 模式需要 DEEPSEEK_API_KEY 和 SA_CODEX_BIN")
            binary, home = codex_settings(env)
            router = DeepSeekRouter(env["DEEPSEEK_API_KEY"], env.get("SA_DEEPSEEK_MODEL") or "deepseek-flash")
            worker = CodexWorker(str(binary), home, directory / "worker")
        else:
            raise ValueError("SA_MODE 可选 demo 或 live")
        self.store = Store(directory)
        try:
            self.service = TaskService(self.store, router, worker)
            self.scheduler = Scheduler(self.service, slots=int(env.get("SA_WORKERS", "3")))
            self.inputs = SourcePipeline(self.service)
            self.source = CodingSource.from_env(env, self.store, self.inputs) if mode == "live" else None
        except BaseException:
            self.store.close()
            raise
        self.worker = worker
        self._stop = threading.Event()
        self._poller = None
        self.last_scan = None
        self.source_error = ""

    def start(self) -> None:
        self.scheduler.start()
        if self.source:
            self._poller = threading.Thread(target=self._poll, name="coding-poll")
            self._poller.start()

    def _poll(self) -> None:
        failures = 0
        while not self._stop.is_set():
            started = monotonic()
            try:
                self.source.poll()
                self.last_scan = datetime.now(timezone.utc).isoformat()
                self.source_error = ""
                failures = 0
            except (ValueError, RuntimeError, OSError) as exc:
                self.source_error = str(exc)
                failures += 1
            finally:
                self.scheduler.wake()
            if failures:
                delay = min(600, 60 * 2 ** min(failures, 4))
            else:
                delay = max(0, 60 - (monotonic() - started))
            self._stop.wait(delay)

    def snapshot(self) -> dict:
        return {"runtime": "python", "mode": self.mode, "source": "CODING" if self.source else "未配置",
                "sourceError": self.source_error, "lastScan": self.last_scan, "tasks": self.store.tasks()}

    def close(self) -> None:
        self._stop.set()
        self.scheduler.stop()
        if self.source:
            self.source.close()
        if self._poller:
            self._poller.join()
        self.worker.close()
        self.scheduler.close()
        self.store.close()
