"""Atomic owner-only credential storage and cross-process token rotation locks."""

import ctypes
import json
import os
import stat
import tempfile
import threading
import time
from contextlib import contextmanager
from ctypes import wintypes
from pathlib import Path

from .errors import AuthError


_LOCKS: dict[str, threading.RLock] = {}
_LOCKS_GUARD = threading.Lock()


class _Blob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.c_void_p)]


def _dpapi(value: bytes, *, protect: bool) -> bytes:
    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    fn = crypt.CryptProtectData if protect else crypt.CryptUnprotectData
    fn.argtypes = [ctypes.POINTER(_Blob), ctypes.c_void_p, ctypes.POINTER(_Blob),
                   ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_Blob)]
    fn.restype = wintypes.BOOL
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    source = ctypes.create_string_buffer(value)
    input_blob = _Blob(len(value), ctypes.addressof(source))
    output_blob = _Blob()
    try:
        # Current-user DPAPI; explicitly forbid interactive OS prompts.
        if not fn(ctypes.byref(input_blob), None, None, None, None, 1, ctypes.byref(output_blob)):
            raise AuthError("无法保护或读取 SIWC 凭据，请使用保存凭据的系统用户。", code="storage_error")
        return ctypes.string_at(output_blob.data, output_blob.size)
    finally:
        ctypes.memset(source, 0, len(source))
        if output_blob.data:
            ctypes.memset(output_blob.data, 0, output_blob.size)
            kernel.LocalFree(output_blob.data)


def _windows_owner_acl(path: Path, *, directory: bool) -> None:
    """Replace inherited ACL with current-user full access, including descendants."""
    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    advapi.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    advapi.OpenProcessToken.restype = wintypes.BOOL
    advapi.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                          wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    advapi.GetTokenInformation.restype = wintypes.BOOL
    advapi.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
    advapi.ConvertSidToStringSidW.restype = wintypes.BOOL
    advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p]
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
    """Do not follow symlinks, Windows junctions, or hard-linked credential files."""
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
    def __init__(self, root: Path):
        self.root = Path(os.path.abspath(root))
        self.path = self.root / ("credentials.dpapi" if os.name == "nt" else "credentials.json")

    def _prepare(self) -> None:
        _check_path(self.root)
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        _restrict(self.root, directory=True)

    @contextmanager
    def lock(self, name: str = "credentials", *, timeout: float = 30):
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

    def read(self) -> dict | None:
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

    def write(self, value: dict) -> None:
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
