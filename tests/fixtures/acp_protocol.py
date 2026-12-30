"""使用真实 stdio 帧验证 ACP 客户端，异常响应仅用于本机测试。"""

import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

from acp_agent import connect, send

source = sys.stdin.buffer
target = sys.stdout.buffer


def read() -> dict[str, object]:
    return json.loads(source.readline())


def serve(root: Path, scenario: str) -> None:
    """模拟拒绝原生权限、重放、超时和非正常终态。"""
    if scenario == "helper":
        # 使用短期占用的端口核对进程生命周期，避免测试依赖特定平台的 PID 查询。
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            print(listener.getsockname()[1], flush=True)
            time.sleep(10)
        return
    if scenario in ("ignore-eof", "orphan"):
        helper = subprocess.Popen(
            [sys.executable, "-B", __file__, str(root), "helper"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        (root / "port").write_bytes(helper.stdout.readline())
        helper.stdout.close()
    initialize = read()
    assert initialize["method"] == "initialize"
    assert not initialize["params"]["clientCapabilities"]
    if scenario == "handshake":
        (root / "connecting").touch()
        assert source.readline() == b""
        (root / "disconnected").touch()
        return
    if scenario == "env":
        assert os.environ["FIXTURE_API_KEY"] == "test-only"
        assert "SA_TEST_PRIVATE" not in os.environ and "CODEX_HOME" not in os.environ
        assert Path(os.environ["HOME"]) == root / "agent-home"
        assert Path(os.environ["USERPROFILE"]) == root / "agent-home"
        assert Path.cwd() == root / "work"
    send(
        target,
        id=initialize["id"],
        result={
            "protocolVersion": 2 if scenario == "version" else 1,
            "agentCapabilities": {
                "loadSession": scenario == "replay",
                "sessionCapabilities": {"resume": None if scenario in ("no-restore", "replay") else {}},
                "promptCapabilities": {"image": scenario == "image"},
            },
        },
    )
    line = source.readline()
    if not line:
        if scenario == "ignore-eof":
            (root / "disconnecting").touch()
            time.sleep(8)
        return
    session = json.loads(line)
    (root / "opened").write_text(session["method"], encoding="utf-8")
    if scenario == "login":
        send(target, id=session["id"], error={"code": -32000, "message": "private-token"})
        return
    if scenario == "mismatch":
        send(target, id=session["id"], result={"sessionId": "other"})
        return
    with connect(session["params"]["mcpServers"][0]) as mcp:
        if session["method"] in ("session/load", "session/resume"):
            assert session["params"]["sessionId"] == "prior"
            mcp.call(9, "sa_submit", {"kind": "result", "text": "旧结果"}, denied=True)
            if scenario == "replay":
                send(
                    target,
                    method="session/update",
                    params={
                        "sessionId": "prior",
                        "update": {
                            "sessionUpdate": "user_message_chunk",
                            "content": {
                                "type": "image",
                                "mimeType": "image/png",
                                "data": "YWJj" * 550_000,
                            },
                        },
                    },
                )
            send(target, id=session["id"], result={})
        else:
            send(target, id=session["id"], result={"sessionId": "new"})
        prompt = read()
        assert prompt["method"] == "session/prompt"
        session_id = prompt["params"]["sessionId"]
        (root / "sent").touch()
        if scenario in ("cancel", "ignore-cancel"):
            assert read()["method"] == "session/cancel"
            (root / "cancelled").touch()
            if scenario == "ignore-cancel":
                assert source.readline() == b""
                (root / "disconnected").touch()
                return
            mcp.call(3, "sa_submit", {"kind": "result", "text": "迟到的结果"}, denied=True)
            send(target, id=prompt["id"], result={"stopReason": "cancelled"})
            return
        send(target, id="permission", method="session/request_permission", params={"sessionId": session_id})
        assert read()["result"]["outcome"] == {"outcome": "cancelled"}
        send(target, id=1, method="fs/read_text_file", params={"sessionId": session_id})
        assert read()["error"]["code"] == -32601
        if scenario == "image":
            blocks = prompt["params"]["prompt"]
            assert blocks[1] == {"type": "image", "mimeType": "image/png", "data": "YWJj"}
            assert "private-path" not in json.dumps(blocks)
        if scenario != "text-only":
            mcp.call(3, "sa_submit", {"kind": "result", "text": "已核对"})
        else:
            send(
                target,
                method="session/update",
                params={
                    "sessionId": session_id,
                    "update": {
                        "sessionUpdate": "agent_message_chunk",
                        "content": {
                            "type": "text",
                            "text": '{"kind":"result","text":"无效输出"}',
                        },
                    },
                },
            )
        result = {"stopReason": "max_tokens" if scenario == "limit" else "end_turn"}
        if scenario == "turn":
            result["turnId"] = "native"
        if scenario == "other-session":
            result["sessionId"] = "other"
        send(target, id=77 if scenario == "unexpected-id" else prompt["id"], result=result)


if __name__ == "__main__":
    serve(Path(sys.argv[1]), sys.argv[2])
