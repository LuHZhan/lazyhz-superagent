"""SA 发给隔离容器的只读源码检索程序。仅依赖标准库，不加载项目代码。"""

from __future__ import annotations

import errno
import hashlib
import json
import os
import stat
import sys
import tempfile
from pathlib import Path
from typing import TypedDict

SOURCE_SUFFIXES = {
    ".c",
    ".cc",
    ".cpp",
    ".cs",
    ".dart",
    ".h",
    ".hpp",
    ".java",
    ".js",
    ".jsx",
    ".kt",
    ".kts",
    ".m",
    ".mm",
    ".py",
    ".qml",
    ".swift",
    ".ts",
    ".tsx",
    ".vue",
    ".html",
    ".xml",
    ".xaml",
    ".json",
    ".strings",
    ".md",
    ".arb",
    ".po",
    ".css",
    ".yaml",
    ".yml",
    ".go",
    ".rs",
    ".rb",
    ".gradle",
    ".graphql",
    ".scss",
    ".toml",
    ".sql",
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


def allowed_source(relative: str) -> bool:
    """限制只读检索和直接阅读使用同一组普通源码路径。"""
    path = Path(relative)
    return (
        bool(path.parts)
        and not path.anchor
        and "\\" not in relative
        and ":" not in relative
        and path.suffix.lower() in SOURCE_SUFFIXES
        and all(not part.startswith(".") and part not in EXCLUDED_DIRS for part in path.parts)
        and not any(word in path.name.lower() for word in ("credentials", "secret", "service-account", "keystore"))
    )


def _read_source(root: Path, relative: str, *, walked: bool = False) -> bytes | None:
    """只在只读导出目录中读取普通源码，排除目录链接、隐藏文件和二进制文件。

    Args:
        root: SA 挂载的单个授权仓库。
        relative: 遍历或历史证据提供的相对路径。
        walked: 只读目录遍历已逐层排除目录链接，仍用 lstat 排除文件链接。

    Returns:
        符合检索范围的内容，过期、不可用或越界时返回 None。
    """
    path = Path(relative)
    if not allowed_source(relative):
        return None
    file = root / path
    try:
        if not walked and file.resolve(strict=True) != file:
            return None
        info = file.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_FILE_BYTES:
            return None
        content = file.read_bytes()
    except (FileNotFoundError, NotADirectoryError, PermissionError, RuntimeError):
        return None
    return None if b"\0" in content else content


def snapshot_source(root: Path, attempt: str) -> Path:
    """在独占测试容器的临时盘复用同一只读导出，避免每次跨主机遍历。

    Args:
        root: 本次挂载的受测仓库。
        attempt: 宿主绑定的尝试 ID，重建尝试或容器后自动失效。

    Returns:
        完整源码快照。空间或扫描预算不足时仍查只读原件，不发布半份快照。
    """
    name = hashlib.sha256((attempt + str(root)).encode()).hexdigest()
    cache = Path(tempfile.gettempdir()) / ("sa-source-" + name)
    if cache.is_dir():
        return cache
    size = 0
    with tempfile.TemporaryDirectory() as tmp:
        stage = Path(tmp) / "src"
        stage.mkdir()
        for folder, dirs, files in os.walk(root):
            dirs[:] = [
                d
                for d in dirs
                if not d.startswith(".") and d not in EXCLUDED_DIRS and not (Path(folder) / d).is_symlink()
            ]
            for filename in files:
                relative = (Path(folder) / filename).relative_to(root).as_posix()
                content = _read_source(root, relative, walked=True)
                if content is None:
                    continue
                size += len(content)
                if size > MAX_SCAN_BYTES:
                    return root
                target = stage / relative
                try:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(content)
                except OSError as error:
                    if error.errno != errno.ENOSPC:
                        raise
                    return root
        stage.rename(cache)
    return cache


def explore_source(root: Path, path_filter: str, offset: int, path: str) -> dict:
    """分页列出文件或按行阅读指定文件，不接受命令。

    Args:
        root: 容器只读挂载。
        path_filter: 路径子串，空串列出全部。
        offset: 已跳过的条数或行数。
        path: 读取的文件，空串时只列路径。

    Returns:
        一页路径或带行号的源码。
    """
    root = root.resolve(strict=True)
    if path:
        content = _read_source(root, path)
        if content is None:
            return {"error": "文件不可读或超出源码范围"}
        lines = content.decode("utf-8", errors="replace").splitlines()
        page = [f"{i + 1} {line[:400]}" for i, line in enumerate(lines[offset : offset + 60], offset)]
        return {"lines": page, "total": len(lines)}
    files = []
    for folder, dirs, names in os.walk(root):
        dirs[:] = sorted(
            d for d in dirs if not d.startswith(".") and d not in EXCLUDED_DIRS and not (Path(folder) / d).is_symlink()
        )
        for name in sorted(names):
            relative = (Path(folder) / name).relative_to(root).as_posix()
            if path_filter.lower() in relative.lower() and allowed_source(relative):
                files.append(relative)
            if len(files) > offset + 100:
                return {"files": files[offset : offset + 100], "truncated": True}
    return {"files": files[offset:], "truncated": False}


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
        dirs[:] = sorted(
            d for d in dirs if not d.startswith(".") and d not in EXCLUDED_DIRS and not (Path(folder) / d).is_symlink()
        )
        for name in sorted(files):
            relative = (Path(folder) / name).relative_to(root).as_posix()
            if path_filter not in relative or len(relative) > 512:
                continue
            content = _read_source(root, relative, walked=True)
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
                matches.append(
                    {
                        "path": relative,
                        "line": number,
                        "sha256": digest,
                        "excerpt": line[max(0, index - 96) : index + len(query) + 96],
                    }
                )
    return {"matches": matches, "truncated": False}


def source_context(root: Path, location: dict) -> dict:
    """在同一只读导出中展开已命中的代码，每行可独立举证。

    Args:
        root: 当前仓库的只读挂载点。
        location: SA 从本轮来源编号解析出的相对路径、行号与摘要。

    Returns:
        命中行前后各 12 行及是否截断。文件缺失或变化时不返回代码。
    """
    path, number, digest = location["path"], location["line"], location["sha256"]
    content = _read_source(root.resolve(strict=True), path)
    if not content or hashlib.sha256(content).hexdigest() != digest:
        return {"matches": [], "truncated": False}
    lines = content.decode("utf-8").splitlines()
    if type(number) is not int or not 1 <= number <= len(lines):
        return {"matches": [], "truncated": False}
    start, end = max(1, number - 12), min(len(lines), number + 12)
    matches = [{**location, "line": n, "excerpt": lines[n - 1][:320]} for n in range(start, end + 1)]
    truncated = start > 1 or end < len(lines) or any(len(line) > 320 for line in lines[start - 1 : end])
    return {"matches": matches, "truncated": truncated}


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
    if request.get("snapshot"):
        workspace = snapshot_source(workspace, request["snapshot"])
    if request["op"] == "search":
        response = search_source(workspace, request["query"], request["path_filter"])
    elif request["op"] == "explore":
        response = explore_source(workspace, request["path_filter"], request["offset"], request["source_path"])
    elif request["op"] == "context":
        response = source_context(workspace, request["location"])
    elif request["op"] == "digests":
        response = source_digests(workspace, request["paths"])
    else:
        raise ValueError("不支持的源码查询")
    print(json.dumps({"ok": True, "result": response}, ensure_ascii=False))
