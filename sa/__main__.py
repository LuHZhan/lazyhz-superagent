"""通过 python -m sa 启动工作台或执行本地账号命令。"""

import argparse
import json
import os
import subprocess
import sys
import webbrowser
from collections.abc import Mapping
from pathlib import Path

from .app import (
    Application,
    auth_mode,
    codex_settings,
    runtime_settings,
    siwc_auth,
    state_root,
)
from .auth.errors import safe_diagnostic
from .sources.coding.env import project_values
from .sources.coding.token import prompt_project_token
from .web import Workbench


def cli_account(action: str, settings: Mapping[str, str]) -> int:
    """仅在显式启用 CLI 认证时执行账号命令，SIWC 失败时不切换。

    Args:
        action: 登录、退出或查询状态的命令。
        settings: 用于定位独立 CLI 和配置目录的设置。

    Returns:
        CLI 进程的退出码。

    Raises:
        ValueError: CLI 路径或独立配置目录无效。
    """
    binary, home = codex_settings(settings)
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    env = {
        key: os.environ[key]
        for key in (
            "PATH",
            "SystemRoot",
            "WINDIR",
            "HOME",
            "USERPROFILE",
            "APPDATA",
            "LOCALAPPDATA",
            "TMP",
            "TEMP",
            "TMPDIR",
            "LANG",
        )
        if key in os.environ
    }
    env.update(CODEX_HOME=str(home), CODEX_SQLITE_HOME=str(home))
    arguments = ["login", "status"] if action == "status" else [action]
    return subprocess.run([str(binary), *arguments], cwd=home, env=env, check=False).returncode


def account_action(action: str, settings: Mapping[str, str], *, expected_epoch: int | None = None) -> int:
    """通过已配置的认证方式执行账号操作，输出不含令牌的状态。

    Args:
        action: 请求的账号操作。
        settings: 已解析的启动配置。
        expected_epoch: 用户确认恢复额度暂停时看到的授权版本。

    Returns:
        成功时为零，CLI 模式沿用子进程退出码。

    Raises:
        ValueError: 认证模式无效或缺少恢复所需版本。
    """
    if auth_mode(settings) == "cli":
        if action == "resume":
            raise ValueError("限额暂停恢复仅适用于 SA 自有 SIWC 授权")
        return cli_account(action, settings)
    auth = siwc_auth()
    if action == "login":
        print("将打开 OpenAI 官方授权页面。请核对账号，并确认是否授权 LazyHz SuperAgent 使用订阅额度。", flush=True)
        result = auth.login()
    elif action == "logout":
        result = auth.logout()
    elif action == "resume":
        if expected_epoch is None:
            raise ValueError("请先查看 --auth-status，并提供本次确认的 authEpoch")
        result = auth.resume_after_rate_limit(expected_epoch)
    else:
        result = auth.status()
    # 只输出已确认可公开的字段，认证客户端新增字段时不自动透传。
    allowed = (
        "authenticated",
        "planAuthorized",
        "suspended",
        "reason",
        "email",
        "authEpoch",
        "remoteRevocationConfirmed",
    )
    summary = {key: result[key] for key in allowed if key in result}
    # 诊断只输出固定阶段与原因码，拒绝原始响应或未知嵌套字段。
    diagnostic = safe_diagnostic(result.get("diagnostic"))
    if diagnostic:
        summary["diagnostic"] = diagnostic
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if action == "logout" and not result.get("remoteRevocationConfirmed", False):
        print("本地已停止使用凭据。若远端撤销未确认，请在 ChatGPT 设置中断开此应用。", flush=True)
    if action == "resume":
        print("已解除本地限额暂停；未发起请求或重新投递任务。请重启 SA 后先核对原回合。", flush=True)
    return 0


def launch_settings(args: argparse.Namespace, env: Mapping[str, str]) -> tuple[str, int, Path]:
    """按命令行、环境变量和项目默认值的顺序确定启动参数。

    Args:
        args: 已解析的命令行选项。
        env: 当前进程环境。

    Returns:
        运行模式、工作台端口和对应的数据目录。

    Raises:
        ValueError: 模式无效或端口无法转换成整数。
    """
    root = args.project_dir.resolve()
    defaults = project_values({}, root, "SA_MODE", "SA_PORT", "SA_DATA_DIR")
    mode = args.mode or env.get("SA_MODE") or defaults["SA_MODE"] or "demo"
    if mode not in ("demo", "worker", "live"):
        raise ValueError("SA_MODE 可选 demo、worker 或 live")
    # Do not silently open the live task database when switching to demo or worker.
    same_mode = not defaults["SA_MODE"] or mode == defaults["SA_MODE"]
    port = args.port
    if port is None:
        port = int(env.get("SA_PORT") or (same_mode and defaults["SA_PORT"]) or 4310)
    if not 0 <= port <= 65535:
        raise ValueError("端口需要介于 0 与 65535 之间")
    directory = args.data_dir or env.get("SA_DATA_DIR")
    if not directory and same_mode and defaults["SA_DATA_DIR"]:
        directory = root / defaults["SA_DATA_DIR"]
    return mode, port, Path(directory or state_root() / mode).resolve()


def main() -> int:
    """处理账号和令牌命令，或启动本地工作台并在退出时回收资源。

    Returns:
        命令或工作台的退出码。
    """
    parser = argparse.ArgumentParser(description="LazyHz SuperAgent 本地工作台")
    parser.add_argument("--mode", choices=("demo", "worker", "live"))
    parser.add_argument("--port", type=int)
    parser.add_argument("--data-dir", type=Path)
    parser.add_argument(
        "--project-dir",
        type=Path,
        default=Path.cwd(),
        help="读取该目录的 .sa 仓库/环境配置和 .env.local；不改变任务工作目录",
    )
    parser.add_argument("--open", action="store_true", help="在浏览器中打开本地工作台")
    setup = parser.add_mutually_exclusive_group()
    setup.add_argument("--login", action="store_true", help="通过 OpenAI 官方 SIWC 登录并授权订阅额度")
    setup.add_argument("--auth-status", action="store_true", help="查看本地授权状态，不发起模型请求")
    setup.add_argument(
        "--resume-auth-epoch",
        type=int,
        metavar="EPOCH",
        help="本人确认额度可用后，解除指定 authEpoch 的 SIWC 限额暂停；不重发任务",
    )
    setup.add_argument("--logout", action="store_true", help="撤销 SA 授权会话并停止本地使用凭据")
    setup.add_argument("--save-coding-token", action="store_true", help="在当前项目加密保存 CODING 个人访问令牌")
    args = parser.parse_args()
    app = None
    try:
        if args.save_coding_token:
            prompt_project_token(args.project_dir.resolve())
            return 0
        settings = runtime_settings(os.environ, args.project_dir)
        if args.login or args.auth_status or args.logout or args.resume_auth_epoch is not None:
            action = (
                "resume"
                if args.resume_auth_epoch is not None
                else "login"
                if args.login
                else "logout"
                if args.logout
                else "status"
            )
            return account_action(action, settings, expected_epoch=args.resume_auth_epoch)
        mode, port, directory = launch_settings(args, os.environ)
        app = Application(mode, directory, settings, project_root=args.project_dir)
        with Workbench(app, port) as server:
            app.start()
            print(f"LazyHz SuperAgent {mode} · {server.access_url}", flush=True)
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
