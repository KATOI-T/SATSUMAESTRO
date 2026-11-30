"""子プロセスの切り離し・子孫ごとの停止・実行ファイルの解決。"""

from __future__ import annotations

import asyncio
import ntpath
import os
import signal
from collections.abc import Mapping
from pathlib import PureWindowsPath
from typing import Any

from satsumaestro.osdep.host import Host, current_host

CREATE_NEW_PROCESS_GROUP = 0x00000200
_DEFAULT_PATHEXT = ".COM;.EXE;.BAT;.CMD"


def isolate_kwargs(host: Host | None = None) -> dict[str, Any]:
    """子を親から切り離して起こす引数（:func:`kill_tree` の前提）。"""
    if (host or current_host()).is_windows:
        return {"creationflags": CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}


def foreground_kwargs(host: Host | None = None) -> dict[str, Any]:
    """前景の bash を起こす引数。POSIX は端末の Ctrl+C が子にも届くよう切り離さない。"""
    host = host or current_host()
    return isolate_kwargs(host) if host.is_windows else {}


async def kill_tree(proc: asyncio.subprocess.Process, host: Host | None = None) -> None:
    """:func:`isolate_kwargs` で起こした ``proc`` を子孫ごと止め、``wait`` で回収する。"""
    if (host or current_host()).is_windows:
        await _kill_child(proc)
        return
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except (ProcessLookupError, PermissionError, AttributeError, OSError):
        try:
            proc.kill()
        except ProcessLookupError:
            pass
    try:
        await proc.wait()
    except ProcessLookupError:
        pass


async def terminate_tree(
    proc: asyncio.subprocess.Process, *, grace_s: float, host: Host | None = None
) -> None:
    """終了を頼み、``grace_s`` 秒待っても残っていれば :func:`kill_tree` で止める。"""
    host = host or current_host()
    if host.is_windows:
        await kill_tree(proc, host)
        return
    if proc.returncode is not None:
        return
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
    except (ProcessLookupError, PermissionError, AttributeError, OSError):
        try:
            proc.terminate()
        except ProcessLookupError:
            return
    try:
        await asyncio.wait_for(proc.wait(), timeout=grace_s)
    except TimeoutError:
        await kill_tree(proc, host)


async def kill_foreground(proc: asyncio.subprocess.Process, host: Host | None = None) -> None:
    """:func:`foreground_kwargs` で起こした ``proc`` を止めて回収する。"""
    host = host or current_host()
    if host.is_windows:
        await kill_tree(proc, host)
        return
    await _kill_child(proc)


async def _kill_child(proc: asyncio.subprocess.Process) -> None:
    # 終了の直後でも ProcessLookupError で呼び出し側の例外を上書きしない。
    try:
        proc.kill()
    except ProcessLookupError:
        pass
    await proc.wait()


def resolve_executable(
    name: str, host: Host | None = None, environ: Mapping[str, str] | None = None
) -> str | None:
    """名前で起こす実行ファイルを、起動に渡す形にする。見つからなければ None。"""
    if not (host or current_host()).is_windows:
        return name
    env = os.environ if environ is None else environ
    for candidate in path_candidates(name, env.get("PATH", ""), env.get("PATHEXT", "")):
        if os.path.isfile(candidate):
            return candidate
    return None


def path_candidates(name: str, path: str, pathext: str) -> list[str]:
    """``name`` を探す候補（PATH の項目の順 × 拡張子の順）。"""
    # 作業場所の git.exe を走らせないよう、カレントと相対の PATH の項目は探さない。
    if "/" in name or "\\" in name:
        return [name] if PureWindowsPath(name).is_absolute() else []
    exts = [ext for ext in (pathext or _DEFAULT_PATHEXT).split(";") if ext]
    has_ext = any(name.lower().endswith(ext.lower()) for ext in exts)
    files = [name] if has_ext else [name + ext for ext in exts]
    dirs = (entry.strip().strip('"') for entry in path.split(";"))
    return [
        ntpath.join(d, f) for d in dirs if d and PureWindowsPath(d).is_absolute() for f in files
    ]
