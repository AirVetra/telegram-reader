"""The limits of the attachment reader on Windows (spec 036, technical spec 2.5).

The child puts itself into an unnamed job object with a CPU time limit, a memory limit and no
second process, and then gives up the handle, so it cannot change the limits later. The parent
cannot do this: in a virtual environment `python.exe` may be a launcher, and the interpreter
that reads the file is its child. "Kill on close" is not set.
https://learn.microsoft.com/en-us/windows/win32/procthread/job-objects
"""

import ctypes
import sys
from typing import Any

_EXTENDED_LIMIT_INFORMATION = 9  # JOBOBJECTINFOCLASS
_PROCESS_TIME = 0x00000002
_ACTIVE_PROCESS = 0x00000008
_PROCESS_MEMORY = 0x00000100
_TICKS_PER_SECOND = 10_000_000  # the CPU time limit counts in 100 ns


class NoLimits(Exception):
    """The limits could not be set, so the file must not be read."""


class BasicLimits(ctypes.Structure):
    """JOBOBJECT_BASIC_LIMIT_INFORMATION."""

    _fields_ = [
        ("per_process_user_time", ctypes.c_int64),
        ("per_job_user_time", ctypes.c_int64),
        ("limit_flags", ctypes.c_uint32),
        ("minimum_working_set", ctypes.c_size_t),
        ("maximum_working_set", ctypes.c_size_t),
        ("active_process_limit", ctypes.c_uint32),
        ("affinity", ctypes.c_size_t),
        ("priority_class", ctypes.c_uint32),
        ("scheduling_class", ctypes.c_uint32),
    ]


class ExtendedLimits(ctypes.Structure):
    """JOBOBJECT_EXTENDED_LIMIT_INFORMATION."""

    _fields_ = [
        ("basic", BasicLimits),
        ("io_counters", ctypes.c_uint64 * 6),
        ("process_memory_limit", ctypes.c_size_t),
        ("job_memory_limit", ctypes.c_size_t),
        ("peak_process_memory", ctypes.c_size_t),
        ("peak_job_memory", ctypes.c_size_t),
    ]


def kernel32() -> Any:
    """`kernel32` with the types of the calls used here."""
    if sys.platform != "win32":
        raise NoLimits("not Windows")
    from ctypes import wintypes

    dll = ctypes.WinDLL("kernel32", use_last_error=True)
    handle, flag, size = wintypes.HANDLE, wintypes.BOOL, wintypes.DWORD
    dll.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    dll.CreateJobObjectW.restype = handle
    dll.SetInformationJobObject.argtypes = [handle, ctypes.c_int, ctypes.c_void_p, size]
    dll.SetInformationJobObject.restype = flag
    dll.GetCurrentProcess.argtypes = []
    dll.GetCurrentProcess.restype = handle
    dll.AssignProcessToJobObject.argtypes = [handle, handle]
    dll.AssignProcessToJobObject.restype = flag
    dll.CloseHandle.argtypes = [handle]
    dll.CloseHandle.restype = flag
    return dll


def limit_self(dll: Any, *, cpu_seconds: int, memory_bytes: int) -> None:
    """Put this process into a job with the limits; `NoLimits` if any step fails."""
    job = dll.CreateJobObjectW(None, None)
    if not job:
        raise NoLimits("CreateJobObjectW")
    info = ExtendedLimits()
    info.basic.limit_flags = _PROCESS_TIME | _ACTIVE_PROCESS | _PROCESS_MEMORY
    info.basic.per_process_user_time = cpu_seconds * _TICKS_PER_SECOND
    info.basic.active_process_limit = 1
    info.process_memory_limit = memory_bytes
    try:
        if not dll.SetInformationJobObject(
            job, _EXTENDED_LIMIT_INFORMATION, ctypes.byref(info), ctypes.sizeof(info)
        ):
            raise NoLimits("SetInformationJobObject")
        if not dll.AssignProcessToJobObject(job, dll.GetCurrentProcess()):
            raise NoLimits("AssignProcessToJobObject")
    finally:
        closed = dll.CloseHandle(job)
    if not closed:
        raise NoLimits("CloseHandle")
