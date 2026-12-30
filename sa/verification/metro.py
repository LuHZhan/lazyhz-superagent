"""在离线容器中运行 Expo Metro，仅向宿主回环端口转发该服务。"""

import contextlib
import http.client
import socket
import socketserver
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import asdict
from pathlib import Path

from ..execution.docker import DockerExecutor, WorkspaceMount
from .protocol import DeviceRuntime, check

# 固定入口的容器内转发同时支持 HTTP 与 WebSocket，端口来自 SA 的服务配置。
_RELAY = """
const tcp = require('node:net').connect(Number(process.argv[1]), '127.0.0.1');
tcp.on('error', () => process.exit(1));
tcp.on('close', () => {process.stdin.unpipe(); process.stdin.pause()});
process.stdin.pipe(tcp).pipe(process.stdout);
"""

# 只在容器的临时副本注入本轮标记，依赖来自 Linux 镜像。入口执行完后才发出标记。
_PREPARE = r"""
const fs = require('node:fs'), path = require('node:path');
const [source, marker] = process.argv.slice(1);
const read = file => JSON.parse(fs.readFileSync(file, 'utf8'));
for(const file of ['package.json', 'package-lock.json']) {
  if(JSON.stringify(read(path.join(source,file))) !== JSON.stringify(read('/opt/sa/'+file)))
    throw new Error('SA_DEPENDENCY_MISMATCH');
}
fs.cpSync(source, '/tmp/app', {recursive:true});
process.chdir('/tmp/app');
const entry = fs.realpathSync(read('package.json').main);
if(!entry.startsWith('/tmp/app/') || !/\.[jt]sx?$/.test(entry)) throw new Error('SA_INVALID_ENTRY');
fs.appendFileSync(entry, '\n;globalThis.nativeLoggingHook?.('+JSON.stringify(marker)+',1);\n');
fs.symlinkSync('/opt/sa/node_modules','node_modules','dir');
if(!fs.existsSync('metro.config.js'))
  fs.writeFileSync('metro.config.js',"module.exports = require('expo/metro-config').getDefaultConfig(__dirname);");
fs.appendFileSync('metro.config.js',"\nmodule.exports.watchFolders = [...(module.exports.watchFolders || []), '/opt/sa/node_modules'];\n");
"""


class _Bridge(socketserver.ThreadingTCPServer):
    """单次尝试独占回环监听器，停止尝试时一并关闭长连接。"""

    daemon_threads = True

    def __init__(self, binary: str, container: str, port: int) -> None:
        """限定转发目的地。

        Args:
            binary: SA 使用的 Docker 命令。
            container: 本次容器 ID。
            port: 容器内 Metro 端口。
        """
        super().__init__(("127.0.0.1", 0), _Pipe)
        self.command = [binary, "exec", "-i", container, "node", "-e", _RELAY, str(port)]
        self.pending = set()
        self.lock = threading.Lock()
        self.stopped = False

    def stop(self) -> None:
        """释放监听器和本轮仍在服务的 Docker 客户端。"""
        self.shutdown()
        self.server_close()
        with self.lock:
            self.stopped = True
            for proc in self.pending:
                proc.kill()


class _Pipe(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        """按连接转发字节，不解析、不记录设备请求。"""
        server = self.server
        with server.lock:
            if server.stopped:
                return
            proc = subprocess.Popen(
                server.command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
            )
            server.pending.add(proc)

        def upload() -> None:
            with contextlib.suppress(OSError):
                while data := self.request.recv(65536):
                    proc.stdin.write(data)
                    proc.stdin.flush()
                proc.stdin.close()

        writer = threading.Thread(target=upload, daemon=True)
        writer.start()
        try:
            with contextlib.suppress(OSError):
                while data := proc.stdout.read1(65536):
                    self.request.sendall(data)
        finally:
            with contextlib.suppress(OSError):
                self.request.shutdown(socket.SHUT_RDWR)
            with server.lock:
                server.pending.remove(proc)
            proc.kill()
            proc.wait()
            writer.join()
            proc.stdin.close()
            proc.stdout.close()


def wait_for(probe: Callable[[], bool], check_active: Callable[[], None], message: str, timeout: float = 90) -> None:
    """等待可验证的外部状态，轮询之间检查取消。

    Args:
        probe: 返回实际观测值的只读函数。
        check_active: 中止时抛出异常。
        message: 超时的诊断信息。
        timeout: 最长等待秒数。

    Returns:
        首个有效观测值。

    Raises:
        ValueError: 超时或本次尝试已失效。
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        check_active()
        result = probe()
        if result:
            return result
        time.sleep(0.8)
    raise ValueError(message)


def _ready(port: int) -> bool:
    """确认当前端口返回 Metro 状态。

    Args:
        port: 回环监听端口。

    Returns:
        仅接受 Metro 的就绪响应。
    """
    with contextlib.closing(http.client.HTTPConnection("127.0.0.1", port, timeout=3)) as conn:
        try:
            conn.request("GET", "/status")
            response = conn.getresponse()
            return response.status == 200 and response.read(64).strip() == b"packager-status:running"
        except (OSError, http.client.HTTPException):
            return False


@contextlib.contextmanager
def serve(
    executor: DockerExecutor,
    owner: str,
    runtime: DeviceRuntime,
    source: Path,
    marker: str,
    check_active: Callable[[], None],
) -> Iterator[tuple[str, int]]:
    """启动任务独占的 Metro，外层设备会话按归属回收容器。

    Args:
        executor: 本机 Docker 执行器。
        owner: 本次尝试的容器归属 ID。
        runtime: 已冻结的资源配置。
        source: Git 导出的只读候选代码。
        marker: 受测版本与本轮随机值。
        check_active: 本轮取消检查。

    Yields:
        容器 ID 与宿主回环端口。
    """
    env = runtime["profile"]
    check(asdict(executor.catalog.get(env["id"])) == env, "Metro 环境配置已变更，请重新确认方案")
    ready = executor.ready(owner, env["id"], [WorkspaceMount("app", source, "read")])
    container = ready["containerId"]
    info = executor._inspect(container)
    check(info and info.get("Image") == runtime["image_id"], "Metro 镜像已变化，请重新确认方案")
    result = executor._run(["exec", container, "node", "-e", _PREPARE, "/workspace/app", marker], timeout=90)
    if result.code:
        if "SA_DEPENDENCY_MISMATCH" in result.stderr:
            raise ValueError("受测依赖与 Linux 镜像不匹配，请用当前依赖清单重新准备镜像")
        raise ValueError("无法准备 Metro，请检查 Node、/opt/sa 依赖、入口文件及 tmpfs 容量")
    port = runtime["port"]
    # Expo CLI 的 --offline 与 --localhost 互斥，使用环境变量让离线模式仍可仅监听回环地址。
    # Node 在 Linux 中可能优先绑定 ::1，保持与容器内转发目标 127.0.0.1 一致。
    command = [
        "exec",
        "--detach",
        "--workdir",
        "/tmp/app",
        "--env",
        "CI=1",
        "--env",
        "EXPO_NO_TELEMETRY=1",
        "--env",
        "EXPO_OFFLINE=1",
        "--env",
        f"EXPO_PACKAGER_PROXY_URL=http://127.0.0.1:{port}",
        container,
        "node",
        "--dns-result-order=ipv4first",
        "node_modules/expo/bin/cli",
        "start",
        "--dev-client",
        "--localhost",
        "--port",
        str(port),
        "--max-workers",
        "2",
    ]
    check_active()
    executor._check(executor._run(command), "启动离线 Expo Metro")
    bridge = _Bridge(executor.docker_bin, container, port)
    local = bridge.server_address[1]
    threading.Thread(target=bridge.serve_forever, daemon=True).start()
    try:
        wait_for(lambda: _ready(local), check_active, "Metro 未就绪，请检查镜像内的 Expo 依赖和启动配置")
        yield container, local
    finally:
        bridge.stop()
