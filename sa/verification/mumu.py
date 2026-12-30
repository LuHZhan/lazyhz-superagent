"""由 SA 控制 MuMu 生命周期。VaC 与自定义 Agent 按各自权限使用设备。"""

from __future__ import annotations

import json
import logging
import re
import secrets
import shutil
import subprocess
import tomllib
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING, TypedDict
from urllib.parse import quote

from ..errors import BackendError
from ..repositories.git import _git
from . import metro
from .protocol import DeviceConfig, DeviceRuntime, PlanStep, check
from .tools import Device

if TYPE_CHECKING:
    from ..execution.docker import DockerExecutor
    from .workspace import Candidate


class _Forwarding(TypedDict):
    """恢复时只清理由本次会话登记的端口对。"""

    serial: str
    adb_port: int
    port: int
    local: int


class DeviceReceipt(_Forwarding):
    """交给验证节点记录的设备会话依据。"""

    pid: str
    commit_id: str
    package: str
    device: str
    app_restarted: bool
    recovered_sessions: int
    service: str
    image_id: str
    container: str


logger = logging.getLogger(__name__)


def _port(value: object) -> int:
    """校验端口范围。

    Args:
        value: TOML 或 MuMu 返回的端口。

    Returns:
        可用的 TCP 端口号。
    """
    check(type(value) is int and 1 <= value <= 65535, "设备或服务端口无效")
    return value


def resolve_resources(root: Path, step: PlanStep) -> DeviceConfig:
    """仅从本机配置解析服务和设备，禁止节点指定宿主命令。

    Args:
        root: SA 配置目录。
        step: 已绑定设备的仓库节点。

    Returns:
        服务和设备运行参数。

    Raises:
        ValueError: 引用缺失、包名冲突或配置超出授权。
    """
    check(
        re.fullmatch(r"[a-zA-Z]\w*(?:\.[a-zA-Z]\w*)+", step["package"], re.ASCII)
        and ("vac" not in step or step["package"] == step["vac"]["package"]),
        "请核对 Android 包名，已选 Skill 的包名必须与 VaC 一致",
    )
    check(re.fullmatch(r"[a-zA-Z][a-zA-Z0-9+.-]*", step["scheme"]), "Dev Client Scheme 无效")
    path = root / "environments.toml"
    check(path.is_file(), "请在 .sa/environments.toml 中配置 Metro 和 MuMu")
    data = tomllib.loads(path.read_text(encoding="utf-8-sig"))
    service = data.get("services", {}).get(step["service"])
    device = data.get("devices", {}).get(step["device"])
    check(
        not isinstance(service, dict) or service.get("enabled", True) is True,
        f"Metro 服务 {step['service']} 已停用，请更换服务或重新启用",
    )
    check(
        not isinstance(device, dict) or device.get("enabled", True) is True,
        f"MuMu 设备 {step['device']} 已停用，请更换设备或重新启用",
    )
    check(
        isinstance(service, dict)
        and service.get("driver") == "expo_metro"
        and isinstance(service.get("environment"), str)
        and service.get("publish_host") == "127.0.0.1"
        and service.get("allow_outbound") is False,
        f"请配置仅本机访问、禁止出站的 Metro 服务 {step['service']}",
    )
    check(
        isinstance(device, dict)
        and device.get("type") == "android_mumu"
        and type(device.get("vm_index")) is int
        and device["vm_index"] >= 0
        and isinstance(device.get("root"), str)
        and Path(device["root"]).is_absolute(),
        f"请配置 MuMu 设备 {step['device']} 的实例号与安装目录",
    )
    manager = Path(device["root"]) / "nx_main" / "MuMuManager.exe"
    check(manager.is_file() and shutil.which("adb"), "请检查 MuMu 安装目录和系统 PATH 中的 adb")
    native = device.get("native_commit")
    digest = device.get("apk_sha256")
    if native is not None or digest is not None:
        check(
            isinstance(native, str)
            and re.fullmatch("[0-9a-f]{40}", native)
            and isinstance(digest, str)
            and re.fullmatch("[0-9a-f]{64}", digest),
            "已安装 APK 需同时登记 native_commit 和 apk_sha256",
        )
    return {
        "manager": str(manager),
        "index": device["vm_index"],
        "adb_port": _port(device.get("adb_server_port")),
        "port": _port(service.get("container_port")),
        "environment": service["environment"],
        "native_commit": native,
        "apk_sha256": digest,
    }


def freeze(root: Path, step: PlanStep, executor: DockerExecutor) -> DeviceRuntime:
    """在启动前固定设备授权、执行环境及本地镜像。

    Args:
        root: 本机 SA 配置目录。
        step: 已确认的节点。
        executor: 本机 Docker 执行器。

    Returns:
        仅供 SA 保存并复核的运行参数。
    """
    runtime = resolve_resources(root, step)
    profile = executor.catalog.get(runtime["environment"])
    return dict(runtime, profile=asdict(profile), image_id=executor.image_id(profile.image))


def check_access(root: Path, step: PlanStep) -> None:
    """设备操作前重新核对本机授权。

    Args:
        root: 本机 SA 配置目录。
        step: 本次尝试的节点。

    Raises:
        ValueError: 已撤销或更改设备配置。
    """
    current = resolve_resources(root, step)
    check(all(step["runtime"][key] == value for key, value in current.items()), "MuMu 或 Metro 配置已变化")


def _run(command: list[str]) -> str:
    """执行固定的本地设备命令，不回显可能含隐私的设备输出。

    Args:
        command: SA 构造的参数列表。

    Returns:
        去掉首尾空白的响应。

    Raises:
        ValueError: 命令超时或设备不可用。
    """
    try:
        return subprocess.run(
            command, capture_output=True, check=True, timeout=20, encoding="utf-8", errors="replace"
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        raise ValueError(f"{Path(command[0]).name} 操作失败，请检查 MuMu 实例和 ADB 连接") from None


def _connect(runtime: DeviceRuntime, check_active: Callable[[], None]) -> Device:
    """仅按登记的实例号启动或复用 MuMu，并读取其本机端口。

    Args:
        runtime: 冻结的设备配置。
        check_active: 取消检查。

    Returns:
        指定实例和 ADB 服务绑定的设备。
    """
    manager, index = runtime["manager"], str(runtime["index"])

    def info() -> dict[str, object]:
        row = json.loads(_run([manager, "info", "-v", index]))
        check(str(row.get("index")) == index and not row.get("error_code"), "MuMu 实例查询失败")
        return row

    def ready() -> object:
        row = info()
        return row.get("is_android_started") and row.get("adb_port")

    check_active()
    if not info().get("is_process_started"):
        _run([manager, "control", "-v", index, "launch"])
    port = metro.wait_for(ready, check_active, "MuMu 未就绪，请检查实例和 ADB 调试设置")
    device = Device(f"127.0.0.1:{_port(int(port))}", runtime["adb_port"])
    _run([*device.adb, "connect", device.serial])
    check(_adb(device, "get-state") == "device", "无法连接指定 MuMu 实例")
    return device


def _adb(device: Device, *args: str) -> str:
    """向唯一序列号发令。

    Args:
        device: 当前独占设备。
        *args: SA 内置命令。

    Returns:
        对应设备的响应。
    """
    return _run([*device.adb, "-s", device.serial, *args])


def _verify_native(repo: Candidate, commit: str, runtime: DeviceRuntime) -> None:
    """核对受测代码相对已安装原生基线的变更。

    Args:
        repo: 候选仓库。
        commit: 实际受测提交。
        runtime: 已登记的 APK 来源。

    Raises:
        ValueError: 发现原生或依赖变化，需人工提供兼容 APK。
    """
    paths = ("android", "modules", "plugins", "app.json", "app.config.*", "package.json", "package-lock.json")
    changes = _git(repo.path, "diff", "--name-only", runtime["native_commit"] or repo.base, commit, "--", *paths)
    check(not changes, "原生配置或依赖已变化，请手工安装匹配的 Dev Client 并登记 native_commit 和 apk_sha256")


def _check_client(device: Device, package: str, version: str, runtime: DeviceRuntime) -> None:
    """核对预装客户端，原生版本更新后同时比对安装包摘要。

    Args:
        device: 独占设备。
        package: Android 应用 ID。
        version: 应用声明的版本。
        runtime: 冻结的设备授权。

    Raises:
        ValueError: 未安装匹配的客户端。
    """
    details = _adb(device, "shell", "dumpsys", "package", package)
    check(version and f"versionName={version}" in details.split(), "请预装与受测应用版本一致的 Android Dev Client")
    if runtime["apk_sha256"]:
        paths = _adb(device, "shell", "pm", "path", package).splitlines()
        check(len(paths) == 1 and re.fullmatch(r"package:/[a-zA-Z0-9~_.+=/-]+\.apk", paths[0]), "无法核对预装 APK")
        actual = _adb(device, "shell", "sha256sum", paths[0][8:]).partition(" ")[0]
        check(actual == runtime["apk_sha256"], "预装 APK 与登记摘要不符，请核对设备与安装包")


def _foreground(device: Device, package: str) -> str | None:
    """读取当前前台应用的主进程号。

    Args:
        device: 独占设备。
        package: 受测包名。

    Returns:
        前台主进程号，尚未进入目标应用时返回空值。
    """
    activities = _adb(device, "shell", "dumpsys", "activity", "activities")
    if re.search(r"(?:mResumedActivity|topResumedActivity)[^\n]*\s" + re.escape(package) + "/", activities):
        pid = _adb(device, "shell", "pidof", package)
        if pid.isdecimal():
            return pid
    return None


def _load(device: Device, step: PlanStep, marker: str, check_active: Callable[[], None]) -> str:
    """仅重启当前用户的目标应用，保留应用数据，并核对本次运行标记。

    Args:
        device: 独占设备。
        step: 已冻结的方案。
        marker: 本次尝试的提交与随机值。
        check_active: 取消检查。

    Returns:
        回传标记的前台应用进程号。
    """
    package = step["package"]
    url = quote(f"http://127.0.0.1:{step['runtime']['port']}", safe="")
    link = f"{step['scheme']}://expo-development-client/?url={url}"
    check_active()
    # -S 在启动前停止目标应用。-p 限定包名，--user current 限定当前用户。
    try:
        result = _adb(
            device,
            "shell",
            "am",
            "start",
            "-S",
            "-W",
            "--user",
            "current",
            "-a",
            "android.intent.action.VIEW",
            "-d",
            link,
            "-p",
            package,
        )
    except ValueError as error:
        raise ValueError(f"重启目标应用失败，{error}") from error
    check("Error" not in result and "Exception" not in result, "重启目标应用失败，请核对 Dev Client 包名和 Scheme")

    def proof() -> str | None:
        pid = _foreground(device, package)
        if pid:
            logs = _adb(device, "logcat", "--pid=" + pid, "-d", "-t", "500", "-v", "raw", "ReactNativeJS:I", "*:S")
            if marker in logs.splitlines():
                return pid
        return None

    return metro.wait_for(
        proof, check_active, "未收到本次受测 commit 的运行标记，请检查 Dev Client、Metro 与设备日志", 150
    )


def _release(executor: DockerExecutor, path: Path, record: _Forwarding | None = None) -> None:
    """仅移除仍与本次登记完全一致的转发和容器。

    Args:
        executor: 本机执行器。
        path: 本次设备占用记录。
        record: 已经核对归属的记录。
    """
    if record is None:
        record = json.loads(path.read_text(encoding="utf8"))
    try:
        if "serial" in record:
            device = Device(record["serial"], _port(record["adb_port"]))
            remote = f"tcp:{_port(record['port'])}"
            pair = [remote, f"tcp:{_port(record['local'])}"]
            mappings = _adb(device, "reverse", "--list").splitlines()
            if any(row.split()[-2:] == pair for row in mappings):
                _adb(device, "reverse", "--remove", remote)
    finally:
        executor.stop_task("metro-" + path.stem)
    path.unlink()


def recover(executor: DockerExecutor) -> None:
    """在 SA 启动恢复后清理中断尝试，失败记录留给下次恢复。

    Args:
        executor: 本机 Docker 执行器。
    """
    for path in (executor.state_dir / "metro").glob("*.json"):
        try:
            _release(executor, path)
        except (BackendError, OSError, ValueError):
            logger.warning("未能释放上次 MuMu 转发或容器，保留占用记录 %s", path.stem)


def _recover_device(executor: DockerExecutor, device: Device, runtime: DeviceRuntime) -> int:
    """持有实例锁并重新连接后，重试启动时因设备离线而未完成的回收。

    Args:
        executor: 本机 Docker 执行器。
        device: 当前独占的设备。
        runtime: 已核对的设备配置。

    Returns:
        本轮回收的残留会话数。

    Raises:
        ValueError: 归属明确的残留会话未能释放。
    """
    count = 0
    for path in (executor.state_dir / "metro").glob("*.json"):
        try:
            record = json.loads(path.read_text(encoding="utf8"))
        except (FileNotFoundError, json.JSONDecodeError):
            # 其他实例可能刚释放或尚未写完记录，不能据此移除转发。
            continue
        if record.get("serial") != device.serial or record.get("adb_port") != runtime["adb_port"]:
            continue
        try:
            _release(executor, path, record)
        except (BackendError, OSError, ValueError) as error:
            raise ValueError(f"清理上轮 MuMu 会话失败，{error}") from error
        count += 1
    return count


def _start_forwarding(device: Device, path: Path, record: _Forwarding) -> None:
    """先登记本轮端口对再发起 ADB 转发，避免进程中断后无法回收。

    Args:
        device: 已确认连接的设备。
        path: 此次尝试的持久化记录路径。
        record: 本轮服务端口和设备地址。

    Raises:
        ValueError: 设备端口已占用或无法建立连接。
    """
    remote = f"tcp:{record['port']}"
    existing = _adb(device, "reverse", "--list").splitlines()
    check(not any(row.split()[-2:-1] == [remote] for row in existing), "设备端口已有转发，不覆盖原有连接")
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(record), encoding="utf8")
    temp.replace(path)
    try:
        _adb(device, "reverse", "--no-rebind", remote, f"tcp:{record['local']}")
    except ValueError:
        raise ValueError("无法建立本轮 ADB 转发，请检查设备连接及端口占用，已有转发不会被覆盖") from None


@contextmanager
def session(
    executor: DockerExecutor,
    step: PlanStep,
    attempt: str,
    repo: Candidate,
    commit: str,
    directory: str,
    check_active: Callable[[], None],
) -> Iterator[tuple[Device, DeviceReceipt]]:
    """在独占锁内启动 Metro 和设备，确认版本后才开放设备工具。

    Args:
        executor: 本机 Docker 执行器。
        step: 已冻结的 VaC 测试节点。
        attempt: 当前尝试 ID。
        repo: 同组工作区。
        commit: 包含新增测试文件的实际版本。
        directory: 本轮临时目录。
        check_active: 取消和授权检查。

    Yields:
        绑定设备和版本核验回执。
    """
    runtime = step["runtime"]
    _verify_native(repo, commit, runtime)
    source = Path(directory) / "metro"
    repo.export(source)
    check(repo.head() == commit, "导出期间受测版本已变化")
    check((source / "app.json").is_file(), "未找到 Expo app.json，请核对受测仓库")
    app = json.loads((source / "app.json").read_text(encoding="utf-8-sig"))["expo"]
    check(app["android"]["package"] == step["package"], "受测仓库与 VaC 测试的包名不一致")
    marker = f"SA_METRO:{commit}:{secrets.token_hex(16)}"
    path = executor.state_dir / "metro" / f"{attempt}.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text("{}", encoding="utf8")
    try:
        with metro.serve(executor, "metro-" + attempt, runtime, source, marker, check_active) as (container, local):
            device = _connect(runtime, check_active)
            _check_client(device, step["package"], app["version"], runtime)
            check_active()
            recovered = _recover_device(executor, device, runtime)
            record: _Forwarding = {
                "serial": device.serial,
                "adb_port": runtime["adb_port"],
                "port": runtime["port"],
                "local": local,
            }
            check_active()
            _start_forwarding(device, path, record)
            pid = _load(device, step, marker, check_active)
            check_active()

            def verify() -> None:
                """每次使用设备前确认目标进程未切换。"""
                check_active()
                check(_foreground(device, step["package"]) == pid, "受测应用已退出或重启，需重新核对版本")

            device.verify = verify
            yield (
                device,
                dict(
                    record,
                    pid=pid,
                    commit_id=commit,
                    package=step["package"],
                    device=step["device"],
                    app_restarted=True,
                    recovered_sessions=recovered,
                    service=step["service"],
                    image_id=runtime["image_id"],
                    container=container,
                ),
            )
            verify()
    finally:
        _release(executor, path)
