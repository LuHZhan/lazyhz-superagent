"""凭据仅允许当前用户访问，跨进程串行执行令牌轮换和原子保存。"""

import ctypes
import json
import os
import stat
import tempfile
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from ctypes import wintypes
from pathlib import Path

from .errors import AuthError

_LOCKS: dict[str, threading.RLock] = {}
_LOCKS_GUARD = threading.Lock()


class _Blob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.c_void_p)]


def _dpapi(value: bytes, *, protect: bool) -> bytes:
    """在当前 Windows 用户范围内保护凭据，禁止交互提示并清理原生缓冲区。

    Args:
        value: 待加密的状态或本机保存的密文。
        protect: 为 True 时加密，否则解密。

    Returns:
        系统处理后返回的字节副本。

    Raises:
        AuthError: 当前用户无法保护或读取凭据。
    """
    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    fn = crypt.CryptProtectData if protect else crypt.CryptUnprotectData
    fn.argtypes = [
        ctypes.POINTER(_Blob),
        ctypes.c_void_p,
        ctypes.POINTER(_Blob),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_Blob),
    ]
    fn.restype = wintypes.BOOL
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    source = ctypes.create_string_buffer(value)
    input_blob = _Blob(len(value), ctypes.addressof(source))
    output_blob = _Blob()
    try:
        if not fn(ctypes.byref(input_blob), None, None, None, None, 1, ctypes.byref(output_blob)):
            raise AuthError("无法保护或读取 SIWC 凭据，请使用保存凭据的系统用户。", code="storage_error")
        return ctypes.string_at(output_blob.data, output_blob.size)
    finally:
        ctypes.memset(source, 0, len(source))
        if output_blob.data:
            ctypes.memset(output_blob.data, 0, output_blob.size)
            kernel.LocalFree(output_blob.data)


def _windows_owner_acl(path: Path, *, directory: bool) -> None:
    """将 Windows 对象的继承权限替换为当前用户独占的访问权限。

    Args:
        path: 待保护的凭据目录或文件。
        directory: 为目录设置可由子项继承的权限。

    Raises:
        AuthError: 无法设置当前用户专用 ACL。
    """
    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    advapi.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    advapi.OpenProcessToken.restype = wintypes.BOOL
    advapi.GetTokenInformation.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    advapi.GetTokenInformation.restype = wintypes.BOOL
    advapi.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
    advapi.ConvertSidToStringSidW.restype = wintypes.BOOL
    advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.c_void_p,
    ]
    advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW.restype = wintypes.BOOL
    advapi.SetFileSecurityW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_void_p]
    advapi.SetFileSecurityW.restype = wintypes.BOOL
    token, sid_text, descriptor = wintypes.HANDLE(), ctypes.c_void_p(), ctypes.c_void_p()
    try:
        if not advapi.OpenProcessToken(kernel.GetCurrentProcess(), 0x0008, ctypes.byref(token)):
            raise OSError("token")
        length = wintypes.DWORD()
        advapi.GetTokenInformation(token, 1, None, 0, ctypes.byref(length))
        if not length.value:
            raise OSError("sid")
        data = ctypes.create_string_buffer(length.value)
        if not advapi.GetTokenInformation(token, 1, data, length, ctypes.byref(length)):
            raise OSError("sid")
        sid = ctypes.cast(data, ctypes.POINTER(ctypes.c_void_p))[0]
        if not advapi.ConvertSidToStringSidW(sid, ctypes.byref(sid_text)):
            raise OSError("sid")
        owner = ctypes.wstring_at(sid_text)
        inheritance = "OICI" if directory else ""
        sddl = f"O:{owner}D:P(A;{inheritance};FA;;;{owner})"
        if not advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW(sddl, 1, ctypes.byref(descriptor), None):
            raise OSError("acl")
        # Set the owner too: leaving a different owner would permit that owner
        # to restore a permissive DACL even after inheritance was disabled.
        if not advapi.SetFileSecurityW(str(path), 0x80000005, descriptor):
            raise OSError("acl")
    except OSError:
        raise AuthError("无法为 SIWC 凭据设置当前用户专用权限，已停止保存。", code="storage_error") from None
    finally:
        if descriptor.value:
            kernel.LocalFree(descriptor)
        if sid_text.value:
            kernel.LocalFree(sid_text)
        if token.value:
            kernel.CloseHandle(token)


def _check_path(path: Path) -> None:
    """检查凭据路径，防止链接将访问重定向到其他位置。

    Args:
        path: 待访问的凭据路径。

    Raises:
        AuthError: 路径含链接、重解析点或指向多重硬链接的文件。
    """
    for part in (path, *path.parents):
        try:
            info = part.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise AuthError("SIWC 凭据目录不能包含链接或重解析点。", code="storage_error")
        if part == path and stat.S_ISREG(info.st_mode) and info.st_nlink != 1:
            raise AuthError("SIWC 凭据文件不能使用硬链接。", code="storage_error")


def _restrict(path: Path, *, directory: bool = False) -> None:
    _check_path(path)
    if os.name == "nt":
        _windows_owner_acl(path, directory=directory)
    else:
        if path.stat().st_uid != os.getuid():
            raise AuthError("SIWC 凭据必须归当前系统用户所有。", code="storage_error")
        path.chmod(0o700 if directory else 0o600)


class CredentialStore:
    def __init__(self, root: Path) -> None:
        self.root = Path(os.path.abspath(root))
        self.path = self.root / ("credentials.dpapi" if os.name == "nt" else "credentials.json")

    def _prepare(self) -> None:
        _check_path(self.root)
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        _restrict(self.root, directory=True)

    @contextmanager
    def lock(self, name: str = "credentials", *, timeout: float = 30) -> Iterator[None]:
        """串行化同名操作，避免多个进程并发更新同一凭据。

        Args:
            name: 锁定的操作名，登录等待和凭据读写使用不同的锁。
            timeout: 最多等待锁的秒数。

        Yields:
            持锁期间可安全执行的操作范围。

        Raises:
            AuthError: 锁超时或无法访问受保护存储。
        """
        self._prepare()
        path = self.root / f"{name}.lock"
        key = os.path.normcase(str(path))
        with _LOCKS_GUARD:
            lock = _LOCKS.setdefault(key, threading.RLock())
        if not lock.acquire(timeout=timeout):
            raise AuthError("SIWC 凭据正由另一操作使用，请稍后再试。", code="auth_busy")
        stream = None
        acquired = False
        try:
            _check_path(path)
            fd = os.open(path, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
            stream = os.fdopen(fd, "r+b", buffering=0)
            _restrict(path)
            if os.fstat(fd).st_size == 0:
                stream.write(b"\0")
            deadline = time.monotonic() + timeout
            while True:
                try:
                    stream.seek(0)
                    if os.name == "nt":
                        import msvcrt

                        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                    else:
                        import fcntl

                        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    acquired = True
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise AuthError("另一个 SA 进程正在使用 SIWC 凭据，请稍后再试。", code="auth_busy") from None
                    time.sleep(0.05)
            yield
        except OSError:
            raise AuthError("无法访问 SIWC 受保护存储，已停止认证。", code="storage_error") from None
        finally:
            if stream:
                if acquired:
                    stream.seek(0)
                    if os.name == "nt":
                        import msvcrt

                        msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        import fcntl

                        fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
                stream.close()
            lock.release()

    def read(self) -> dict[str, object] | None:
        """在调用方持锁期间读取当前用户的凭据。

        Returns:
            解密和解析后的状态，文件不存在时返回 None。

        Raises:
            AuthError: 路径、编码、大小或文件内容不符合要求。
        """
        _check_path(self.path)
        try:
            if not self.path.exists():
                return None
            _restrict(self.path)
            if self.path.stat().st_size > 1024 * 1024:
                raise ValueError("size")
            value = self.path.read_bytes()
            if os.name == "nt":
                value = _dpapi(value, protect=False)
            result = json.loads(value)
            if not isinstance(result, dict) or result.get("version") != 1:
                raise ValueError("format")
            return result
        except (ValueError, OSError, UnicodeError):
            raise AuthError("SIWC 凭据文件损坏或无法读取，已停止使用。", code="storage_error") from None

    def write(self, value: dict[str, object]) -> None:
        """在调用方持锁期间原子替换受保护的本地凭据。

        Args:
            value: 需要完整保存的授权状态。

        Raises:
            AuthError: 无法安全保存新状态。
        """
        _check_path(self.path)
        raw = json.dumps(value, ensure_ascii=False).encode("utf-8")
        if os.name == "nt":
            raw = _dpapi(raw, protect=True)
        temp_path = None
        try:
            fd, temp = tempfile.mkstemp(prefix="credentials-", suffix=".tmp", dir=self.root)
            temp_path = Path(temp)
            with os.fdopen(fd, "wb") as stream:
                _restrict(temp_path)
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp_path, self.path)
            if os.name != "nt":
                directory_fd = os.open(self.root, os.O_RDONLY)
                try:
                    os.fsync(directory_fd)
                finally:
                    os.close(directory_fd)
        except OSError:
            raise AuthError("SIWC 凭据未能原子保存，已停止使用。", code="storage_error") from None
        finally:
            if temp_path:
                temp_path.unlink(missing_ok=True)
