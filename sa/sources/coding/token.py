"""Read the project's CODING token and optionally store it with Windows DPAPI."""

import ctypes
import getpass
import os
import re
import sys
import tempfile
import warnings
from collections.abc import Mapping
from ctypes import wintypes
from pathlib import Path


def project_token_path(project_root: Path) -> Path:
    return project_root / ".sa" / "coding-token.dpapi"


class _DataBlob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.c_void_p)]


def _dpapi(data: bytes, *, protect: bool) -> bytes:
    if os.name != "nt":
        raise ValueError("项目令牌文件使用 Windows DPAPI。在此系统上请设置 CODING_TOKEN。")

    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    operation = crypt.CryptProtectData if protect else crypt.CryptUnprotectData
    blob_pointer = ctypes.POINTER(_DataBlob)
    # The second parameter is optional (description on protect, output pointer
    # on unprotect). Both calls pass NULL and forbid interactive system UI.
    operation.argtypes = [blob_pointer, ctypes.c_void_p, blob_pointer, ctypes.c_void_p,
                          ctypes.c_void_p, wintypes.DWORD, blob_pointer]
    operation.restype = wintypes.BOOL
    free = ctypes.WinDLL("kernel32").LocalFree
    free.argtypes = [ctypes.c_void_p]
    free.restype = ctypes.c_void_p

    buffer = ctypes.create_string_buffer(data)
    source = _DataBlob(len(data), ctypes.addressof(buffer))
    result = _DataBlob()
    cryptprotect_ui_forbidden = 0x1
    try:
        if not operation(ctypes.byref(source), None, None, None, None,
                         cryptprotect_ui_forbidden, ctypes.byref(result)):
            code = ctypes.get_last_error()
            message = "加密项目令牌失败" if protect else "无法解密项目令牌，请在当前 Windows 用户下重新保存"
            raise ValueError(f"{message}（Windows 错误 {code}）")
        return ctypes.string_at(result.data, result.size)
    finally:
        ctypes.memset(buffer, 0, len(buffer))
        if result.data:
            ctypes.memset(result.data, 0, result.size)
            free(result.data)


def save_project_token(project_root: Path, token: str) -> Path:
    token = token.strip()
    if not token or any(c in token for c in "\r\n\x00"):
        raise ValueError("请输入有效的单行 CODING 令牌。")
    encrypted = _dpapi(token.encode("utf-8"), protect=True)
    path = project_token_path(project_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = tempfile.NamedTemporaryFile(dir=path.parent, prefix=path.name + ".", delete=False)
    temp_path = Path(temporary.name)
    try:
        with temporary:
            temporary.write(encrypted)
            temporary.flush()
            os.fsync(temporary.fileno())
        os.replace(temp_path, path)
    finally:
        temp_path.unlink(missing_ok=True)
    return path


def _token_from_env_file(path: Path) -> str:
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except FileNotFoundError:
        return ""
    except UnicodeDecodeError:
        raise ValueError(".env.local 需要使用 UTF-8 编码。") from None

    token = ""
    for number, line in enumerate(lines, start=1):
        key, separator, value = line.partition("=")
        if not separator or key.split() not in (["CODING_TOKEN"], ["export", "CODING_TOKEN"]):
            continue
        # dotenv permits quoted values and a trailing comment outside quotes.
        match = re.fullmatch(r"""[ \t]*(?:"([^"]*)"|'([^']*)'|([^#\s'"]*))[ \t]*(?:#.*)?""", value)
        if not match or "\x00" in value:
            raise ValueError(f".env.local 第 {number} 行需要使用 CODING_TOKEN=令牌 的格式。")
        token = next(part.strip() for part in match.groups() if part is not None)
    return token


def load_coding_token(env: Mapping[str, str], project_root: Path) -> str:
    token = env.get("CODING_TOKEN", "").strip()
    if token:
        return token
    token = _token_from_env_file(project_root / ".env.local")
    if token:
        return token
    try:
        encrypted = project_token_path(project_root).read_bytes()
    except FileNotFoundError:
        return ""
    raw = _dpapi(encrypted, protect=False)
    try:
        token = raw.decode("utf-8").strip()
    except UnicodeError:
        raise ValueError("项目令牌文件损坏，请重新保存令牌。") from None
    if not token or any(c in token for c in "\r\n\x00"):
        raise ValueError("项目令牌文件损坏，请重新保存令牌。")
    return token


def prompt_project_token(project_root: Path) -> str:
    if os.name != "nt":
        raise ValueError("保存项目令牌需要 Windows。其他系统请设置 CODING_TOKEN。")
    if sys.stdin is None or not sys.stdin.isatty():
        raise ValueError("请在交互式 PowerShell 窗口运行命令并在提示后粘贴令牌。")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            token = getpass.getpass("请粘贴新 CODING 令牌（隐藏输入），然后按回车：").strip()
    except (EOFError, KeyboardInterrupt):
        raise ValueError("已取消保存 CODING 令牌。") from None
    except getpass.GetPassWarning:
        raise ValueError("终端无法隐藏输入，请在交互式 PowerShell 窗口运行。") from None
    path = save_project_token(project_root, token)
    print(f"已保存项目令牌：{path}")
    return token
