"""在 Linux 任务容器内读写文件。只依赖标准库，不导入仓库中的代码。"""

from __future__ import annotations

import hashlib
import json
import os
import stat
import sys
import uuid
from contextlib import suppress
from pathlib import PurePosixPath
from typing import Literal, TypedDict

MAX_FILE_BYTES = 2 * 1024 * 1024


class ReadRequest(TypedDict):
    root: str
    path: str
    op: Literal["read"]
    offset: int
    limit: int


class PatchRequest(TypedDict):
    root: str
    path: str
    op: Literal["patch"]
    old: str
    new: str


class ReadResult(TypedDict):
    path: str
    text: str
    offset: int
    nextOffset: int | None
    totalCharacters: int
    truncated: bool


class PatchResult(TypedDict):
    path: str
    changed: bool
    sha256: str


def _open_parent(root: str, relative: str, *, create: bool) -> tuple[int, str]:
    """逐级打开目录且不跟随符号链接，限制文件操作的寻址范围。

    Args:
        root: 宿主机选定的仓库挂载点。
        relative: 仓库内的相对文件路径。
        create: 新建文件时允许同时创建缺失的目录。

    Returns:
        由调用方负责关闭的父目录描述符和文件名。

    Raises:
        ValueError: 路径越界或指向 Git 管理目录。
        OSError: 目录不可用或遇到符号链接。
    """
    if not isinstance(relative, str) or not relative or "\\" in relative or "\x00" in relative:
        raise ValueError("需要仓库内的相对路径")
    path = PurePosixPath(relative)
    if path.is_absolute() or any(part in ("..", ".") for part in relative.split("/")):
        raise ValueError("路径不能越出仓库")
    if any(part.lower() == ".git" for part in path.parts):
        raise ValueError("文件工具不访问 Git 管理目录")

    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    parent = os.open(root, flags)
    try:
        for part in path.parts[:-1]:
            if create:
                with suppress(FileExistsError):
                    os.mkdir(part, dir_fd=parent)
            child = os.open(part, flags, dir_fd=parent)
            os.close(parent)
            parent = child
        return parent, path.parts[-1]
    except BaseException:
        os.close(parent)
        raise


def _read_text(parent: int, name: str) -> tuple[str, int]:
    """从已打开的目录读取普通文件，读取后复核大小以防期间文件增长。

    Args:
        parent: 父目录描述符。
        name: 目录下的文件名。

    Returns:
        UTF-8 文本和原始文件模式。

    Raises:
        ValueError: 文件类型、大小或编码不受支持。
        OSError: 文件无法安全打开或读取。
    """
    descriptor = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
    with os.fdopen(descriptor, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_FILE_BYTES:
            raise ValueError("只支持不超过 2 MiB 的普通文本文件")
        data = stream.read(MAX_FILE_BYTES + 1)
        if len(data) > MAX_FILE_BYTES:
            raise ValueError("文件过大")
        return data.decode("utf-8"), info.st_mode


def _publish(parent: int, name: str, content: bytes, mode: int, original: str | None) -> None:
    """在同一目录写完临时文件，再提交新建或替换操作。

    Args:
        parent: 父目录描述符。
        name: 目标文件名。
        content: 已编码的完整内容。
        mode: 创建临时文件时使用的权限位。
        original: 替换前需复核的原文，None 表示只允许新建。

    Raises:
        ValueError: 提交前复读发现文件已变化。
        OSError: 新建目标已存在，或写入、发布失败。
    """
    temporary = ".sa-edit-" + uuid.uuid4().hex
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    descriptor = os.open(temporary, flags, mode, dir_fd=parent)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        if original is None:
            # 硬链接发布完整文件，目标已存在时绝不覆盖，包括符号链接。
            os.link(temporary, name, src_dir_fd=parent, dst_dir_fd=parent, follow_symlinks=False)
            return
        # 同任务操作由执行器串行化，替换前仍要检测期间发生的外部修改。
        current, _ = _read_text(parent, name)
        if current != original:
            raise ValueError("文件在修改期间发生变化，请重新读取")
        os.replace(temporary, name, src_dir_fd=parent, dst_dir_fd=parent)
    finally:
        with suppress(FileNotFoundError):
            os.unlink(temporary, dir_fd=parent)


def _patch(parent: int, name: str, request: PatchRequest) -> PatchResult:
    """空匹配串表示新建，否则仅替换唯一匹配的文本。

    Args:
        parent: 父目录描述符。
        name: 目标文件名。
        request: 宿主机提交的文件修改请求。

    Returns:
        修改路径与提交内容的 SHA-256 摘要。

    Raises:
        ValueError: 匹配不唯一、文件过大或原文已经变化。
        OSError: 读取或提交失败。
    """
    old = request["old"]
    if old == "":
        content = request["new"].encode("utf-8")
        _publish(parent, name, content, 0o644, original=None)
    else:
        original, mode = _read_text(parent, name)
        if original.count(old) != 1:
            raise ValueError("old_text 必须在当前文件中唯一匹配")
        content = original.replace(old, request["new"], 1).encode("utf-8")
        if len(content) > MAX_FILE_BYTES:
            raise ValueError("修改后文件过大")
        _publish(parent, name, content, mode & 0o777, original=original)
    return {"path": request["path"], "changed": True, "sha256": hashlib.sha256(content).hexdigest()}


def run(request: ReadRequest | PatchRequest) -> ReadResult | PatchResult:
    """执行宿主机选定的操作，所有路径都在用完后关闭目录描述符。

    Args:
        request: 含授权挂载点和相对路径的读取或修改参数。

    Returns:
        按字符分页的文本或文件修改回执。

    Raises:
        ValueError: 操作、路径或文件内容不符合要求。
        OSError: 目录或文件操作失败。
    """
    if request["op"] not in ("read", "patch"):
        raise ValueError("文件操作无效")
    create = request["op"] == "patch" and request["old"] == ""
    parent, name = _open_parent(request["root"], request["path"], create=create)
    try:
        if request["op"] == "patch":
            return _patch(parent, name, request)
        text, _ = _read_text(parent, name)
        start = request["offset"]
        end = min(len(text), start + request["limit"])
        return {
            "path": request["path"],
            "text": text[start:end],
            "offset": start,
            "nextOffset": end if end < len(text) else None,
            "totalCharacters": len(text),
            "truncated": end < len(text),
        }
    finally:
        os.close(parent)


if __name__ == "__main__":
    try:
        result = run(json.load(sys.stdin))
    except (OSError, ValueError, TypeError, KeyError) as error:
        print(json.dumps({"ok": False, "error": str(error)}, ensure_ascii=False))
        sys.exit(2)
    print(json.dumps({"ok": True, "result": result}, ensure_ascii=False))
