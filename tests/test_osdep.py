"""OS で変わる処理の部品（osdep）。POSIX は部品に移す前と同じ引数で起こし、同じ範囲を止める。"""

from __future__ import annotations

import asyncio
import os
import platform
import signal
from pathlib import Path
from typing import Any, cast

import pytest

from satsumaestro.config.models import HookConfig
from satsumaestro.hooks import runner as runner_mod
from satsumaestro.hooks.runner import HookRunner
from satsumaestro.osdep import process as process_mod
from satsumaestro.osdep.host import Host, current_host
from satsumaestro.osdep.process import (
    CREATE_NEW_PROCESS_GROUP,
    foreground_kwargs,
    isolate_kwargs,
    kill_foreground,
    kill_tree,
    resolve_executable,
    terminate_tree,
)
from satsumaestro.osdep.shell import POSIX_SHELL, ShellNotFoundError, current_shell
from satsumaestro.tools.base import ToolContext
from satsumaestro.tools.builtins import bash as bash_mod
from satsumaestro.tools.builtins.bash import Bash
from satsumaestro.util import proc as proc_mod
from satsumaestro.util.proc import BackgroundProcessRegistry

POSIX = Host("posix", "arm64")
WINDOWS = Host("windows", "AMD64")


class _FakeProc:
    """kill・terminate・wait の呼び出しを数える子。"""

    def __init__(self, *, exited: bool = False) -> None:
        self.pid = 999_999
        self.returncode: int | None = 0 if exited else None
        self.calls: list[str] = []

    def kill(self) -> None:
        self.calls.append("kill")
        self.returncode = -9

    def terminate(self) -> None:
        self.calls.append("terminate")

    async def wait(self) -> int:
        self.calls.append("wait")
        return self.returncode or 0


def _as_proc(fake: _FakeProc) -> asyncio.subprocess.Process:
    return cast(asyncio.subprocess.Process, fake)


@pytest.fixture
def no_group_signals(monkeypatch: pytest.MonkeyPatch) -> list[tuple[int, int]]:
    """プロセスグループへのシグナルを記録だけにする（REPL のグループを誤って止めない）。"""
    sent: list[tuple[int, int]] = []
    # Windows に os.killpg は無い。足してでも記録にし、Windows の分岐が使わないことを見る。
    monkeypatch.setattr(
        process_mod.os, "killpg", lambda pgid, sig: sent.append((pgid, sig)), raising=False
    )
    return sent


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


# ── host・shell ──


def test_current_host_is_this_machine() -> None:
    host = current_host()
    assert host.kind == ("windows" if os.name == "nt" else "posix")
    assert host.machine == platform.machine()
    assert not POSIX.is_windows and WINDOWS.is_windows


def test_posix_shell_runs_sh_with_c() -> None:
    assert current_shell(POSIX) is POSIX_SHELL
    assert POSIX_SHELL.argv("echo 'a b'") == ["/bin/sh", "-c", "echo 'a b'"]
    assert (POSIX_SHELL.dialect, POSIX_SHELL.name) == ("posix", "sh")


def test_windows_shell_is_not_found_as_a_spawn_failure() -> None:
    # 起動の失敗（OSError）として扱われ、フック・bash の既存の失敗の経路に乗る。
    with pytest.raises(ShellNotFoundError) as caught:
        current_shell(WINDOWS)
    assert isinstance(caught.value, OSError)


# ── 起こす引数 ──


def test_isolate_kwargs_per_host() -> None:
    assert isolate_kwargs(POSIX) == {"start_new_session": True}
    assert isolate_kwargs(WINDOWS) == {"creationflags": CREATE_NEW_PROCESS_GROUP}
    assert CREATE_NEW_PROCESS_GROUP == 0x200


def test_foreground_is_isolated_only_on_windows() -> None:
    assert foreground_kwargs(POSIX) == {}
    assert foreground_kwargs(WINDOWS) == {"creationflags": CREATE_NEW_PROCESS_GROUP}


# ── 止め方（POSIX は実際の子で） ──


@pytest.mark.posix_only
async def test_kill_tree_stops_the_grandchild() -> None:
    proc = await asyncio.create_subprocess_exec(
        *POSIX_SHELL.argv("sleep 30 & echo $!; wait"),
        stdout=asyncio.subprocess.PIPE,
        **isolate_kwargs(POSIX),
    )
    assert proc.stdout is not None
    grandchild = int((await proc.stdout.readline()).decode())
    assert _alive(grandchild)
    await kill_tree(proc, POSIX)
    assert proc.returncode == -signal.SIGKILL
    for _ in range(100):
        if not _alive(grandchild):
            break
        await asyncio.sleep(0.02)
    assert not _alive(grandchild)


@pytest.mark.posix_only
async def test_terminate_tree_asks_first_then_kills() -> None:
    polite = await asyncio.create_subprocess_exec(
        *POSIX_SHELL.argv("sleep 30"), **isolate_kwargs(POSIX)
    )
    await terminate_tree(polite, grace_s=5, host=POSIX)
    assert polite.returncode == -signal.SIGTERM

    stubborn = await asyncio.create_subprocess_exec(
        *POSIX_SHELL.argv("trap '' TERM; sleep 30"), **isolate_kwargs(POSIX)
    )
    await asyncio.sleep(0.1)  # trap を張り終えるまで待つ
    await terminate_tree(stubborn, grace_s=0.2, host=POSIX)
    assert stubborn.returncode == -signal.SIGKILL


async def test_terminate_tree_skips_a_child_that_already_exited(
    no_group_signals: list[tuple[int, int]],
) -> None:
    fake = _FakeProc(exited=True)
    await terminate_tree(_as_proc(fake), grace_s=1, host=POSIX)
    assert fake.calls == [] and no_group_signals == []


async def test_kill_foreground_stops_only_the_child_on_posix(
    no_group_signals: list[tuple[int, int]],
) -> None:
    # 前景の子は REPL と同じグループにいる。グループへ送ると REPL ごと止まる。
    fake = _FakeProc()
    await kill_foreground(_as_proc(fake), POSIX)
    assert fake.calls == ["kill", "wait"]
    assert no_group_signals == []


async def test_kill_foreground_keeps_the_callers_exception_after_exit() -> None:
    class _Exited(_FakeProc):
        def kill(self) -> None:
            raise ProcessLookupError

    fake = _Exited()
    await kill_foreground(_as_proc(fake), POSIX)
    assert fake.calls == ["wait"]


# ── 止め方（Windows の分岐） ──


async def test_windows_kill_tree_does_not_use_process_groups(
    no_group_signals: list[tuple[int, int]],
) -> None:
    fake = _FakeProc()
    await kill_tree(_as_proc(fake), WINDOWS)
    assert fake.calls == ["kill", "wait"]
    assert no_group_signals == []


async def test_windows_terminate_tree_kills_without_a_grace_period(
    no_group_signals: list[tuple[int, int]],
) -> None:
    fake = _FakeProc()
    await terminate_tree(_as_proc(fake), grace_s=60, host=WINDOWS)
    assert fake.calls == ["kill", "wait"]
    assert no_group_signals == []


async def test_windows_kill_foreground_stops_the_tree(
    no_group_signals: list[tuple[int, int]],
) -> None:
    fake = _FakeProc()
    await kill_foreground(_as_proc(fake), WINDOWS)
    assert fake.calls == ["kill", "wait"]


# ── 実行ファイルの解決 ──


def test_posix_passes_the_name_through() -> None:
    assert resolve_executable("git", POSIX) == "git"
    assert resolve_executable("no-such-tool-satsuma", POSIX) == "no-such-tool-satsuma"


@pytest.fixture
def tried(monkeypatch: pytest.MonkeyPatch) -> tuple[list[str], set[str]]:
    """Windows のパスで在るかを見た順と、在ることにするファイルの集合。"""
    seen: list[str] = []
    present: set[str] = set()

    def isfile(path: str) -> bool:
        seen.append(path)
        return path in present

    monkeypatch.setattr(process_mod.os.path, "isfile", isfile)
    return seen, present


_WIN_ENV = {
    "PATH": r'.;bin;\tools;C:\Git\cmd;;"C:\Program Files\nodejs"',
    "PATHEXT": ".COM;.EXE",
}


def test_windows_searches_absolute_path_entries_with_pathext(
    tried: tuple[list[str], set[str]],
) -> None:
    seen, present = tried
    present.add(r"C:\Program Files\nodejs\node.EXE")
    assert resolve_executable("node", WINDOWS, _WIN_ENV) == r"C:\Program Files\nodejs\node.EXE"
    # カレントディレクトリ（.）・相対の項目・ドライブの無い項目は探さない。
    assert seen == [
        r"C:\Git\cmd\node.COM",
        r"C:\Git\cmd\node.EXE",
        r"C:\Program Files\nodejs\node.COM",
        r"C:\Program Files\nodejs\node.EXE",
    ]


def test_windows_name_with_an_extension_is_tried_as_is(
    tried: tuple[list[str], set[str]],
) -> None:
    seen, _ = tried
    assert resolve_executable("git.exe", WINDOWS, _WIN_ENV) is None
    assert seen == [r"C:\Git\cmd\git.exe", r"C:\Program Files\nodejs\git.exe"]


def test_windows_paths_with_separators_are_not_searched(
    tried: tuple[list[str], set[str]],
) -> None:
    seen, present = tried
    present.add(r"C:\Git\cmd\git.exe")
    assert resolve_executable(r".\git.exe", WINDOWS, _WIN_ENV) is None
    assert resolve_executable("tools/git.exe", WINDOWS, _WIN_ENV) is None
    assert seen == []
    assert resolve_executable(r"C:\Git\cmd\git.exe", WINDOWS, _WIN_ENV) == r"C:\Git\cmd\git.exe"


def test_windows_uses_the_default_pathext(tried: tuple[list[str], set[str]]) -> None:
    seen, _ = tried
    assert resolve_executable("git", WINDOWS, {"PATH": r"C:\Git\cmd"}) is None
    assert seen == [rf"C:\Git\cmd\git{ext}" for ext in (".COM", ".EXE", ".BAT", ".CMD")]


# ── 呼ぶ側が部品を通ること（POSIX は移す前と同じ引数） ──


@pytest.fixture
def spawned(monkeypatch: pytest.MonkeyPatch) -> list[tuple[tuple[Any, ...], dict[str, Any]]]:
    """``asyncio.create_subprocess_exec`` に渡った引数を記録し、本物を起こす。"""
    calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
    real = asyncio.create_subprocess_exec

    async def spy(*args: Any, **kwargs: Any) -> asyncio.subprocess.Process:
        calls.append((args, kwargs))
        return await real(*args, **kwargs)

    for module in (bash_mod, proc_mod, runner_mod):
        monkeypatch.setattr(module.asyncio, "create_subprocess_exec", spy)
    return calls


async def test_foreground_bash_runs_sh_in_the_same_group(
    tool_ctx: ToolContext, spawned: list[tuple[tuple[Any, ...], dict[str, Any]]]
) -> None:
    res = await Bash().run(Bash.Input(command="echo hi"), tool_ctx)
    assert res.output.strip() == "hi"
    args, kwargs = spawned[0]
    assert args == ("/bin/sh", "-c", "echo hi")
    assert "start_new_session" not in kwargs and "creationflags" not in kwargs


async def test_background_bash_runs_sh_in_a_new_session(
    tmp_path: Path, spawned: list[tuple[tuple[Any, ...], dict[str, Any]]]
) -> None:
    registry = BackgroundProcessRegistry(tmp_path / "logs")
    task = await registry.spawn("echo hi", cwd=tmp_path, env=dict(os.environ))
    await task.proc.wait()
    args, kwargs = spawned[0]
    assert args == ("/bin/sh", "-c", "echo hi")
    assert kwargs["start_new_session"] is True
    await registry.aclose()


async def test_hook_runs_through_sh_in_a_new_session(
    tmp_path: Path, spawned: list[tuple[tuple[Any, ...], dict[str, Any]]]
) -> None:
    # create_subprocess_shell と同じ /bin/sh -c で読まれる（フックの書き方は変わらない）。
    command = 'cat >/dev/null; printf \'{"feedback": "ok"}\''
    out = await HookRunner(HookConfig(), tmp_path)._run(command, {"x": 1})
    assert out == {"feedback": "ok"}
    args, kwargs = spawned[0]
    assert args == ("/bin/sh", "-c", command)
    assert kwargs["start_new_session"] is True
