"""Windows 下以每轮独占的 Job Object 管理 Agent 及其派生的进程。"""

from __future__ import annotations

import ctypes
import os
import secrets
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from ctypes import wintypes
from pathlib import Path

_JOB_OBJECT_ASSIGN_PROCESS = 0x0001
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
_ERROR_ALREADY_EXISTS = 183


class _JobLimits(ctypes.Structure):
    """winnt.h 的 JOBOBJECT_EXTENDED_LIMIT_INFORMATION，按原生指针宽度对齐。"""

    _fields_ = [
        ("time_limits", ctypes.c_int64 * 2),
        ("limit_flags", wintypes.DWORD),
        ("working_set_sizes", ctypes.c_size_t * 2),
        ("process_limit", wintypes.DWORD),
        ("affinity", ctypes.c_size_t),
        ("priority", wintypes.DWORD),
        ("scheduling", wintypes.DWORD),
        ("io_counters", ctypes.c_uint64 * 6),
        ("memory_limits", ctypes.c_size_t * 4),
    ]


if os.name == "nt":
    _kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel.CreateJobObjectW.argtypes = (wintypes.LPVOID, wintypes.LPCWSTR)
    _kernel.CreateJobObjectW.restype = wintypes.HANDLE
    _kernel.OpenJobObjectW.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR)
    _kernel.OpenJobObjectW.restype = wintypes.HANDLE
    _kernel.GetCurrentProcess.restype = wintypes.HANDLE
    _kernel.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
    _kernel.SetInformationJobObject.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD)
    _kernel.CloseHandle.argtypes = (wintypes.HANDLE,)


@contextmanager
def agent_command(command: tuple[str, ...]) -> Iterator[tuple[str, ...]]:
    """Windows 由宿主独占 Job 生命周期，其他平台直接在独立会话中启动程序。"""
    if os.name != "nt":
        yield command
        return
    name = "Local\\SA-ACP-" + secrets.token_hex(24)
    ctypes.set_last_error(0)
    job = _kernel.CreateJobObjectW(None, name)
    if not job:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        if ctypes.get_last_error() == _ERROR_ALREADY_EXISTS:
            raise OSError("ACP Job 已存在")
        limits = _JobLimits(limit_flags=_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE)
        if not _kernel.SetInformationJobObject(
            job, _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION, ctypes.byref(limits), ctypes.sizeof(limits)
        ):
            raise ctypes.WinError(ctypes.get_last_error())
        yield (sys.executable, "-I", "-S", "-B", str(Path(__file__).resolve()), name, *command)
    finally:
        _kernel.CloseHandle(job)


def _launch(name: str, command: list[str]) -> int:
    """只把启动器自身加入指定 Job，确保 Agent 生成任何子进程前已继承该 Job。"""
    job = _kernel.OpenJobObjectW(_JOB_OBJECT_ASSIGN_PROCESS, False, name)
    if not job:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        if not _kernel.AssignProcessToJobObject(job, _kernel.GetCurrentProcess()):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        # 仅 SA 持有长期句柄，宿主崩溃时也能触发 KILL_ON_JOB_CLOSE。
        _kernel.CloseHandle(job)
    with subprocess.Popen(
        command, stdin=sys.stdin, stdout=sys.stdout, stderr=sys.stderr, creationflags=subprocess.CREATE_NO_WINDOW
    ) as agent:
        sys.stdin.close()
        sys.stdout.close()
        return agent.wait()


if __name__ == "__main__" and os.name == "nt":
    sys.exit(_launch(sys.argv[1], sys.argv[2:]))
