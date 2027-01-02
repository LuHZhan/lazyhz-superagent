"""每次运行使用全新的断网容器，主机只解释有界的 JSON 消息。"""

import hashlib
import json
import re
import subprocess
import threading
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from tempfile import TemporaryDirectory

from .docker import DockerExecutor, WorkspaceMount

_FILES = ("__init__.py", "_main.py", "_rpc.py", "device.py", "evidence.py")
_ENTRY = "import sys,runpy;sys.path.insert(0,'/workspace');runpy.run_module('sa_sdk._main',run_name='__main__')"
_MAX_LINE = 65536


def _sdk() -> dict[str, bytes]:
    """只交付固定文件，不把宿主项目或包缓存挂给程序。"""
    root = Path(__file__).resolve().parents[2] / "sa_sdk"
    return {name: (root / name).read_bytes().replace(b"\r\n", b"\n") for name in _FILES}


def sdk_digest() -> str:
    """将容器入口与 SDK 文件纳入审批版本。"""
    return _digest(_sdk())


def _snapshot_path(state_dir: Path, digest: str) -> Path:
    """摘要只作文件名，固定读取执行器专属的快照目录。"""
    if not re.fullmatch("[a-f0-9]{64}", digest):
        raise ValueError("SDK 版本无效")
    return state_dir / "sdk" / (digest + ".snapshot")


def freeze_sdk(state_dir: Path) -> str:
    """保存本轮 SDK。升级 SA 不会改变已经审核的沙箱内运行代码。"""
    files = _sdk()
    digest = _digest(files)
    path = _snapshot_path(state_dir, digest)
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        with TemporaryDirectory(dir=path.parent) as folder:
            temp = Path(folder) / "sdk"
            temp.write_text(json.dumps({name: data.decode() for name, data in files.items()}), encoding="utf8")
            temp.replace(path)
    load_sdk(state_dir, digest)
    return digest


def load_sdk(state_dir: Path, digest: str) -> dict[str, bytes]:
    """只把固定文件交给隔离容器。旧版未存快照时也必须精确匹配已审摘要。"""
    path = _snapshot_path(state_dir, digest)
    if path.is_file():
        if path.stat().st_size > 262144:
            raise ValueError("SDK 快照过大")
        content = json.loads(path.read_bytes())
        if (
            not isinstance(content, dict)
            or set(content) != set(_FILES)
            or not all(isinstance(v, str) for v in content.values())
        ):
            raise ValueError("SDK 快照文件无效")
        files = {name: content[name].encode() for name in _FILES}
    else:
        files = _sdk()
    if _digest(files) != digest:
        raise ValueError("缺少原始 SDK 或快照摘要不匹配，请重新审核")
    return files


def _digest(files: dict[str, bytes]) -> str:
    digest = hashlib.sha256(_ENTRY.encode())
    for name, data in files.items():
        digest.update(name.encode() + hashlib.sha256(data).digest())
    return digest.hexdigest()


def _serve(process: subprocess.Popen[bytes], source: str, handle: Callable[[list[object]], object], end: float) -> str:
    """每次只处理一条消息，拒绝越界帧、提前退出和结束后的操作。"""
    assert process.stdin and process.stdout
    process.stdin.write(json.dumps(source).encode() + b"\n")
    process.stdin.flush()
    log = None
    for _ in range(129):
        raw = process.stdout.readline(_MAX_LINE + 1)
        if not raw:
            break
        if time.monotonic() >= end or len(raw) > _MAX_LINE or log is not None:
            raise ValueError("沙箱响应超时、过长或已经结束")
        event = json.loads(raw.decode("utf8"))
        if not isinstance(event, list) or not event or not isinstance(event[0], str):
            raise ValueError("无效的沙箱请求")
        if event[0] == "log":
            if len(event) != 2 or not isinstance(event[1], str) or len(event[1]) > 4000:
                raise ValueError("沙箱日志无效")
            log, value = event[1], None
        else:
            value = handle(event)
        process.stdin.write(json.dumps(value, ensure_ascii=False, allow_nan=False).encode() + b"\n")
        process.stdin.flush()
    else:
        raise ValueError("沙箱请求次数超过上限")
    if process.wait(timeout=max(0.1, end - time.monotonic())) or log is None:
        raise ValueError("程序异常退出或没有交付结果\n" + (log or ""))
    return log


def execute_python(
    executor: DockerExecutor,
    environment: str,
    image_id: str,
    sdk_id: str,
    source: str,
    handle: Callable[[list[object]], object],
) -> str:
    """仅在已核验的容器内执行程序。无论脚本如何结束都回收其进程和挂载。

    Args:
        executor: 提供只读、非特权、无网络环境的执行器。
        environment: 管理员登记的环境名。
        image_id: 冻结的镜像摘要。
        sdk_id: 冻结的接口版本。
        source: 尚未信任的测试代码。
        handle: 宿主按权限分派单次请求。

    Returns:
        限长调试输出。
    """
    profile = executor.catalog.get(environment)
    files = load_sdk(executor.state_dir, sdk_id)
    if not isinstance(source, str) or not source.strip() or len(source.encode()) > 65536:
        raise ValueError("测试程序须为非空 Python 文本且不超过 64 KiB")
    if executor.image_id(profile.image) != image_id:
        raise ValueError("沙箱镜像或 SDK 已变化，请重新审核")
    key = uuid.uuid4().hex
    with TemporaryDirectory(prefix="sa-sdk-") as folder:
        for name, content in files.items():
            (Path(folder) / name).write_bytes(content)
        try:
            ready = executor.ready(key, environment, [WorkspaceMount("sa_sdk", Path(folder), "read")])
            container = ready["containerId"]
            actual = (
                subprocess.check_output(
                    [executor.docker_bin, "inspect", "--format", "{{.Image}}", container], timeout=10
                )
                .decode()
                .strip()
            )
            if actual != image_id:
                raise ValueError("容器实际镜像与审批不符")
            args = [executor.docker_bin, "exec", "-i", container, profile.python, "-I", "-B", "-u", "-c", _ENTRY]
            with subprocess.Popen(
                args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
            ) as proc:
                seconds = min(profile.timeout_seconds, 120)
                timer = threading.Timer(seconds, proc.kill)
                timer.start()
                try:
                    return _serve(proc, source, handle, time.monotonic() + seconds)
                except (BrokenPipeError, subprocess.TimeoutExpired, RecursionError) as error:
                    raise ValueError("沙箱通信中断或超时") from error
                finally:
                    timer.cancel()
                    if proc.poll() is None:
                        proc.kill()
        finally:
            executor.stop_task(key)
