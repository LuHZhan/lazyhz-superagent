"""SA 发给隔离容器的只读源码检索程序。仅依赖标准库，不加载项目代码。"""

from __future__ import annotations

import hashlib
import json
import os
import stat
import sys
from pathlib import Path
from typing import TypedDict

SOURCE_SUFFIXES = {
    ".c", ".cc", ".cpp", ".cs", ".dart", ".h", ".hpp", ".java", ".js", ".jsx",
    ".kt", ".kts", ".m", ".mm", ".py", ".qml", ".swift", ".ts", ".tsx", ".vue",
    ".html", ".xml", ".xaml", ".json", ".strings",
}
EXCLUDED_DIRS = {"node_modules", "vendor", "dist", "build", "Pods", "Intermediate", "Binaries"}
MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_SCAN_BYTES = 64 * 1024 * 1024
MAX_MATCHES = 24


def validate_query(query: str, path_filter: str) -> None:
    """在导出仓库和执行检索前拒绝无效参数，模型可以直接修正请求。

    Args:
        query: 非空的单行字面量。
        path_filter: 相对路径包含的文本，空串表示不限。

    Raises:
        ValueError: 参数不是可打印的短文本，或搜索词为空。
    """
    for value in (query, path_filter):
        if not isinstance(value, str) or len(value) > 160 or not value.isprintable():
            raise ValueError("搜索词和路径过滤条件限 160 个可打印字符")
    if not query.strip():
        raise ValueError("请提供符号、控件标识或其他搜索词")


def _read_source(root: Path, relative: str) -> bytes | None:
    """只在只读导出目录中读取普通源码，排除目录链接、隐藏文件和二进制文件。

    Args:
        root: SA 挂载的单个授权仓库。
        relative: 遍历或历史证据提供的相对路径。

    Returns:
        符合检索范围的内容，过期、不可用或越界时返回 None。
    """
    path = Path(relative)
    if path.anchor or path.suffix.lower() not in SOURCE_SUFFIXES:
        return None
    if any(part.startswith(".") or part in EXCLUDED_DIRS for part in path.parts):
        return None
    file = root / path
    try:
        if file.resolve(strict=True) != file:
            return None
        info = file.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_FILE_BYTES:
            return None
        content = file.read_bytes()
    except (FileNotFoundError, NotADirectoryError, PermissionError, RuntimeError):
        return None
    return None if b"\0" in content else content


class SearchResult(TypedDict):
    """容器内独立检索程序返回的命中记录及截断标记。"""

    matches: list[dict[str, str | int]]
    truncated: bool


def search_source(root: Path, query: str, path_filter: str) -> SearchResult:
    """按字面量查找声明、引用或控件标识，返回行号及可重验的文件摘要。

    Args:
        root: 受测提交的只读挂载点。
        query: 搜索文本，不解释正则或 shell 语法。
        path_filter: 路径中应包含的文本，空串表示不限。

    Returns:
        有界的命中列表和截断标志。截断时调用方可细化文件范围。
    """
    matches = []
    scanned = 0
    validate_query(query, path_filter)
    root = root.resolve(strict=True)
    for folder, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d not in EXCLUDED_DIRS
                         and not (Path(folder) / d).is_symlink())
        for name in sorted(files):
            relative = (Path(folder) / name).relative_to(root).as_posix()
            if path_filter not in relative or len(relative) > 512:
                continue
            content = _read_source(root, relative)
            if not content:
                continue
            scanned += len(content)
            if scanned > MAX_SCAN_BYTES:
                return {"matches": matches, "truncated": True}
            try:
                text = content.decode("utf-8")
            except UnicodeDecodeError:
                continue
            if query not in text:
                continue
            digest = hashlib.sha256(content).hexdigest()
            for number, line in enumerate(text.splitlines(), 1):
                index = line.find(query)
                if index < 0:
                    continue
                if len(matches) == MAX_MATCHES:
                    return {"matches": matches, "truncated": True}
                matches.append({
                    "path": relative, "line": number, "sha256": digest,
                    "excerpt": line[max(0, index - 96):index + len(query) + 96],
                })
    return {"matches": matches, "truncated": False}


def source_digests(root: Path, paths: list[str]) -> dict[str, str]:
    """核对前一版本依赖的源码。缺失或越界文件不返回摘要。

    Args:
        root: 当前受测提交的只读目录。
        paths: SA 持久化的相对路径，不能由查询工具直接指定。

    Returns:
        仍在取证范围内的文件到 SHA-256 的映射。
    """
    result = {}
    root = root.resolve(strict=True)
    for path in paths:
        data = _read_source(root, path)
        if data is not None:
            result[path] = hashlib.sha256(data).hexdigest()
    return result


if __name__ == "__main__":
    request = json.load(sys.stdin)
    workspace = Path(request["root"])
    if request["op"] == "search":
        response = search_source(workspace, request["query"], request["path_filter"])
    elif request["op"] == "digests":
        response = source_digests(workspace, request["paths"])
    else:
        raise ValueError("不支持的源码查询")
    print(json.dumps({"ok": True, "result": response}, ensure_ascii=False))
