"""用独立进程模拟 ACP Agent。只访问临时会话目录和 SA 明确提供的 MCP 服务。"""

import json
import os
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO, TypedDict
from uuid import uuid4


class Server(TypedDict):
    name: str
    command: str
    args: list[str]
    env: list[dict[str, str]]


def send(stream: BinaryIO, **message: object) -> None:
    stream.write(json.dumps({"jsonrpc": "2.0", **message}).encode() + b"\n")
    stream.flush()


class MCP:
    """通过真实 stdio 连接 SA，为不同回合故意重复使用相同的请求 ID。"""

    def __init__(self, reader: BinaryIO, writer: BinaryIO) -> None:
        self.reader = reader
        self.writer = writer
        self.request(
            1,
            "initialize",
            {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "integration-test", "version": "1"},
            },
        )
        send(self.writer, method="notifications/initialized")
        tools = self.request(2, "tools/list", {})["tools"]
        assert isinstance(tools, list)
        self.tools = {tool["name"]: tool["inputSchema"] for tool in tools}

    def request(self, number: int, method: str, params: dict[str, object]) -> dict[str, object]:
        send(self.writer, id=number, method=method, params=params)
        response = json.loads(self.reader.readline())
        assert response["id"] == number
        return response["result"]

    def call(self, number: int, name: str, arguments: dict[str, object], *, denied: bool = False) -> str:
        assert name in self.tools
        result = self.request(number, "tools/call", {"name": name, "arguments": arguments})
        assert bool(result.get("isError")) == denied, name
        content = result["content"]
        assert isinstance(content, list) and content[0]["type"] == "text"
        return content[0]["text"]


@contextmanager
def connect(server: Server) -> Iterator[MCP]:
    """像真实客户端一样从 session/new 或 session/load 的参数启动 MCP。"""
    assert server["name"] == "sa" and Path(server["command"]).is_absolute()
    env = {name: os.environ[name] for name in ("SYSTEMROOT", "WINDIR") if name in os.environ}
    env.update({entry["name"]: entry["value"] for entry in server["env"]})
    with subprocess.Popen(
        [server["command"], *server["args"]],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        env=env,
    ) as process:
        assert process.stdout is not None and process.stdin is not None
        try:
            yield MCP(process.stdout, process.stdin)
        finally:
            process.stdin.close()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()


def workspace(mcp: MCP, first: bool) -> None:
    """核对未授权读取、仓库申请、只读挂载和工具调用去重。"""
    file = {"repository_id": "web", "path": "README.md"}
    if first:
        mcp.call(4, "workspace_read", file, denied=True)
        mcp.call(5, "workspace_request", {"repository_id": "web", "access": "read", "reason": "核对说明"})
        cancel = json.loads(sys.stdin.buffer.readline())
        assert cancel["method"] == "session/cancel"
        return
    read = mcp.call(4, "workspace_read", file)
    assert "fixture-text" in read and read == mcp.call(4, "workspace_read", file)
    mcp.call(5, "workspace_apply_patch", file | {"old_text": "fixture-text", "new_text": "blocked"}, denied=True)


def prompt(mcp: MCP, text: str, peer: str, first: bool) -> str | None:
    """返回 ACP stopReason，None 表示提交结果后在回合确认前断线。"""
    props = mcp.tools["sa_submit"]["properties"]
    if "decisions" in props:
        assert set(mcp.tools) == {"sa_submit"}
        message_ids = props["decisions"]["items"]["properties"]["message_id"]["enum"]
        decisions = [{"message_id": value, "changes": [], "question": ""} for value in message_ids]
        mcp.call(3, "sa_submit", {"decisions": decisions})
        return None if "drop-permission" in text else "end_turn"
    if "workspace_list" not in mcp.tools:
        assert set(mcp.tools) == {"sa_submit"} and "verify-step" in text
        mcp.call(3, "sa_submit", {"kind": "result", "text": peer + "-verification"})
        return "end_turn"
    assert "web" in mcp.call(3, "workspace_list", {})
    if "read-only" in text:
        workspace(mcp, first)
        if first:
            return "cancelled"
        if "read-only-docker" in text:
            argv = ["python3", "-c", "from pathlib import Path; Path('README.md').write_text('blocked')"]
            mcp.call(7, "workspace_exec", {"repository_id": "web", "argv": argv})
    kind = "question" if first else "result"
    result = {"kind": kind, "text": peer + "-" + kind}
    receipt = mcp.call(6, "sa_submit", result)
    if "confirmed" in text:
        assert mcp.call(6, "sa_submit", result) == receipt
        mcp.call(8, "sa_submit", {"kind": "result", "text": "覆盖先前提问"}, denied=True)
    return None if "drop-work" in text else "end_turn"


def _new_session_id(directory: Path, mcp: MCP) -> str:
    """允许回归用例模拟 Agent 错误地把已有原生会话当作新会话返回。"""
    permission = "decisions" in mcp.tools["sa_submit"]["properties"]
    override = directory / ("new-permission-id" if permission else "new-execution-id")
    return override.read_text(encoding="ascii") if override.exists() else uuid4().hex


def serve(directory: Path, peer: str) -> None:
    """每次重启重新读取原生会话。只记录标识和调用次数，不保存令牌或提示词。"""
    assert "SA_TEST_PRIVATE" not in os.environ
    stream = sys.stdout.buffer
    for line in sys.stdin.buffer:
        message = json.loads(line)
        method = message["method"]
        if method == "initialize":
            assert message["params"]["protocolVersion"] == 1
            send(
                stream,
                id=message["id"],
                result={
                    "protocolVersion": 1,
                    "agentCapabilities": {"loadSession": peer != "broken"},
                },
            )
            continue
        if "id" not in message:
            continue
        assert method in ("session/new", "session/load"), method
        params = message["params"]
        assert len(params["mcpServers"]) == 1
        with connect(params["mcpServers"][0]) as mcp:
            new = method == "session/new"
            session = _new_session_id(directory, mcp) if new else params["sessionId"]
            record = directory / (session + ".json")
            if new:
                saved = {"peer": peer, "cwd": str(Path.cwd()), "turns": 0, "loads": 0, "tools": sorted(mcp.tools)}
            else:
                saved = json.loads(record.read_text(encoding="utf-8"))
                assert saved["peer"] == peer and saved["cwd"] == str(Path.cwd())
                saved["loads"] += 1
                send(
                    stream,
                    method="session/update",
                    params={
                        "sessionId": session,
                        "update": {
                            "sessionUpdate": "agent_message_chunk",
                            "content": {"type": "text", "text": "history must not be published"},
                        },
                    },
                )
            send(stream, id=message["id"], result={"sessionId": session} if new else {})
            for body in sys.stdin.buffer:
                turn = json.loads(body)
                if "id" not in turn:
                    continue
                assert turn["method"] == "session/prompt" and turn["params"]["sessionId"] == session
                saved["turns"] += 1
                record.write_text(json.dumps(saved), encoding="utf-8")
                reason = prompt(mcp, json.dumps(turn["params"]["prompt"]), peer, saved["turns"] == 1)
                if reason is None:
                    return
                send(stream, id=turn["id"], result={"stopReason": reason})


if __name__ == "__main__":
    serve(Path(sys.argv[1]), sys.argv[2])
