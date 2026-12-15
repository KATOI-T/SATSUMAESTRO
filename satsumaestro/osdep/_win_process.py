"""Windows の子を子ごとの Job Object に入れ、子孫ごと止める（ctypes で Win32 を呼ぶ）。"""

from __future__ import annotations

import ctypes
import functools
import threading
import time
from collections.abc import Container, Iterable
from ctypes import c_int, c_int32, c_int64, c_size_t, c_uint32, c_uint64, c_void_p
from typing import Any

_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
_JOB_OBJECT_BASIC_ACCOUNTING_INFORMATION = 1
_JOB_OBJECT_BASIC_PROCESS_ID_LIST = 3
_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
_PROCESS_TERMINATE = 0x0001
_PROCESS_SET_QUOTA = 0x0100
_PROCESS_SUSPEND_RESUME = 0x0800
_SYNCHRONIZE = 0x00100000
_ERROR_MORE_DATA = 234
_ERROR_ACCESS_DENIED = 5
_WAIT_TIMEOUT = 0x102
# taskkill /F と同じ終了コード
_KILLED_EXIT_CODE = 1
# TerminateJobObject は止め終わるのを待たない。待たないと子孫が掴んだログを消せない
_STOP_WAIT_S = 2.0
# Job の中の pid を読む枠の、最初の大きさと上限
_PID_LIST_SIZE = 256
_PID_LIST_MAX = 65536


class _BasicLimit(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", c_int64),
        ("PerJobUserTimeLimit", c_int64),
        ("LimitFlags", c_uint32),
        ("MinimumWorkingSetSize", c_size_t),
        ("MaximumWorkingSetSize", c_size_t),
        ("ActiveProcessLimit", c_uint32),
        ("Affinity", c_size_t),
        ("PriorityClass", c_uint32),
        ("SchedulingClass", c_uint32),
    ]


class _IoCounters(ctypes.Structure):
    _fields_ = [
        (name, c_uint64)
        for name in (
            "ReadOperationCount",
            "WriteOperationCount",
            "OtherOperationCount",
            "ReadTransferCount",
            "WriteTransferCount",
            "OtherTransferCount",
        )
    ]


class _ExtendedLimit(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _BasicLimit),
        ("IoInfo", _IoCounters),
        ("ProcessMemoryLimit", c_size_t),
        ("JobMemoryLimit", c_size_t),
        ("PeakProcessMemoryUsed", c_size_t),
        ("PeakJobMemoryUsed", c_size_t),
    ]


class _Accounting(ctypes.Structure):
    _fields_ = [
        ("TotalUserTime", c_int64),
        ("TotalKernelTime", c_int64),
        ("ThisPeriodTotalUserTime", c_int64),
        ("ThisPeriodTotalKernelTime", c_int64),
        ("TotalPageFaultCount", c_uint32),
        ("TotalProcesses", c_uint32),
        ("ActiveProcesses", c_uint32),
        ("TotalTerminatedProcesses", c_uint32),
    ]


@functools.cache
def _pid_list_type(size: int) -> Any:
    """``size`` 個の pid が入る JOBOBJECT_BASIC_PROCESS_ID_LIST の型。"""

    class _PidList(ctypes.Structure):
        _fields_ = [
            ("NumberOfAssignedProcesses", c_uint32),
            ("NumberOfProcessIdsInList", c_uint32),
            ("ProcessIdList", c_size_t * size),
        ]

    return _PidList


class Job:
    """:func:`adopt` で作った Job（閉じた後にハンドルの値が使い回されても、閉じた印で見分ける）。"""

    __slots__ = ("handle", "closed")

    def __init__(self, handle: int) -> None:
        self.handle = handle
        self.closed = False


# 開いている Job。中の孫が終わるまで閉じない（閉じると KILL_ON_JOB_CLOSE で孫が止まる）
_open: list[Job] = []
_lock = threading.Lock()
_kernel32: Any = None
_ntdll: Any = None


def _k32() -> Any:
    global _kernel32
    if _kernel32 is None:
        k = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
        k.CreateJobObjectW.argtypes = [c_void_p, c_void_p]
        k.CreateJobObjectW.restype = c_void_p
        k.SetInformationJobObject.argtypes = [c_void_p, c_int, c_void_p, c_uint32]
        k.SetInformationJobObject.restype = c_int
        k.QueryInformationJobObject.argtypes = [c_void_p, c_int, c_void_p, c_uint32, c_void_p]
        k.QueryInformationJobObject.restype = c_int
        k.OpenProcess.argtypes = [c_uint32, c_int, c_uint32]
        k.OpenProcess.restype = c_void_p
        k.AssignProcessToJobObject.argtypes = [c_void_p, c_void_p]
        k.AssignProcessToJobObject.restype = c_int
        k.TerminateJobObject.argtypes = [c_void_p, c_uint32]
        k.TerminateJobObject.restype = c_int
        k.WaitForSingleObject.argtypes = [c_void_p, c_uint32]
        k.WaitForSingleObject.restype = c_uint32
        k.CloseHandle.argtypes = [c_void_p]
        k.CloseHandle.restype = c_int
        _kernel32 = k
    return _kernel32


def _nt() -> Any:
    global _ntdll
    if _ntdll is None:
        n = ctypes.WinDLL("ntdll")  # type: ignore[attr-defined]
        n.NtResumeProcess.argtypes = [c_void_p]
        n.NtResumeProcess.restype = c_int32
        _ntdll = n
    return _ntdll


def adopt(pid: int) -> Job:
    """止めて起こした ``pid`` の子を新しい Job に入れてから動かす（できなければ OSError）。"""
    k = _k32()
    _close_empty_jobs(k)
    access = _PROCESS_SET_QUOTA | _PROCESS_TERMINATE | _PROCESS_SUSPEND_RESUME
    proc = k.OpenProcess(access, 0, pid)
    if not proc:
        raise OSError(f"cannot open process {pid}")
    try:
        job = _new_job(k, proc)
        # Job の外では動かさない（親が先に終わった孫を止める手立てが無くなる）
        if job is None:
            raise OSError(f"cannot put process {pid} in a Job Object (error {_last_error()})")
        # 動き出す前に Job に入れたので、子が起こす孫もすべて Job に入る
        if _nt().NtResumeProcess(proc) != 0:
            _discard(k, job)
            raise OSError(f"cannot resume process {pid}")
    finally:
        k.CloseHandle(proc)
    return job


def _last_error() -> int:
    # ctypes.get_last_error は Windows にだけある
    return int(getattr(ctypes, "get_last_error", lambda: 0)())


def _discard(k: Any, job: Job) -> None:
    """``job`` を中ごと終わらせて閉じる（終わり切るのは待たない）。"""
    if _take(job):
        k.TerminateJobObject(job.handle, _KILLED_EXIT_CODE)
        k.CloseHandle(job.handle)


def _new_job(k: Any, proc: int) -> Job | None:
    """``proc`` を入れた新しい Job（作れなければ None）。"""
    job = k.CreateJobObjectW(None, None)
    if not job:
        return None
    info = _ExtendedLimit()
    # 落ちてハンドルが閉じても、子孫を残さない
    info.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    ok = k.SetInformationJobObject(
        job, _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION, ctypes.byref(info), ctypes.sizeof(info)
    ) and k.AssignProcessToJobObject(job, proc)
    if not ok:
        k.CloseHandle(job)
        return None
    made = Job(job)
    with _lock:
        _open.append(made)
    return made


def terminate(job: Job) -> bool:
    """``job`` を子孫ごと終わらせて閉じる（終わり切るまで待つので別のスレッドで呼ぶ）。"""
    if not _take(job):
        return False
    k = _k32()
    deadline = time.monotonic() + _STOP_WAIT_S
    seen: set[int] = set()
    try:
        # 開いた後に生まれた孫は待てないので、新しい物が無くなるまで読み直す
        while True:
            # Job の中の数は閉じ終わる前に減るので、終わり切ったかはプロセスそのもので見る
            members = _open_members(k, job.handle, seen)
            k.TerminateJobObject(job.handle, _KILLED_EXIT_CODE)
            if not members:
                break
            _wait_all(k, members.values(), deadline)
            seen.update(members)
            if time.monotonic() >= deadline:
                break
    finally:
        k.CloseHandle(job.handle)
    return True


def _wait_all(k: Any, handles: Iterable[int], deadline: float) -> None:
    """``handles`` のプロセスが終わるのを ``deadline`` まで待ち、ハンドルを閉じる。"""
    handles = list(handles)
    try:
        for handle in handles:
            k.WaitForSingleObject(handle, max(0, int((deadline - time.monotonic()) * 1000)))
    finally:
        for handle in handles:
            k.CloseHandle(handle)


def _take(job: Job) -> bool:
    """``job`` を開いている一覧から外し、閉じる役を引き受ける（もう外れていれば False）。"""
    with _lock:
        if job.closed:
            return False
        job.closed = True
        _open.remove(job)
    return True


def _open_members(k: Any, job: int, seen: Container[int] = ()) -> dict[int, int]:
    """``job`` の中の ``seen`` に無いプロセスを、終わるのを待てる権限で開く（pid → ハンドル）。"""
    opened: dict[int, int] = {}
    for pid in _member_pids(k, job):
        if pid not in seen and (handle := k.OpenProcess(_SYNCHRONIZE, 0, pid)):
            opened[pid] = handle
    return opened


def _member_pids(k: Any, job: int) -> list[int]:
    """``job`` の中のプロセスの pid（枠に入り切らなければ広げて読み直す）。"""
    size = _PID_LIST_SIZE
    while True:
        info = _pid_list_type(size)()
        # 入り切らずに失敗しても入った分は埋まる。ほかの失敗では数が 0 のまま
        got = k.QueryInformationJobObject(
            job, _JOB_OBJECT_BASIC_PROCESS_ID_LIST, ctypes.byref(info), ctypes.sizeof(info), None
        )
        more = not got and _last_error() == _ERROR_MORE_DATA
        assigned = info.NumberOfAssignedProcesses
        if size >= _PID_LIST_MAX or (assigned <= size and not more):
            count = min(info.NumberOfProcessIdsInList, size)
            return [info.ProcessIdList[i] for i in range(count)]
        # 読む間にも増えるので大きめに。数を埋めずに足りないと答える環境でも広げる
        size = min(max(assigned + 64, size * 2), _PID_LIST_MAX)


def running(job: Job) -> bool:
    """``job`` の中にまだ動いているプロセスがあるか（閉じたか読めなければ偽）。"""
    # 閉じる役を引き受けた側がハンドルを閉じるのは、この錠の外
    with _lock:
        return not job.closed and bool(_active_processes(_k32(), job.handle))


def alive(pid: int) -> bool:
    """``pid`` のプロセスが生きているか（開けない別の利用者のプロセスも数える）。"""
    k = _k32()
    proc = k.OpenProcess(_SYNCHRONIZE, 0, pid)
    if not proc:
        return _last_error() == _ERROR_ACCESS_DENIED
    try:
        return bool(k.WaitForSingleObject(proc, 0) == _WAIT_TIMEOUT)
    finally:
        k.CloseHandle(proc)


def _close_empty_jobs(k: Any) -> None:
    """中のプロセスが無くなった Job を閉じる（ハンドルを溜めない）。"""
    with _lock:
        jobs = list(_open)
    for job in jobs:
        if _active_processes(k, job.handle) == 0 and _take(job):
            k.CloseHandle(job.handle)


def _active_processes(k: Any, job: int) -> int | None:
    """``job`` の中で動いているプロセスの数（読めなければ None）。"""
    info = _Accounting()
    got = k.QueryInformationJobObject(
        job, _JOB_OBJECT_BASIC_ACCOUNTING_INFORMATION, ctypes.byref(info), ctypes.sizeof(info), None
    )
    return int(info.ActiveProcesses) if got else None
