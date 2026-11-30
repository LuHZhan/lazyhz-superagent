"""Start the local workbench with python -m sa."""

import argparse
import os
import subprocess
import sys
import threading
import webbrowser
from datetime import datetime, timezone
from pathlib import Path
from time import monotonic

from .backends import DeepSeekRouter, DemoRouter, DemoWorker
from .codex_runtime import CodexWorker
from .coding import CodingSource
from .coding_token import prompt_project_token
from .inputs import SourcePipeline
from .service import Scheduler, TaskService
from .store import Store
from .web import Workbench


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


def login() -> int:
    binary, home = codex_settings(os.environ)
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    env = {key: os.environ[key] for key in
           ("PATH", "SystemRoot", "WINDIR", "HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA",
            "TMP", "TEMP", "TMPDIR", "LANG") if key in os.environ}
    env.update(CODEX_HOME=str(home), CODEX_SQLITE_HOME=str(home))
    return subprocess.run([str(binary), "login"], cwd=home, env=env, check=False).returncode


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


def main() -> int:
    parser = argparse.ArgumentParser(description="LazyHz SuperAgent 本地工作台")
    parser.add_argument("--mode", choices=("demo", "live"), default=os.getenv("SA_MODE", "demo"))
    parser.add_argument("--port", type=int, default=os.getenv("SA_PORT", "4310"))
    parser.add_argument("--data-dir", type=Path, default=os.getenv("SA_DATA_DIR"))
    parser.add_argument("--open", action="store_true", help="在浏览器中打开带本人访问凭据的工作台")
    setup = parser.add_mutually_exclusive_group()
    setup.add_argument("--login", action="store_true", help="使用独立 CLI 登录 SA 专用 Codex 目录")
    setup.add_argument("--save-coding-token", action="store_true", help="在当前项目加密保存 CODING 个人访问令牌")
    args = parser.parse_args()
    if not 0 <= args.port <= 65535:
        parser.error("端口需要介于 0 与 65535 之间")
    app = None
    try:
        if args.save_coding_token:
            prompt_project_token(Path.cwd())
            return 0
        if args.login:
            return login()
        directory = (args.data_dir or state_root() / args.mode).resolve()
        app = Application(args.mode, directory, os.environ)
        with Workbench(app, args.port) as server:
            app.start()
            print(f"LazyHz SuperAgent {args.mode} · {server.access_url}", flush=True)
            if args.open:
                webbrowser.open(server.access_url)
            server.serve_forever()
    except KeyboardInterrupt:
        pass
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"启动失败：{exc}", file=sys.stderr)
        return 1
    finally:
        if app:
            app.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
