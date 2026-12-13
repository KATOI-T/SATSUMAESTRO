"""子プロセスの切り離し・子孫ごとの停止・実行ファイルの解決。"""

from __future__ import annotations

import asyncio
import importlib
import ntpath
import os
import shutil
import signal
import weakref
from collections.abc import Mapping, Sequence
from pathlib import PureWindowsPath
from typing import TYPE_CHECKING, Any

from satsumaestro.osdep.host import Host, current_host
from satsumaestro.osdep.proctext import has_console

if TYPE_CHECKING:
    from satsumaestro.osdep._win_process import Job

CREATE_SUSPENDED = 0x00000004
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_NO_WINDOW = 0x08000000
_DEFAULT_PATHEXT = ".COM;.EXE;.BAT;.CMD"
# .BAT・.CMD は CreateProcess が cmd.exe 経由で動かし、引数の引用が安全でない
_DIRECT_EXTS = (".com", ".exe")
_TASKKILL_TIMEOUT_S = 10.0
# The largest process ID a pid_t holds. os.kill raises above it and Windows cuts the value down
_PID_MAX = 2**31 - 1
# 子 → その子を入れた Job。pid は子が終わると使い回されるので、子の Process の物で引く
_jobs: weakref.WeakKeyDictionary[asyncio.subprocess.Process, Job] = weakref.WeakKeyDictionary()


def isolate_kwargs(host: Host | None = None) -> dict[str, Any]:
    """子を親から切り離して起こす引数（:func:`kill_tree` の前提。起こした直後に :func:`adopt`）。"""
    if (host or current_host()).is_windows:
        # 止めて起こし、adopt が Job に入れてから動かす。コンソールの無い親からは窓を出さない
        flags = CREATE_NEW_PROCESS_GROUP | CREATE_SUSPENDED | _no_window_flag()
        return {"creationflags": flags}
    return {"start_new_session": True}


def _no_window_flag() -> int:
    # コンソールの無い親（IDE など）から起こす子は、新しい窓を開く
    return 0 if has_console() else CREATE_NO_WINDOW


def foreground_kwargs(host: Host | None = None) -> dict[str, Any]:
    """前景の bash を起こす引数。POSIX は端末の Ctrl+C が子にも届くよう切り離さない。"""
    host = host or current_host()
    return isolate_kwargs(host) if host.is_windows else {}


def adopt(proc: asyncio.subprocess.Process, host: Host | None = None) -> None:
    """起こした直後の ``proc`` を Windows では Job に入れて動かす（できなければ止めて OSError）。"""
    if not (host or current_host()).is_windows:
        return
    try:
        job = _win().adopt(proc.pid)
    except OSError:
        # 動かせなかった子を、止まったまま残さない
        try:
            proc.kill()
        except ProcessLookupError:
            pass
        raise
    _jobs[proc] = job


def tree_running(proc: asyncio.subprocess.Process, host: Host | None = None) -> bool:
    """``proc`` か、Windows では同じ Job に入った子孫が、まだ動いているか。"""
    if proc.returncode is None:
        return True
    if not (host or current_host()).is_windows:
        return False
    job = _jobs.get(proc)
    return job is not None and bool(_win().running(job))


def process_alive(pid: int, host: Host | None = None) -> bool:
    """番号 ``pid`` のプロセスが生きているか（Windows では os.kill を使わない）。"""
    if not 0 < pid <= _PID_MAX:
        return False
    if (host or current_host()).is_windows:
        return bool(_win().alive(pid))
    try:
        os.kill(pid, 0)
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _win() -> Any:
    # Windows の実装は別のファイル。POSIX の分岐からは読まない
    return importlib.import_module("satsumaestro.osdep._win_process")


async def kill_tree(proc: asyncio.subprocess.Process, host: Host | None = None) -> None:
    """:func:`isolate_kwargs` で起こした ``proc`` を子孫ごと止め、``wait`` で回収する。"""
    if (host or current_host()).is_windows:
        await _kill_tree_windows(proc)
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


async def _kill_tree_windows(proc: asyncio.subprocess.Process) -> None:
    """taskkill /T で子から辿れる子孫を止め、Job ごと終わらせる（親が先に終わった孫も）。"""
    try:
        # 終わった子の pid は使い回され得るので、taskkill は子が生きている間だけ
        if proc.returncode is None:
            await _taskkill_tree(proc.pid)
    except OSError:
        pass
    finally:
        # どちらの待ちの途中で取り消されても、Job は終わらせ、子は回収する
        try:
            await _end_job(proc)
        finally:
            await _kill_child(proc)


async def _end_job(proc: asyncio.subprocess.Process) -> None:
    job = _jobs.pop(proc, None)
    if job is None:
        return
    try:
        # 中が終わり切るまで待つので別のスレッドで（終了中の実行器は RuntimeError）
        await asyncio.to_thread(_win().terminate, job)
    except (OSError, RuntimeError):
        pass


async def _taskkill_tree(pid: int) -> None:
    """System32 の taskkill で ``/PID pid /T /F`` を送る（失敗は無視する）。"""
    root = os.environ.get("SystemRoot", "")
    if not root or not PureWindowsPath(root).is_absolute():
        return
    taskkill = ntpath.join(root, "System32", "taskkill.exe")
    try:
        killer = await asyncio.create_subprocess_exec(
            taskkill,
            "/PID",
            str(pid),
            "/T",
            "/F",
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
            creationflags=_no_window_flag(),
        )
    except OSError:
        return
    try:
        await asyncio.wait_for(killer.wait(), timeout=_TASKKILL_TIMEOUT_S)
    except TimeoutError:
        pass
    finally:
        # 時間切れでも取り消されても、taskkill を残さない
        if killer.returncode is None:
            await _kill_child(killer)


def resolve_executable(
    name: str, host: Host | None = None, environ: Mapping[str, str] | None = None
) -> str | None:
    """名前で起こす実行ファイルを、起動に渡す形にする。見つからなければ None。"""
    if not (host or current_host()).is_windows:
        return name
    return _find_on_path(name, os.environ if environ is None else environ, scripts=False)


def which(name: str, host: Host | None = None, path: str | None = None) -> str | None:
    """``name`` の実行ファイルの場所（Windows は :func:`resolve_executable` と同じ探し方）。"""
    if not (host or current_host()).is_windows:
        return shutil.which(name, path=path)
    return _find_on_path(name, _search_env(path), scripts=False)


def launch_argv(
    argv: Sequence[str], host: Host | None = None, path: str | None = None
) -> list[str] | None:
    """設定や既定の固定のコマンド（LSP のサーバ）を起動に渡す形にする。見つからなければ None。"""
    if not argv:
        return None
    if not (host or current_host()).is_windows:
        return list(argv) if shutil.which(argv[0], path=path) else None
    # npm で入れたサーバの実体は .cmd。引数はモデルの文字列ではないので .BAT・.CMD も返す
    found = _find_on_path(argv[0], _search_env(path), scripts=True)
    return [found, *argv[1:]] if found else None


def _search_env(path: str | None) -> Mapping[str, str]:
    # 探す PATH だけを替える（拡張子は親の PATHEXT）
    if path is None:
        return os.environ
    return {"PATH": path, "PATHEXT": os.environ.get("PATHEXT", "")}


def _find_on_path(name: str, env: Mapping[str, str], *, scripts: bool) -> str | None:
    for candidate in path_candidates(name, env.get("PATH", ""), env.get("PATHEXT", "")):
        if not scripts and not candidate.lower().endswith(_DIRECT_EXTS):
            continue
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
