"""为已归属的 Rollout 请求保存本地脱敏索引，不改变原始 Trace 事件。"""

import hashlib
import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path

from .redact import sanitize

INDEX = "input-previews.sqlite3"


def _tool_result(content: object) -> str:
    """只摘取工具回执的状态和错误，排除文件正文和命令输出。

    Args:
        content: Codex 工具返回的结构化内容。

    Returns:
        可展示的回执节选。
    """
    rows = []
    for part in content[:10] if isinstance(content, list) else []:
        if not isinstance(part, dict) or not isinstance(part.get("text"), str):
            continue
        try:
            item = json.loads(part["text"])
            if isinstance(item, dict) and isinstance(item.get("value"), str):
                item = json.loads(item["value"])
        except (ValueError, RecursionError):
            continue
        if not isinstance(item, dict):
            continue
        result = item.get("result", item)
        if isinstance(result, dict):
            fields = {
                k: result[k]
                for k in ("path", "error", "exitCode", "changed", "truncated")
                if isinstance(result.get(k), (str, int, bool))
            }
            if isinstance(item.get("status"), str):
                fields["status"] = item["status"]
            if fields:
                rows.append(fields)
    return json.dumps(rows, ensure_ascii=False, indent=2) if rows else ""


def _excerpt(item: dict) -> str:
    """按输入类型选取白名单字段，未知内容仅保留条目类型。

    Args:
        item: 脱敏前的客户端输入条目。

    Returns:
        尚需统一脱敏的文字节选。
    """
    kind = item.get("type")
    if kind == "additional_tools" and isinstance(item.get("tools"), list):
        return ", ".join(
            tool["name"]
            for group in item["tools"]
            if isinstance(group, dict) and isinstance(group.get("tools"), list)
            for tool in group["tools"]
            if isinstance(tool, dict) and isinstance(tool.get("name"), str)
        )
    if kind in ("custom_tool_call_output", "function_call_output"):
        return _tool_result(item.get("output"))
    if kind in ("custom_tool_call", "function_call"):
        command = item.get("input", item.get("arguments"))
        if isinstance(command, str):
            return re.split(r"\b(?:old_text|new_text|patch)\b", command, maxsplit=1)[0]
    parts = item.get("content")
    if kind != "message" or not isinstance(parts, list):
        return ""
    texts = [
        part["text"]
        for part in parts
        if isinstance(part, dict)
        and part.get("type") in ("input_text", "output_text")
        and isinstance(part.get("text"), str)
    ]
    if item.get("role") == "assistant":
        return "\n".join(texts)
    if item.get("role") == "developer":
        # 仅展示 SA 自有角色指令，其他运行时注入的上下文保留结构。
        return "\n".join(
            t
            for t in texts
            if t.startswith(
                (
                    "你是 LazyHz SuperAgent 的 Worker，",
                    "你是当前 Task 的 Worker，正在进行独立的权限意图解析步骤。",
                )
            )
        )
    if item.get("role") == "user":
        if len(texts) == 1 and not texts[0].lstrip().startswith(("{", "[", "<", "#")):
            return texts[0]
        for text in texts:
            try:
                data = json.loads(text)
            except (ValueError, RecursionError):
                continue
            if isinstance(data, dict):
                fields = {
                    key: data[key]
                    for key in ("issue", "title", "instruction", "taskInstruction")
                    if isinstance(data.get(key), (str, int))
                }
                if isinstance(data.get("messages"), list):
                    fields["messages"] = [
                        m["text"]
                        for m in data["messages"][:8]
                        if isinstance(m, dict) and isinstance(m.get("text"), str)
                    ]
                if fields:
                    return json.dumps(fields, ensure_ascii=False, indent=2)
    return ""


def build_preview(request: dict) -> dict | None:
    """按完整输入项生成比较标记，优先为最新调用保留文本预算。

    Args:
        request: 本地导入器已校验大小和来源的请求。

    Returns:
        受限预览。续传或不可识别的输入不作完整上下文比较。
    """
    inputs = request.get("input")
    if not isinstance(inputs, list) or not all(isinstance(item, dict) for item in inputs):
        return None
    rows = []
    remaining = 12_000
    for item in reversed(inputs[-128:]):
        raw = json.dumps(item, sort_keys=True, separators=(",", ":")).encode()
        label = " · ".join(item[k][:64] for k in ("type", "role", "name") if isinstance(item.get(k), str))
        body = _excerpt(item) if remaining > 0 else ""
        body = re.sub(r'(?i)(?:data:image/\S+|https?://[^"\s]+|[a-z]:[\\/][^"\s]+)', "[已隐藏]", body)
        safe = sanitize(body, max_string=min(remaining, 1800))
        remaining -= len(safe.value)
        rows.append({"label": sanitize(label).value, "body": safe.value, "key": hashlib.sha256(raw).hexdigest()[:32]})
    return {
        "items": rows[::-1],
        "count": len(inputs),
        "continued": bool(request.get("previous_response_id")),
        "model": sanitize(request.get("model"), max_string=100).value if isinstance(request.get("model"), str) else "",
    }


def _key(event: dict) -> str | None:
    """限定预览归属，禁止不同任务或会话复用同名调用。

    Args:
        event: 诊断请求及其 SA 归属。

    Returns:
        索引主键，缺少标识时不关联。
    """
    data = event["data"]
    values = [event.get(k) for k in ("taskId", "component", "sessionId", "turnId")]
    values.extend([data.get("inferenceCallId"), data.get("rawSequence")])
    # 权限解析可能早于 Worker Run 创建，仍须匹配其余归属和空 runId。
    return json.dumps([event.get("runId"), *values]) if all(values) else None


def save_preview(directory: Path, event: dict, request: dict) -> None:
    """只在本地导入阶段写入可删除的派生索引。

    Args:
        directory: Trace 私有目录。
        event: 模型请求的归属与调用标识。
        request: 本地诊断请求。
    """
    key = _key(event)
    if not key:
        return
    preview = build_preview(request)
    if preview is None:
        return
    path = directory / INDEX
    if path.is_symlink():
        raise ValueError("invalid_preview_path")
    with closing(sqlite3.connect(path, timeout=0.2)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS previews (id TEXT PRIMARY KEY, body TEXT NOT NULL)")
        db.execute("INSERT OR REPLACE INTO previews VALUES (?,?)", (key, json.dumps(preview, ensure_ascii=False)))


def attach_previews(directory: Path, events: list[dict]) -> None:
    """按本页已授权事件读取索引，原地附加展示信息。

    Args:
        directory: Trace 私有目录。
        events: 经过任务和分页条件筛选的事件。
    """
    path = directory / INDEX
    if not path.is_file() or path.is_symlink():
        return
    targets = {
        _key(e): e
        for e in events
        if e.get("source") == "codex_rollout" and e.get("kind") == "model.request" and isinstance(e.get("data"), dict)
    }
    targets.pop(None, None)
    if not targets:
        return
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.1)) as db:
        for key, event in targets.items():
            row = db.execute("SELECT body FROM previews WHERE id=?", (key,)).fetchone()
            if row:
                event["inputPreview"] = json.loads(row[0])
