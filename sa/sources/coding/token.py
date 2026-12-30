"""读取项目 CODING 令牌，按需使用当前 Windows 用户的 DPAPI 保存。"""

import ctypes
import getpass
import os
import sys
import tempfile
import warnings
from collections.abc import Mapping
from ctypes import wintypes
from pathlib import Path

from .env import project_values


def project_token_path(project_root: Path) -> Path:
    """定位当前项目的加密凭据。

    Args:
        project_root: SA 项目根目录。

    Returns:
        项目本地的令牌文件路径，不创建文件。
    """
    return project_root / ".sa" / "coding-token.dpapi"


class _DataBlob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.c_void_p)]


def _dpapi(data: bytes, *, protect: bool) -> bytes:
    """在当前 Windows 用户会话中调用 DPAPI，退出时清理原生缓冲区。

    Args:
        data: 待处理的令牌字节或密文。
        protect: 为 True 时加密，否则解密。

    Returns:
        DPAPI 输出的字节副本。

    Raises:
        ValueError: 当前系统不支持 DPAPI 或系统调用失败。
    """
    if os.name != "nt":
        raise ValueError("项目令牌文件使用 Windows DPAPI。在此系统上请设置 CODING_TOKEN。")

    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    operation = crypt.CryptProtectData if protect else crypt.CryptUnprotectData
    blob_pointer = ctypes.POINTER(_DataBlob)
    # 加密的描述和解密的描述输出都无需提供，两个调用均禁止弹出系统对话框。
    operation.argtypes = [
        blob_pointer,
        ctypes.c_void_p,
        blob_pointer,
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        blob_pointer,
    ]
    operation.restype = wintypes.BOOL
    free = ctypes.WinDLL("kernel32").LocalFree
    free.argtypes = [ctypes.c_void_p]
    free.restype = ctypes.c_void_p

    buffer = ctypes.create_string_buffer(data)
    source = _DataBlob(len(data), ctypes.addressof(buffer))
    result = _DataBlob()
    cryptprotect_ui_forbidden = 0x1
    try:
        if not operation(ctypes.byref(source), None, None, None, None, cryptprotect_ui_forbidden, ctypes.byref(result)):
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
    """加密令牌并原子替换文件，写入失败时保留旧令牌。

    Args:
        project_root: SA 项目根目录。
        token: 从终端读取的明文令牌。

    Returns:
        加密令牌文件的路径。

    Raises:
        ValueError: 令牌格式无效或无法加密。
        OSError: 目录或文件无法写入。
    """
    token = token.strip()
    if not token or any(c in token for c in "\r\n\x00"):
        raise ValueError("请输入有效的单行 CODING 令牌。")
    encrypted = _dpapi(token.encode("utf-8"), protect=True)
    path = project_token_path(project_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=path.name + ".", delete=False) as temporary:
            temp_path = Path(temporary.name)
            temporary.write(encrypted)
            temporary.flush()
            os.fsync(temporary.fileno())
        os.replace(temp_path, path)
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)
    return path


def load_coding_token(env: Mapping[str, str], project_root: Path) -> str:
    """依次从进程环境、项目配置和本地加密文件获取令牌。

    Args:
        env: 进程环境变量。
        project_root: SA 项目根目录。

    Returns:
        首个非空令牌，未配置时返回空字符串。

    Raises:
        ValueError: 配置无效、密文损坏或当前用户无法解密。
    """
    token = project_values(env, project_root, "CODING_TOKEN")["CODING_TOKEN"]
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
    """从交互终端隐藏读取并保存令牌，仅打印保存路径。

    Args:
        project_root: SA 项目根目录。

    Returns:
        本次已保存的令牌，供当前命令继续使用。

    Raises:
        ValueError: 不支持隐藏输入、用户取消或令牌无法加密。
        OSError: 无法保存令牌文件。
    """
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
