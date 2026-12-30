"""ACP Agent 启动的单回合 MCP stdio 入口，只依赖隔离模式下的标准库。"""

import json
import os
import socket
import sys

MAX_REQUEST = 4 * 1024 * 1024
VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")


def _error(code: int, message: str) -> dict[str, object]:
    return {"error": {"code": code, "message": message}}


class _Session:
    """每个 stdio 进程各自协商版本，工具授权和去重由 SA 负责。"""

    def __init__(self) -> None:
        self._port = int(os.environ.pop("SA_MCP_PORT"))
        self._token = os.environ.pop("SA_MCP_TOKEN").encode("ascii")
        self._initialized = False
        self._ready = False

    def _request(self, line: bytes) -> dict[str, object]:
        """每次只转发一条请求。断线时不能猜测执行结果或自动重发。"""
        with socket.create_connection(("127.0.0.1", self._port), timeout=5) as peer:
            peer.settimeout(None)
            peer.sendall(self._token + b"\n" + line)
            with peer.makefile("rb") as source:
                reply = source.readline()
        if not reply:
            raise ConnectionError("本次 MCP 连接已关闭")
        return json.loads(reply)

    def dispatch(self, message: dict[str, object], line: bytes) -> dict[str, object] | None:
        """接收 MCP 请求或通知，仅转发与本次会话有关的方法。"""
        method = message.get("method")
        params = message.get("params", {})
        if message.get("jsonrpc") != "2.0" or not isinstance(method, str):
            return _error(-32600, "无效的 JSON-RPC 请求")
        if "id" not in message:
            if method == "notifications/initialized" and self._initialized:
                self._ready = True
            return None
        if not isinstance(params, dict):
            return _error(-32602, "参数应为对象")
        if method == "ping":
            return {"result": {}}
        if method == "initialize" and not self._initialized:
            version = params.get("protocolVersion")
            if not isinstance(version, str) or not version:
                return _error(-32602, "缺少 MCP 协议版本")
            self._request(line)
            self._initialized = True
            return {
                "result": {
                    "protocolVersion": version if version in VERSIONS else VERSIONS[0],
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": "sa", "version": "1"},
                }
            }
        if not self._ready:
            return _error(-32600, "请先完成 MCP 初始化")
        if method not in ("tools/list", "tools/call"):
            return _error(-32601, "未提供此 MCP 方法")
        return self._request(line)

    def handle(self, line: bytes) -> dict[str, object] | None:
        """为原请求编号构造响应，通知不返回内容。"""
        request_id = None
        try:
            message = json.loads(line.decode("utf-8"))
            if not isinstance(message, dict):
                raise TypeError
            request_id = message.get("id")
            if "id" in message and type(request_id) not in (int, str):
                raise ValueError
            reply = self.dispatch(message, line)
        except (json.JSONDecodeError, UnicodeError):
            reply = _error(-32700, "无法解析 JSON")
        except (ValueError, TypeError, RecursionError):
            request_id = None
            reply = _error(-32600, "无效的 JSON-RPC 请求")
        except OSError:
            reply = _error(-32603, "SA 工具连接已中断，无法核实结果")
        if reply is None:
            return None
        return {"jsonrpc": "2.0", "id": request_id, **reply}


def main() -> None:
    """每行一个 UTF-8 消息，标准输出仅承载协议内容。"""
    session = _Session()
    while line := sys.stdin.buffer.readline(MAX_REQUEST + 1):
        if len(line) > MAX_REQUEST or not line.endswith(b"\n"):
            return
        response = session.handle(line)
        if response is not None:
            sys.stdout.buffer.write(json.dumps(response, allow_nan=False).encode("ascii") + b"\n")
            sys.stdout.buffer.flush()


if __name__ == "__main__":
    main()
