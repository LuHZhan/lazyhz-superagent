"""Start the local workbench with python -m sa."""

import argparse
import os
import subprocess
import sys
import webbrowser
from pathlib import Path

from .app import Application, codex_settings, state_root
from .sources.coding.token import prompt_project_token
from .web import Workbench


def login() -> int:
    binary, home = codex_settings(os.environ)
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    env = {key: os.environ[key] for key in
           ("PATH", "SystemRoot", "WINDIR", "HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA",
            "TMP", "TEMP", "TMPDIR", "LANG") if key in os.environ}
    env.update(CODEX_HOME=str(home), CODEX_SQLITE_HOME=str(home))
    return subprocess.run([str(binary), "login"], cwd=home, env=env, check=False).returncode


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
