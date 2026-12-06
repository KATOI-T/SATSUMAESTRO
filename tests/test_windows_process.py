"""Windows で bash とフックを Git Bash で動かし、子孫ごと止める（実機だけの試験は on_windows）。"""

from __future__ import annotations

import asyncio
import ctypes
import os
import shlex
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from satsumaestro.config.models import HookConfig
from satsumaestro.engine.events import ToolUse
from satsumaestro.hooks import runner as runner_mod
from satsumaestro.hooks.runner import HookRunner
from satsumaestro.osdep import _win_process as win_process
from satsumaestro.osdep import process as process_mod
from satsumaestro.osdep import proctext as proctext_mod
from satsumaestro.osdep import shell as shell_mod
from satsumaestro.osdep.host import Host
from satsumaestro.osdep.process import (
    CREATE_NEW_PROCESS_GROUP,
    CREATE_NO_WINDOW,
    CREATE_SUSPENDED,
    adopt,
    isolate_kwargs,
    kill_tree,
    terminate_tree,
)
from satsumaestro.osdep.proctext import (
    console_codepage,
    decode_output,
    has_console,
    readable_length,
    tail_start,
)
from satsumaestro.osdep.shell import (
    COMMAND_ENV,
    GIT_BASH_ENV,
    GitBashLookup,
    ShellNotFoundError,
    WindowsShellLookup,
    current_shell,
    git_bash_shell,
)
from satsumaestro.security import sandbox as sandbox_mod
from satsumaestro.security.sandbox import Isolation, bash_environment
from satsumaestro.security.secret_env import strip_secret_env
from satsumaestro.tools.base import ToolContext, ToolResult
from satsumaestro.tools.builtins.bash import Bash
from satsumaestro.util import proc as proc_mod
from satsumaestro.util.proc import BackgroundProcessRegistry, BackgroundTask

WINDOWS = Host("windows", "AMD64")
POSIX = Host("posix", "arm64")
GIT = r"C:\Program Files\Git"

on_windows = pytest.mark.skipif(os.name != "nt", reason="Windows の実機だけ")


# ── Windows で使うシェル ──


@pytest.fixture
def no_cached_shell(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shell_mod, "_found_git_bash", {})


@pytest.mark.usefixtures("no_cached_shell")
def test_windows_runs_commands_in_the_git_bash_it_found(monkeypatch: pytest.MonkeyPatch) -> None:
    bash = GIT + r"\bin\bash.exe"
    monkeypatch.setattr(shell_mod, "find_git_bash", lambda *a, **k: GitBashLookup(bash, "path"))
    monkeypatch.setattr(shell_mod.os.path, "isfile", lambda p: p == bash)
    shell = current_shell(WINDOWS)
    assert shell == git_bash_shell(bash)
    assert (shell.name, shell.dialect, shell.root) == ("Git Bash", "posix", GIT)
    argv, env = shell.launch("echo hi", {"PATH": "x"})
    assert argv == [bash, "--posix", "-c", shell_mod._RUN_COMMAND_ENV]
    assert env == {"PATH": "x", COMMAND_ENV: "echo hi"}


@pytest.mark.parametrize("command", [r"echo \\\| echo PWNED", "printf '%s' 日本語", ""])
def test_git_bash_gets_the_command_through_the_environment(command: str) -> None:
    # 引数は本文によらず同じ固定の文。前からある同じ名前（大小違い）の値は残さない
    base = {"PATH": "x", "satsuma_bash_command": "stale"}
    argv, env = git_bash_shell(GIT + r"\bin\bash.exe").launch(command, base)
    assert argv[1:] == ["--posix", "-c", shell_mod._RUN_COMMAND_ENV]
    assert env == {"PATH": "x", COMMAND_ENV: command}
    assert base == {"PATH": "x", "satsuma_bash_command": "stale"}


@pytest.mark.usefixtures("no_cached_shell")
@pytest.mark.parametrize(
    ("git", "other", "words"),
    [
        (GitBashLookup(None, None), WindowsShellLookup(None, None), ["Git Bash was not found"]),
        (
            GitBashLookup(None, "env", r"D:\x\bash.exe"),
            WindowsShellLookup(None, None),
            [GIT_BASH_ENV, r"D:\x\bash.exe", "not bin\\bash.exe in a Git for Windows install"],
        ),
        (
            GitBashLookup(None, None),
            WindowsShellLookup("powershell", r"C:\pwsh.exe"),
            ["found PowerShell", "no Git Bash"],
        ),
    ],
)
def test_without_git_bash_the_reason_is_told_apart(
    monkeypatch: pytest.MonkeyPatch,
    git: GitBashLookup,
    other: WindowsShellLookup,
    words: list[str],
) -> None:
    # Git Bash が入っているのに「見つからない」と読める文にしない
    monkeypatch.setattr(shell_mod, "find_git_bash", lambda *a, **k: git)
    monkeypatch.setattr(shell_mod, "find_windows_shell", lambda *a, **k: other)
    with pytest.raises(ShellNotFoundError) as caught:
        current_shell(WINDOWS)
    assert all(word in str(caught.value) for word in words), str(caught.value)


@pytest.mark.usefixtures("no_cached_shell")
def test_a_git_bash_found_while_telling_why_is_not_called_unsupported(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1 回目で見つからず、理由を作る間に入っても「Git Bash を見つけたが Git Bash が無い」と書かない
    monkeypatch.setattr(shell_mod, "find_git_bash", lambda *a, **k: GitBashLookup(None, None))
    late = WindowsShellLookup("git-bash", GIT + r"\bin\bash.exe")
    monkeypatch.setattr(shell_mod, "find_windows_shell", lambda *a, **k: late)
    with pytest.raises(ShellNotFoundError) as caught:
        current_shell(WINDOWS)
    assert "Git Bash was not found" in str(caught.value)
    assert "found Git Bash" not in str(caught.value)


# ── 増分読みの持ち越し（Windows は行ごとに文字コードを決めるので、書きかけの行を切らない） ──


def _readable(data: bytes, state: str, host: Host = WINDOWS, codepage: str = "cp1252") -> int:
    """``state`` はシェルが動く ``shell``・孫だけ残る ``job``・すべて終わった ``done``。"""
    return readable_length(
        data,
        shell_running=state == "shell",
        finished=state == "done",
        host=host,
        codepage=codepage,
    )


def test_windows_keeps_the_unfinished_line_for_the_next_read() -> None:
    data = "一行目\n二行".encode()
    assert _readable(data, "shell") == len("一行目\n".encode())
    assert _readable(data, "job") == len(data)
    assert _readable(data, "done") == len(data)
    assert _readable(data, "shell", POSIX) == len(data)  # POSIX は今と同じ


def test_windows_reads_a_long_line_without_a_break() -> None:
    progress = b"#" * 5000
    assert _readable(progress, "shell") == len(progress)
    assert _readable(b"50%\r60%\r7", "shell") == len(b"50%\r60%\r")


@pytest.mark.parametrize("char", ["é", "行", "😀"])
@pytest.mark.parametrize("state", ["shell", "job"])
def test_windows_keeps_a_split_character_for_the_next_read(char: str, state: str) -> None:
    # 長い行の途中か、シェルが終わった後に読むとき、書きかけの字は次の読みへ回す
    head = ("行" * 1366 + "x").encode() if state == "shell" else b"done"
    whole = char.encode()
    for written in range(1, len(whole)):
        assert _readable(head + whole[:written], state) == len(head)
    assert _readable(head + whole, state) == len(head + whole)
    assert _readable(head + whole[:1], "done") == len(head) + 1
    assert _readable(head + whole[:1], state, POSIX) == len(head) + 1  # POSIX は今と同じ


def test_windows_reads_bytes_that_are_not_a_split_character() -> None:
    # UTF-8 で読めない行（字の頭になれないバイトなど）は、1 バイトのコードページの字として読む
    for data in (b"a\x82", b"\x82\x82\x82\x82", b"a\xc0", b"a\xc1", b"a\xf5", b"a\xf8", b"a\xff"):
        assert _readable(data, "job") == len(data)


@pytest.mark.parametrize("state", ["shell", "job"])
def test_windows_keeps_a_split_code_page_character_for_the_next_read(state: str) -> None:
    # UTF-8 で読めない行は、コードページの字で書きかけを決める（cp932 の「も」は 82 e0）
    head = b"x" * 5000 if state == "shell" else "一行目\n".encode("cp932") + b"ab"
    whole = "も".encode("cp932")
    assert _readable(head + whole[:1], state, codepage="cp932") == len(head)
    assert _readable(head + whole, state, codepage="cp932") == len(head + whole)
    # cp932 では 0xC0 は 1 字（ﾀ）、0xF5 は 2 バイトの字の 1 バイト目
    assert _readable(head + b"\xc0", state, codepage="cp932") == len(head) + 1
    assert _readable(head + b"\xf5", state, codepage="cp932") == len(head)


def test_windows_judges_the_unfinished_line_on_its_own() -> None:
    # 前の行がコードページで書かれていても、書きかけの行が UTF-8 なら UTF-8 の字で決める
    head = "一行目\n".encode("cp932") + "二".encode()
    assert _readable(head + "行".encode()[:2], "job", codepage="cp932") == len(head)


def test_windows_decodes_a_cut_line_in_the_encoding_of_the_whole_line() -> None:
    # 切った行は、読まない分（持ち越す末尾・省いた頭）も合わせた行で文字コードを決める
    assert decode_output(b"\xc3\xa9", WINDOWS, "cp932") == "é"
    assert decode_output(b"\xc3\xa9", WINDOWS, "cp932", after=b"\x82") == "ﾃｩ"
    assert decode_output(b"\xc3\xa9B", WINDOWS, "cp932", before=b"x\n\x82\xa0") == "ﾃｩB"
    # 持ち越すのが UTF-8 の書きかけの字なら、行は UTF-8 のまま
    assert decode_output("二".encode(), WINDOWS, "cp932", after="行".encode()[:1]) == "二"
    # 前後の別の行のバイトは関わらない
    around = {"before": b"\x82\xa0\n", "after": b"B\n\x82"}
    assert decode_output(b"\xc3\xa9\n\xc3\xa9", WINDOWS, "cp932", **around) == "é\né"
    assert decode_output(b"\xc3\xa9", POSIX, "cp932", after=b"\x82") == "é"  # POSIX は今と同じ


def test_windows_tail_starts_at_a_line() -> None:
    data = b"aaaa\nbbbb\ncccc\n"
    assert tail_start(data, 7, WINDOWS) == data.index(b"cccc")
    assert tail_start(data, 7, POSIX) == len(data) - 7  # POSIX は今と同じ
    assert tail_start(data, 100, WINDOWS) == 0


def test_a_tail_cut_just_after_a_line_break_keeps_the_next_line() -> None:
    data = b"aaaa\nbbbb\ncccc\n"
    assert tail_start(data, 10, WINDOWS) == data.index(b"bbbb")


def test_a_long_last_line_is_read_from_the_middle() -> None:
    # 行の頭へ進めると何も残らないときは、切り出した位置から読む（空の出力にしない）
    data = b"x" * 20 + b"\n"
    assert tail_start(data, 8, WINDOWS) == len(data) - 8


@pytest.mark.parametrize("char", ["é", "行", "😀"])
def test_a_long_last_line_is_read_from_the_next_character(char: str) -> None:
    # 字の途中から読むと、その行が UTF-8 で読めずにコードページで読まれる
    data = (char * 10 + "\n").encode()
    width = len(char.encode())
    for inside in range(1, width):
        size = len(data) - (3 * width + inside)
        assert tail_start(data, size, WINDOWS) == 4 * width
        assert tail_start(data, size, POSIX) == len(data) - size  # POSIX は今と同じ
    assert tail_start(data, len(data) - 3 * width, WINDOWS) == 3 * width


def test_a_long_code_page_line_is_read_from_the_next_character() -> None:
    # UTF-8 で読めない行は、コードページの字の頭から読む（そろった字は飛ばさない）
    data = b"AAAA" + "あ".encode("cp932") + b"B"
    assert tail_start(data, 3, WINDOWS, "cp932") == 4
    assert tail_start(data, 2, WINDOWS, "cp932") == 6
    # 前の行がコードページでも、切れた行が UTF-8 なら UTF-8 の字の頭から読む
    data = "一\n".encode("cp932") + ("行" * 4 + "\n").encode()
    assert tail_start(data, 8, WINDOWS, "cp932") == len(data) - 7


def test_a_long_line_is_cut_in_the_encoding_of_the_whole_line() -> None:
    # 切れ目より前だけなら UTF-8 の書きかけに見えても、行がコードページなら字を割らない
    data = b"AAAA\xc2\x82\xa0B"  # cp932 の AAAAﾂあB
    assert tail_start(data, 3, WINDOWS, "cp932") == 5
    # 行がコードページだと分かるのが、次の読みへ持ち越すバイトだけのとき
    data = b"xxxx\xc3\xa9yy"
    assert tail_start(data, 3, WINDOWS, "cp932") == 6
    assert tail_start(data, 3, WINDOWS, "cp932", after=b"\x82") == 5
    # 持ち越すのが UTF-8 の書きかけの字なら、UTF-8 の字の頭へ進める
    assert tail_start(("行" * 4).encode(), 4, WINDOWS, "cp932", after="行".encode()[:1]) == 9


def test_windows_background_output_tail_is_read_in_the_encoding_of_its_line(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # 残した末尾だけなら UTF-8 に見えても、省いた頭を合わせた行がコードページならそれで読む
    monkeypatch.setattr(proctext_mod, "current_host", lambda: WINDOWS)
    monkeypatch.setattr(proctext_mod, "console_codepage", lambda: "cp932")
    monkeypatch.setattr(proc_mod, "UNREAD_TAIL_BYTES", 3)
    child = _Child(100)
    child.returncode = 0
    log = tmp_path / "bg-1.log"
    registry = BackgroundProcessRegistry(tmp_path / "logs")
    task = BackgroundTask("bg-1", "cmd", cast(asyncio.subprocess.Process, child), log)
    log.write_bytes(b"AAAA\xc2\x82\xa0B")  # cp932 の AAAAﾂあB
    omitted = "[... 5 bytes of earlier unread output omitted ...]\n"
    assert registry.read_new_output(task) == omitted + "あB"
    with log.open("ab") as fh:
        fh.write(b"\x82\xa0\x82\xa0\xc3\xa9B")  # cp932 の ああﾃｩB
    omitted = "[... 4 bytes of earlier unread output omitted ...]\n"
    assert registry.read_new_output(task) == omitted + "ﾃｩB"


def test_windows_background_output_tail_starts_at_a_character(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(proctext_mod, "current_host", lambda: WINDOWS)
    monkeypatch.setattr(proc_mod, "UNREAD_TAIL_BYTES", 8)
    child = _Child(100)
    child.returncode = 0
    log = tmp_path / "bg-1.log"
    log.write_bytes(("行" * 7 + "\n").encode())
    registry = BackgroundProcessRegistry(tmp_path / "logs")
    task = BackgroundTask("bg-1", "cmd", cast(asyncio.subprocess.Process, child), log)
    omitted = "[... 15 bytes of earlier unread output omitted ...]\n"
    assert registry.read_new_output(task) == omitted + "行行\n"


def _job_running(monkeypatch: pytest.MonkeyPatch, state: dict[str, bool]) -> None:
    """Job の中が動いているかを ``state["running"]`` のとおりに答えさせる。"""
    fake = SimpleNamespace(running=lambda job: state["running"])
    monkeypatch.setattr(process_mod, "_win", lambda: fake)


def test_a_windows_command_runs_until_its_job_is_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    state = {"running": True}
    _job_running(monkeypatch, state)
    child = _Child(100)
    proc = cast(asyncio.subprocess.Process, child)
    assert process_mod.tree_running(proc, WINDOWS)
    child.returncode = 0
    assert not process_mod.tree_running(proc, WINDOWS)  # Job が無い
    monkeypatch.setitem(process_mod._jobs, proc, object())
    assert process_mod.tree_running(proc, WINDOWS)
    assert not process_mod.tree_running(proc, POSIX)  # POSIX は親が終われば終わり
    state["running"] = False
    assert not process_mod.tree_running(proc, WINDOWS)


def test_windows_background_output_after_the_shell_keeps_only_a_split_character(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # 親の bash が終わった後も Job に残った孫が書き足し得るが、終わったと出す読みで行は止めない
    state = {"running": True}
    _job_running(monkeypatch, state)
    monkeypatch.setattr(process_mod, "current_host", lambda: WINDOWS)
    monkeypatch.setattr(proctext_mod, "current_host", lambda: WINDOWS)
    child = _Child(100)
    child.returncode = 0
    proc = cast(asyncio.subprocess.Process, child)
    monkeypatch.setitem(process_mod._jobs, proc, object())
    log = tmp_path / "bg-1.log"
    char = "行".encode()
    log.write_bytes("一行目\n二".encode() + char[:1])
    registry = BackgroundProcessRegistry(tmp_path / "logs")
    task = BackgroundTask("bg-1", "sleep 1 &", proc, log)
    assert registry.read_new_output(task) == "一行目\n二"
    with log.open("ab") as fh:
        fh.write(char[1:] + "目".encode())
    assert registry.read_new_output(task) == "行目"
    state["running"] = False
    assert registry.read_new_output(task) == ""


def test_windows_background_output_keeps_a_split_code_page_character(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # cmd の組み込みなどがコードページで書く行も、孫が書く途中の字で切らない
    state = {"running": True}
    _job_running(monkeypatch, state)
    monkeypatch.setattr(process_mod, "current_host", lambda: WINDOWS)
    monkeypatch.setattr(proctext_mod, "current_host", lambda: WINDOWS)
    monkeypatch.setattr(proctext_mod, "console_codepage", lambda: "cp932")
    child = _Child(100)
    child.returncode = 0
    proc = cast(asyncio.subprocess.Process, child)
    monkeypatch.setitem(process_mod._jobs, proc, object())
    log = tmp_path / "bg-1.log"
    char = "あ".encode("cp932")
    log.write_bytes("一行目\nab".encode("cp932") + char[:1])
    registry = BackgroundProcessRegistry(tmp_path / "logs")
    task = BackgroundTask("bg-1", "sleep 1 &", proc, log)
    assert registry.read_new_output(task) == "一行目\nab"
    with log.open("ab") as fh:
        fh.write(char[1:])
    assert registry.read_new_output(task) == "あ"


def test_windows_background_output_is_read_in_the_encoding_it_was_cut_in(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # 行がコードページだと示すのが持ち越すバイトだけでも、返す分をコードページで読む
    _job_running(monkeypatch, {"running": True})
    monkeypatch.setattr(process_mod, "current_host", lambda: WINDOWS)
    monkeypatch.setattr(proctext_mod, "current_host", lambda: WINDOWS)
    monkeypatch.setattr(proctext_mod, "console_codepage", lambda: "cp932")
    child = _Child(100)
    child.returncode = 0
    proc = cast(asyncio.subprocess.Process, child)
    monkeypatch.setitem(process_mod._jobs, proc, object())
    log = tmp_path / "bg-1.log"
    log.write_bytes(b"\xc3\xa9\x82")  # cp932 の ﾃｩ と、あ の 1 バイト目
    registry = BackgroundProcessRegistry(tmp_path / "logs")
    task = BackgroundTask("bg-1", "sleep 1 &", proc, log)
    assert registry.read_new_output(task) == "ﾃｩ"
    with log.open("ab") as fh:
        fh.write(b"\xa0")
    assert registry.read_new_output(task) == "あ"
    # 残す末尾の読み始めも、持ち越すバイトを合わせた行で決める
    monkeypatch.setattr(proc_mod, "UNREAD_TAIL_BYTES", 3)
    with log.open("ab") as fh:
        fh.write(b"xxxx\xc3\xa9yy\x82")
    omitted = "[... 5 bytes of earlier unread output omitted ...]\n"
    assert registry.read_new_output(task) == omitted + "ｩyy"


def test_windows_background_output_checks_the_job_before_reading(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # 読んだ後に見ると、その間に孫が字の残りを書いて終わったとき、字の前半だけを読み切る
    log = tmp_path / "bg-1.log"
    char = "行".encode()
    log.write_bytes(b"x" + char[:1])

    def ends_after_writing(job: object) -> bool:
        with log.open("ab") as fh:
            fh.write(char[1:] + b"\n")
        return False

    monkeypatch.setattr(process_mod, "_win", lambda: SimpleNamespace(running=ends_after_writing))
    monkeypatch.setattr(process_mod, "current_host", lambda: WINDOWS)
    monkeypatch.setattr(proctext_mod, "current_host", lambda: WINDOWS)
    child = _Child(100)
    child.returncode = 0
    proc = cast(asyncio.subprocess.Process, child)
    monkeypatch.setitem(process_mod._jobs, proc, object())
    registry = BackgroundProcessRegistry(tmp_path / "logs")
    task = BackgroundTask("bg-1", "sleep 1 &", proc, log)
    assert registry.read_new_output(task) == "x行\n"


# ── コンソールの無い親（IDE など）から起こす子 ──


def _kernel32(output_cp: int, oem_cp: int) -> SimpleNamespace:
    kernel32 = SimpleNamespace(GetConsoleOutputCP=lambda: output_cp, GetOEMCP=lambda: oem_cp)
    return SimpleNamespace(windll=SimpleNamespace(kernel32=kernel32))


@pytest.mark.parametrize(("output_cp", "expected"), [(65001, "cp65001"), (0, "cp932")])
def test_child_output_is_read_in_the_oem_codepage_without_a_console(
    monkeypatch: pytest.MonkeyPatch, output_cp: int, expected: str
) -> None:
    # コンソールが無ければ出力のコードページは 0。子は新しいコンソールで OEM のコードページで書く
    monkeypatch.setattr(proctext_mod, "ctypes", _kernel32(output_cp, 932))
    assert console_codepage() == expected
    assert has_console() is bool(output_cp)


def test_has_console_is_true_off_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(proctext_mod, "ctypes", SimpleNamespace())
    assert has_console()


@pytest.mark.parametrize(
    ("console", "flags"),
    [
        (True, CREATE_NEW_PROCESS_GROUP | CREATE_SUSPENDED),
        (False, CREATE_NEW_PROCESS_GROUP | CREATE_SUSPENDED | CREATE_NO_WINDOW),
    ],
)
def test_children_open_no_window_without_a_console(
    monkeypatch: pytest.MonkeyPatch, console: bool, flags: int
) -> None:
    monkeypatch.setattr(process_mod, "has_console", lambda: console)
    assert isolate_kwargs(WINDOWS) == {"creationflags": flags}
    assert isolate_kwargs(POSIX) == {"start_new_session": True}  # POSIX は今と同じ


@pytest.mark.parametrize(("console", "flags"), [(True, 0), (False, CREATE_NO_WINDOW)])
async def test_taskkill_opens_no_window_without_a_console(
    monkeypatch: pytest.MonkeyPatch, console: bool, flags: int
) -> None:
    monkeypatch.setattr(process_mod, "has_console", lambda: console)
    monkeypatch.setenv("SystemRoot", r"C:\Windows")
    seen: dict[str, object] = {}

    async def spawn(*args: object, **kwargs: object) -> object:
        seen.update(kwargs)
        raise OSError("not started")

    monkeypatch.setattr(process_mod.asyncio, "create_subprocess_exec", spawn)
    await process_mod._taskkill_tree(100)
    assert seen["creationflags"] == flags


# ── 子の環境（Windows は名前の大小を区別しない） ──


def test_windows_strips_secrets_whatever_the_case() -> None:
    env = {"openai_api_key": "k", "My_Api_Key": "s", "Path": "x", "FOO": "y"}
    assert strip_secret_env(env, host=WINDOWS) == {"Path": "x", "FOO": "y"}
    # POSIX は書いたとおりの名前で照らす（今と同じ）
    assert strip_secret_env(env, host=POSIX) == env


def test_windows_allow_list_keeps_what_windows_programs_need() -> None:
    env = {
        "Path": "x",
        "SystemRoot": r"C:\Windows",
        "ProgramFiles": r"C:\Program Files",
        "ProgramFiles(x86)": r"C:\Program Files (x86)",
        "CommonProgramW6432": r"C:\Program Files\Common Files",
        "USERNAME": "me",
        "HomeDrive": "C:",
        "MyToken": "t",
    }
    kept = strip_secret_env(env, allow_list=True, keep=("mytoken",), host=WINDOWS)
    assert kept == env
    dropped = strip_secret_env(env, allow_list=True, host=WINDOWS)
    assert set(dropped) == set(env) - {"MyToken"}
    # 本文を渡す変数は許可リストの後に足すので、外れない
    _, child = git_bash_shell(GIT + r"\bin\bash.exe").launch("echo hi", dropped)
    assert child[COMMAND_ENV] == "echo hi"
    # POSIX の許可リストは今と同じ
    assert set(strip_secret_env(env, allow_list=True, host=POSIX)) == set()


def test_windows_network_isolation_leaves_one_proxy_name_each(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 大小違いの 2 つは子で 1 つにまとまり、どちらが残るか決まらないので、小文字の名前だけにする
    monkeypatch.setattr(sandbox_mod, "current_host", lambda: WINDOWS)
    base = {"HTTPS_PROXY": "http://corp:8080", "No_Proxy": "localhost", "Path": "x"}
    env = bash_environment(base, isolation=Isolation(isolate_network=True))
    proxies = {k: v for k, v in env.items() if "proxy" in k.lower()}
    assert proxies == {
        "http_proxy": "http://127.0.0.1:9",
        "https_proxy": "http://127.0.0.1:9",
        "all_proxy": "http://127.0.0.1:9",
    }
    assert env["Path"] == "x"


# ── Job を終わらせた後の待ち（Win32 は偽物に差し替える） ──


async def test_posix_adopt_does_nothing() -> None:
    adopt(object(), POSIX)  # type: ignore[arg-type]


class _FakeKernel:
    """Job の作成・終了と、待ち・閉じるの呼び出しを順に記録する（問い合わせは失敗させる）。"""

    def __init__(self) -> None:
        self.calls: list[tuple[str, int]] = []

    def made(self, name: str) -> list[int]:
        return [handle for call, handle in self.calls if call == name]

    def CreateJobObjectW(self, attributes: object, name: object) -> int:
        handle = 1000 + len(self.made("create"))
        self.calls.append(("create", handle))
        return handle

    def SetInformationJobObject(self, *args: object) -> int:
        return 1

    def QueryInformationJobObject(self, *args: object) -> int:
        return 0

    def OpenProcess(self, access: int, inherit: int, pid: int) -> int:
        return 1

    def AssignProcessToJobObject(self, job: int, process: int) -> int:
        self.calls.append(("assign", job))
        return 1

    def NtResumeProcess(self, process: int) -> int:
        self.calls.append(("resume", process))
        return 0

    def TerminateJobObject(self, job: int, code: int) -> int:
        self.calls.append(("terminate", job))
        return 1

    def WaitForSingleObject(self, handle: int, ms: int) -> int:
        self.calls.append(("wait", handle))
        self.waited_ms = ms
        return 0

    def CloseHandle(self, handle: int) -> int:
        self.calls.append(("close", handle))
        return 1


def test_ending_a_job_waits_for_the_processes_in_it(monkeypatch: pytest.MonkeyPatch) -> None:
    # Job の中の数は、ハンドルを閉じ終わる前に減る。終わらせる前に掴んだプロセスの終わりを待つ
    kernel = _FakeKernel()
    monkeypatch.setattr(win_process, "_k32", lambda: kernel)
    monkeypatch.setattr(win_process, "_nt", lambda: kernel)
    listed = iter([{101: 11, 102: 12}, {}])
    monkeypatch.setattr(win_process, "_open_members", lambda k, job, seen: next(listed))
    job = win_process.Job(7)
    monkeypatch.setattr(win_process, "_open", [job])
    assert win_process.terminate(job)
    assert kernel.calls == [
        ("terminate", 7),
        ("wait", 11),
        ("wait", 12),
        ("close", 11),
        ("close", 12),
        ("terminate", 7),
        ("close", 7),
    ]
    assert 0 < kernel.waited_ms <= win_process._STOP_WAIT_S * 1000
    assert not win_process.terminate(job)  # 2 度目は閉じた後


def test_ending_a_job_does_not_wait_past_the_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    kernel = _FakeKernel()
    monkeypatch.setattr(win_process, "_k32", lambda: kernel)
    monkeypatch.setattr(win_process, "_nt", lambda: kernel)
    monkeypatch.setattr(win_process, "_open_members", lambda k, job, seen: {101: 11})
    job = win_process.Job(7)
    monkeypatch.setattr(win_process, "_open", [job])
    monkeypatch.setattr(win_process, "_STOP_WAIT_S", 0)
    assert win_process.terminate(job)
    assert kernel.waited_ms == 0


class _PidKernel(_FakeKernel):
    """プロセスのハンドルの値を pid にする。"""

    def OpenProcess(self, access: int, inherit: int, pid: int) -> int:
        return pid


def test_a_child_born_while_a_job_ends_is_waited_for(monkeypatch: pytest.MonkeyPatch) -> None:
    # 中を読んだ後に生まれた孫もログを掴み得る。新しい物が無くなるまで読み直して待つ
    kernel = _PidKernel()
    monkeypatch.setattr(win_process, "_k32", lambda: kernel)
    listed = iter([[101, 102], [101, 102, 103], [101, 102, 103]])
    monkeypatch.setattr(win_process, "_member_pids", lambda k, job: next(listed))
    job = win_process.Job(7)
    monkeypatch.setattr(win_process, "_open", [job])
    assert win_process.terminate(job)
    assert kernel.made("wait") == [101, 102, 103]
    assert kernel.made("terminate") == [7, 7, 7]
    assert kernel.calls[-1] == ("close", 7)


class _EmptyJobsKernel(_FakeKernel):
    """Job への問い合わせに、中に動いているプロセスが無いと答える。"""

    def QueryInformationJobObject(self, *args: object) -> int:
        return 1


class _ActiveKernel(_FakeKernel):
    """Job の中で動いているプロセスの数を ``active`` で答える（None は問い合わせの失敗）。"""

    def __init__(self, active: int | None) -> None:
        super().__init__()
        self.active = active
        self.kinds: list[int] = []

    def QueryInformationJobObject(self, job: int, kind: int, ref: Any, *rest: object) -> int:
        self.kinds.append(kind)
        if self.active is None or kind != win_process._JOB_OBJECT_BASIC_ACCOUNTING_INFORMATION:
            return 0
        ref._obj.ActiveProcesses = self.active
        return 1


@pytest.mark.parametrize(("active", "expected"), [(2, True), (0, False), (None, False)])
def test_a_job_runs_while_a_process_in_it_does(
    monkeypatch: pytest.MonkeyPatch, active: int | None, expected: bool
) -> None:
    # 読めない Job を動いているとみなすと、最後の行をいつまでも出さない
    kernel = _ActiveKernel(active)
    monkeypatch.setattr(win_process, "_k32", lambda: kernel)
    job = win_process.Job(7)
    assert win_process.running(job) is expected
    job.closed = True
    assert not win_process.running(job)
    # 動いている数を問い合わせ、閉じた Job のハンドルには触らない
    assert kernel.kinds == [win_process._JOB_OBJECT_BASIC_ACCOUNTING_INFORMATION]


def test_a_job_closed_as_empty_is_not_ended_again(monkeypatch: pytest.MonkeyPatch) -> None:
    # 閉じた Job のハンドルの値は、別の物に使い回され得る。閉じた後は触らない
    kernel = _EmptyJobsKernel()
    monkeypatch.setattr(win_process, "_k32", lambda: kernel)
    monkeypatch.setattr(win_process, "_nt", lambda: kernel)
    monkeypatch.setattr(win_process, "_open", [])
    job = win_process.adopt(100)
    win_process.adopt(200)  # 次に入れるとき、空の Job を閉じる
    assert job is not None and job.closed
    assert ("close", job.handle) in kernel.calls
    assert not win_process.terminate(job)
    assert kernel.made("terminate") == []


class _Child:
    """pid と終了コードだけを持つ子。"""

    def __init__(self, pid: int) -> None:
        self.pid = pid
        self.returncode: int | None = None
        self.killed = False

    def kill(self) -> None:
        self.killed = True

    async def wait(self) -> int:
        return 0


_Stop = Callable[[asyncio.subprocess.Process], Awaitable[None]]


@pytest.fixture
def taskkilled(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """taskkill を送った pid（実際には送らない）。"""
    sent: list[int] = []

    async def taskkill(pid: int) -> None:
        sent.append(pid)

    monkeypatch.setattr(process_mod, "_taskkill_tree", taskkill)
    return sent


@pytest.mark.parametrize(
    "stop",
    [lambda p: kill_tree(p, WINDOWS), lambda p: terminate_tree(p, grace_s=60, host=WINDOWS)],
    ids=["kill_tree", "terminate_tree"],
)
async def test_stopping_an_exited_child_leaves_the_next_childs_job_alone(
    monkeypatch: pytest.MonkeyPatch, taskkilled: list[int], stop: _Stop
) -> None:
    # 終わった子の pid は、次の子にすぐ使い回される。止めるのは、その子を入れた Job だけ
    kernel = _FakeKernel()
    monkeypatch.setattr(win_process, "_k32", lambda: kernel)
    monkeypatch.setattr(win_process, "_nt", lambda: kernel)
    monkeypatch.setattr(win_process, "_open", [])
    first, second = _Child(100), _Child(100)
    adopt(cast(asyncio.subprocess.Process, first), WINDOWS)
    first.returncode = 0
    adopt(cast(asyncio.subprocess.Process, second), WINDOWS)
    first_job, second_job = kernel.made("create")

    # 終わった子でも、その子の Job に残った孫は止める。pid に送る taskkill は飛ばす
    await stop(cast(asyncio.subprocess.Process, first))
    assert kernel.made("terminate") == [first_job]
    assert taskkilled == []

    await stop(cast(asyncio.subprocess.Process, second))
    assert kernel.made("terminate") == [first_job, second_job]
    assert taskkilled == [100]


class _Reaped(_Child):
    """回収（``wait``）されたかを覚える子。"""

    reaped = False

    async def wait(self) -> int:
        self.reaped = True
        return 0


@pytest.mark.parametrize("error", [asyncio.CancelledError, RuntimeError])
async def test_the_child_is_reaped_even_if_ending_its_job_breaks_off(
    monkeypatch: pytest.MonkeyPatch, taskkilled: list[int], error: type[BaseException]
) -> None:
    # Job を終わらせる待ちの途中で取り消されても、終了中の実行器で落ちても、子は回収する
    kernel = _FakeKernel()
    monkeypatch.setattr(win_process, "_k32", lambda: kernel)
    monkeypatch.setattr(win_process, "_nt", lambda: kernel)
    monkeypatch.setattr(win_process, "_open", [])
    child = _Reaped(100)
    adopt(cast(asyncio.subprocess.Process, child), WINDOWS)

    async def broken(*args: object, **kwargs: object) -> None:
        raise error

    monkeypatch.setattr(process_mod.asyncio, "to_thread", broken)
    if error is asyncio.CancelledError:
        with pytest.raises(asyncio.CancelledError):
            await kill_tree(cast(asyncio.subprocess.Process, child), WINDOWS)
    else:
        await kill_tree(cast(asyncio.subprocess.Process, child), WINDOWS)
    assert child.reaped


class _Hanging(_Reaped):
    """kill されるまで終わらない子。"""

    async def wait(self) -> int:
        if not self.killed:
            await asyncio.Event().wait()
        self.reaped = True
        return 1


class _NoJobsKernel(_FakeKernel):
    """Job を作れない。"""

    def CreateJobObjectW(self, attributes: object, name: object) -> int:
        return 0


class _UnassignableKernel(_FakeKernel):
    """Job は作れるが、子を入れられない。"""

    def AssignProcessToJobObject(self, job: int, process: int) -> int:
        return 0


@pytest.mark.parametrize("kernel_type", [_NoJobsKernel, _UnassignableKernel])
def test_a_child_that_cannot_join_a_job_does_not_start(
    monkeypatch: pytest.MonkeyPatch, kernel_type: type[_FakeKernel]
) -> None:
    # Job の外で動いた子の孫は、親が先に終わると taskkill でも止められない
    kernel = kernel_type()
    monkeypatch.setattr(win_process, "_k32", lambda: kernel)
    monkeypatch.setattr(win_process, "_nt", lambda: kernel)
    monkeypatch.setattr(win_process, "_open", [])
    with pytest.raises(OSError, match="Job Object"):
        win_process.adopt(100)
    assert kernel.made("resume") == []
    assert win_process._open == []
    assert kernel.made("close").count(1) == 1  # 子のハンドルは閉じる


def test_a_child_starts_only_after_it_is_in_its_job(monkeypatch: pytest.MonkeyPatch) -> None:
    # 止めて起こした子を動かすのは Job に入れた後（動き出してすぐ起こす孫も Job に入る）
    kernel = _FakeKernel()
    monkeypatch.setattr(win_process, "_k32", lambda: kernel)
    monkeypatch.setattr(win_process, "_nt", lambda: kernel)
    monkeypatch.setattr(win_process, "_open", [])
    job = win_process.adopt(100)
    assert job is not None
    order = [call for call, _ in kernel.calls if call in ("assign", "resume")]
    assert order == ["assign", "resume"]


class _UnopenableKernel(_FakeKernel):
    def OpenProcess(self, access: int, inherit: int, pid: int) -> int:
        return 0


class _UnresumableKernel(_FakeKernel):
    def NtResumeProcess(self, process: int) -> int:
        super().NtResumeProcess(process)
        return -1


@pytest.mark.parametrize(
    "kernel_type", [_UnopenableKernel, _UnresumableKernel, _NoJobsKernel, _UnassignableKernel]
)
def test_a_child_that_cannot_be_started_is_stopped_and_reported(
    monkeypatch: pytest.MonkeyPatch, kernel_type: type[_FakeKernel]
) -> None:
    # 呼び元は起こせなかったのと同じに扱う（止めた子の終了コードを、動いた結果と読まない）
    kernel = kernel_type()
    monkeypatch.setattr(win_process, "_k32", lambda: kernel)
    monkeypatch.setattr(win_process, "_nt", lambda: kernel)
    monkeypatch.setattr(win_process, "_open", [])
    child = _Child(100)
    with pytest.raises(OSError):
        adopt(cast(asyncio.subprocess.Process, child), WINDOWS)
    assert child.killed
    assert cast(asyncio.subprocess.Process, child) not in process_mod._jobs
    # 作った Job は閉じる（子を入れた後なら中ごと終わらせる）
    assert set(kernel.made("create")) <= set(kernel.made("close"))
    assert win_process._open == []
    if kernel_type is _UnresumableKernel:
        assert kernel.made("terminate") == kernel.made("create")


async def test_a_pre_tool_use_hook_that_cannot_start_denies_the_call(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    kernel = _UnresumableKernel()
    monkeypatch.setattr(win_process, "_k32", lambda: kernel)
    monkeypatch.setattr(win_process, "_nt", lambda: kernel)
    monkeypatch.setattr(win_process, "_open", [])
    monkeypatch.setattr(runner_mod, "adopt", lambda proc: adopt(proc, WINDOWS))
    runner = HookRunner(HookConfig(pre_tool_use=["true"]), tmp_path)
    call = ToolUse(id="1", name="bash", input={})
    result = await runner.pre_tool_use(call, Bash.Input(command="ls"))
    # シェルを探す所や起こす所で断ったのでなく、起こした子を動かせずに断った
    assert kernel.made("resume") == [1]
    assert result.deny and "could not start" in result.reason


async def test_a_cancel_while_taskkill_runs_still_ends_the_job(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    kernel = _FakeKernel()
    monkeypatch.setattr(win_process, "_k32", lambda: kernel)
    monkeypatch.setattr(win_process, "_nt", lambda: kernel)
    monkeypatch.setattr(win_process, "_open", [])

    async def cancelled(pid: int) -> None:
        raise asyncio.CancelledError

    monkeypatch.setattr(process_mod, "_taskkill_tree", cancelled)
    child = _Reaped(100)
    adopt(cast(asyncio.subprocess.Process, child), WINDOWS)
    with pytest.raises(asyncio.CancelledError):
        await kill_tree(cast(asyncio.subprocess.Process, child), WINDOWS)
    assert kernel.made("terminate") == kernel.made("create")
    assert child.reaped


async def test_taskkill_is_stopped_and_reaped_when_its_wait_is_cancelled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SystemRoot", r"C:\Windows")
    killer = _Hanging(200)

    async def spawn(*args: object, **kwargs: object) -> object:
        return killer

    monkeypatch.setattr(process_mod.asyncio, "create_subprocess_exec", spawn)
    stopping = asyncio.create_task(process_mod._taskkill_tree(100))
    for _ in range(5):
        await asyncio.sleep(0)
    stopping.cancel()
    with pytest.raises(asyncio.CancelledError):
        await stopping
    assert killer.killed and killer.reaped


class _ManyMembersKernel(_FakeKernel):
    """Job に 300 のプロセスがいると答える（枠が足りなければ入った分だけ埋めて失敗する）。"""

    members = 300

    def __init__(self) -> None:
        super().__init__()
        self.sizes: list[int] = []

    def QueryInformationJobObject(self, job: int, kind: int, ref: Any, *rest: object) -> int:
        info = ref._obj  # ctypes.byref の指す構造体
        room = len(info.ProcessIdList)
        self.sizes.append(room)
        info.NumberOfAssignedProcesses = self.members
        info.NumberOfProcessIdsInList = min(room, self.members)
        for i in range(info.NumberOfProcessIdsInList):
            info.ProcessIdList[i] = 5000 + i
        return int(room >= self.members)


def test_every_process_in_a_large_job_is_read() -> None:
    kernel = _ManyMembersKernel()
    assert win_process._member_pids(kernel, 7) == list(range(5000, 5300))
    assert kernel.sizes[0] == 256 and kernel.sizes[-1] >= 300


class _UncountedKernel(_ManyMembersKernel):
    """枠が足りないと、数を埋めずに失敗する（ERROR_MORE_DATA）。"""

    def QueryInformationJobObject(self, job: int, kind: int, ref: Any, *rest: object) -> int:
        if len(ref._obj.ProcessIdList) >= self.members:
            return super().QueryInformationJobObject(job, kind, ref, *rest)
        self.sizes.append(len(ref._obj.ProcessIdList))
        return 0


def test_a_job_that_does_not_say_how_many_is_read_with_a_larger_list(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    kernel = _UncountedKernel()
    monkeypatch.setattr(win_process, "_last_error", lambda: win_process._ERROR_MORE_DATA)
    assert win_process._member_pids(kernel, 7) == list(range(5000, 5300))
    assert kernel.sizes == [256, 512]
    # ほかの失敗では広げない（数が 0 のまま）
    monkeypatch.setattr(win_process, "_last_error", lambda: 5)
    other = _UncountedKernel()
    assert win_process._member_pids(other, 7) == []
    assert other.sizes == [256]


async def test_closing_the_registry_passes_exited_commands_too(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # 親が先に終わっても Windows では Job に孫が残り得るので、止める側へ渡す
    stopped: list[object] = []

    async def stop(proc: object, *, grace_s: float) -> None:
        stopped.append(proc)

    monkeypatch.setattr(proc_mod, "terminate_tree", stop)
    registry = BackgroundProcessRegistry(tmp_path / "logs")
    ended = cast(asyncio.subprocess.Process, _Child(100))
    ended.returncode = 0
    registry._tasks["bg-1"] = BackgroundTask("bg-1", "true", ended, tmp_path / "x.log")
    await registry.aclose()
    assert stopped == [ended]


# ── フックを動かすシェルが無いとき ──


def test_hooks_without_a_shell_are_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    from satsumaestro.cli import startup
    from satsumaestro.i18n.text import pinned_ui_language

    monkeypatch.setattr(shell_mod, "current_host", lambda: WINDOWS)
    monkeypatch.setattr(shell_mod, "_git_bash", lambda: GitBashLookup(None, None))
    monkeypatch.setattr(
        shell_mod, "find_windows_shell", lambda *a, **k: WindowsShellLookup(None, None)
    )
    pre = HookConfig(pre_tool_use=["guard"], post_tool_use=["lint"])
    post = HookConfig(post_tool_use=["lint"])
    with pinned_ui_language("en"):
        # PreToolUse のフックがあれば、ツールの呼び出しがすべて拒否されることを知らせる
        status, detail = startup.hooks_row(pre)
        assert status == "ERROR" and "2 hook(s)" in detail and "every tool call is denied" in detail
        assert startup.hooks_warning(pre) == detail
        # post 系だけなら、素通りすることを知らせる
        status, detail = startup.hooks_row(post)
        assert status == "ERROR" and "skipped" in detail and "denied" not in detail
        assert startup.hooks_warning(post) == detail
        assert startup.hooks_row(HookConfig())[0] == "-"
        assert startup.hooks_warning(HookConfig()) is None


def test_the_doctor_hook_row_looks_for_the_shell_once(monkeypatch: pytest.MonkeyPatch) -> None:
    # 2 度探すと、間に Git Bash が消えたとき doctor が表を出す前に落ちる
    from satsumaestro.cli import startup
    from satsumaestro.i18n.text import pinned_ui_language

    looks: list[int] = []

    def shell() -> object:
        looks.append(1)
        if len(looks) > 1:
            raise ShellNotFoundError("gone")
        return git_bash_shell(GIT + r"\bin\bash.exe")

    monkeypatch.setattr(startup, "current_shell", shell)
    with pinned_ui_language("en"):
        row = startup.hooks_row(HookConfig(pre_tool_use=["guard"]))
    assert row == ("ok", "1 hook(s) (run in Git Bash)")
    assert looks == [1]


def test_hooks_with_a_shell_name_it(monkeypatch: pytest.MonkeyPatch) -> None:
    from satsumaestro.cli import startup
    from satsumaestro.i18n.text import pinned_ui_language

    monkeypatch.setattr(shell_mod, "current_host", lambda: POSIX)
    hooks = HookConfig(post_tool_use_failure=["notify"])
    with pinned_ui_language("en"):
        assert startup.hooks_row(hooks) == ("ok", "1 hook(s) (run in sh)")
        assert startup.hooks_warning(hooks) is None


# ── Windows の実機 ──


def _alive(pid: int) -> bool:
    kernel32 = ctypes.WinDLL("kernel32")  # type: ignore[attr-defined]
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    kernel32.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = kernel32.OpenProcess(0x1000, 0, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return False
    code = ctypes.c_uint32()
    kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
    kernel32.CloseHandle(handle)
    return code.value == 259  # STILL_ACTIVE


def _sleeper_code(pid_file: Path) -> str:
    """自分の pid を書いて 100 秒眠る Python のコード（パスは逃がさずに済む ``/`` 区切り）。"""
    target = pid_file.as_posix()
    return f"import os,time;open({target!r},'w').write(str(os.getpid()));time.sleep(100)"


def _sleeper(pid_file: Path) -> str:
    """:func:`_sleeper_code` の Python（孫）を起こす bash の語。"""
    return f"{shlex.quote(sys.executable)} -c {shlex.quote(_sleeper_code(pid_file))}"


async def _pid_from(pid_file: Path) -> int:
    for _ in range(200):
        if pid_file.exists() and pid_file.read_text():
            return int(pid_file.read_text())
        await asyncio.sleep(0.05)
    raise AssertionError("the grandchild did not start")


async def _gone(pid: int) -> bool:
    for _ in range(100):
        if not _alive(pid):
            return True
        await asyncio.sleep(0.05)
    return False


@on_windows
async def test_bash_runs_in_git_bash(tool_ctx: ToolContext) -> None:
    res = await Bash().run(
        Bash.Input(command="echo 日本語; uname -s; ls --version | head -1"), tool_ctx
    )
    assert not res.is_error, res.output
    lines = res.output.splitlines()
    assert lines[0] == "日本語"
    assert lines[1].startswith(("MINGW", "MSYS"))
    assert "coreutils" in lines[2]


@on_windows
async def test_bash_runs_git(tool_ctx: ToolContext) -> None:
    res = await Bash().run(Bash.Input(command="git --version"), tool_ctx)
    assert not res.is_error and res.output.startswith("git version"), res.output


@on_windows
async def test_timeout_stops_the_grandchildren(tool_ctx: ToolContext) -> None:
    pid_file = tool_ctx.workspace_root / "pid.txt"
    command = f"{_sleeper(pid_file)} & sleep 100"
    res = await Bash().run(Bash.Input(command=command, timeout_s=3), tool_ctx)
    assert res.is_error and "timeout" in res.output
    assert await _gone(await _pid_from(pid_file))


@on_windows
async def test_timeout_stops_a_grandchild_whose_parent_already_exited(
    tool_ctx: ToolContext,
) -> None:
    # (cmd &) の孫は、親の subshell が先に終わる。taskkill /T では辿れず、Job で止める
    pid_file = tool_ctx.workspace_root / "pid.txt"
    command = f"({_sleeper(pid_file)} &); sleep 100"
    res = await Bash().run(Bash.Input(command=command, timeout_s=3), tool_ctx)
    assert res.is_error
    assert await _gone(await _pid_from(pid_file))


@on_windows
async def test_cancel_stops_the_grandchildren(tool_ctx: ToolContext) -> None:
    # REPL の Ctrl+C はターンを取り消し、取り消しの後始末が子孫を止める
    pid_file = tool_ctx.workspace_root / "pid.txt"
    run = asyncio.create_task(Bash().run(Bash.Input(command=_sleeper(pid_file)), tool_ctx))
    pid = await _pid_from(pid_file)
    run.cancel()
    with pytest.raises(asyncio.CancelledError):
        await run
    assert await _gone(pid)


@on_windows
async def test_stopping_an_exited_child_stops_only_its_own_grandchildren(tmp_path: Path) -> None:
    pid_file = tmp_path / "pid.txt"
    # 子は動き出してすぐ孫を起こす。止めて起こし Job に入れてから動かすので、孫も Job に入る
    grandchild = _sleeper_code(pid_file)
    spawn = f"import subprocess,sys;subprocess.Popen([sys.executable,'-c',{grandchild!r}])"
    first = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        spawn,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
        **isolate_kwargs(WINDOWS),
    )
    adopt(first, WINDOWS)
    await first.wait()
    left = await _pid_from(pid_file)
    other = await asyncio.create_subprocess_exec(
        sys.executable, "-c", "import time;time.sleep(100)", **isolate_kwargs(WINDOWS)
    )
    adopt(other, WINDOWS)
    try:
        assert _alive(left)
        await kill_tree(first, WINDOWS)
        assert await _gone(left)
        assert other.returncode is None and _alive(other.pid)
    finally:
        await kill_tree(other, WINDOWS)


@on_windows
async def test_closing_the_background_registry_stops_the_grandchildren(tmp_path: Path) -> None:
    registry = BackgroundProcessRegistry(tmp_path / "logs")
    pid_file = tmp_path / "pid.txt"
    task = await registry.spawn(_sleeper(pid_file), cwd=tmp_path, env=dict(os.environ))
    pid = await _pid_from(pid_file)
    assert task.running
    await registry.aclose()
    assert await _gone(pid)


@on_windows
async def test_closing_the_background_registry_removes_the_logs(tmp_path: Path) -> None:
    # 子孫がログを掴んだまま片付けると、消せずに残る（片付けは失敗を黙って飛ばす）
    registry = BackgroundProcessRegistry(tmp_path / "logs")
    await registry.spawn("sleep 30; echo done", cwd=tmp_path, env=dict(os.environ))
    await asyncio.sleep(0.3)
    await registry.aclose()
    assert not (tmp_path / "logs").exists()


@on_windows
async def test_closing_the_registry_after_the_command_ended_removes_the_logs(
    tmp_path: Path,
) -> None:
    # 親の bash が終わった後も、孫がログを掴んでいる
    registry = BackgroundProcessRegistry(tmp_path / "logs")
    task = await registry.spawn("sleep 30 & echo started", cwd=tmp_path, env=dict(os.environ))
    await task.proc.wait()
    await registry.aclose()
    assert not (tmp_path / "logs").exists()


@on_windows
async def test_background_output_is_read_line_by_line(tmp_path: Path) -> None:
    registry = BackgroundProcessRegistry(tmp_path / "logs")
    # 1 回目を読み終えて合図するまで、書きかけの行のまま待つ
    command = "printf '一行目\\n二行'; until [ -e release ]; do sleep 0.05; done; printf '目\\n'"
    try:
        task = await registry.spawn(command, cwd=tmp_path, env=dict(os.environ))
        for _ in range(100):
            if task.log_path.stat().st_size >= len("一行目\n二行".encode()):
                break
            await asyncio.sleep(0.05)
        first = registry.read_new_output(task)
        (tmp_path / "release").touch()
        await asyncio.wait_for(task.proc.wait(), timeout=30)
        second = registry.read_new_output(task)
        assert (first, second) == ("一行目\n", "二行目\n")
    finally:
        await registry.aclose()


# 検査が読んだ文のとおりに Git Bash が動くこと。逆斜線の数が変わると、検査の読んだ文には無い
# コマンドが動く（2 つ目は、echo 1 つのはずが後ろの echo PWNED まで動く）
_AS_WRITTEN = [
    (r"printf '%s\n' 'a\\b'", r"a\\b"),
    (r"echo \\\| echo PWNED", r"\| echo PWNED"),
    (r"printf '%s\n' a\\\\b", r"a\\b"),
]


@on_windows
@pytest.mark.parametrize(("command", "expected"), _AS_WRITTEN)
async def test_bash_runs_the_command_as_written(
    tool_ctx: ToolContext, command: str, expected: str
) -> None:
    res = await Bash().run(Bash.Input(command=command), tool_ctx)
    assert not res.is_error, res.output
    assert res.output.splitlines() == [expected]


@on_windows
async def test_background_runs_the_command_as_written(tmp_path: Path) -> None:
    registry = BackgroundProcessRegistry(tmp_path / "logs")
    task = await registry.spawn(r"echo \\\| echo PWNED", cwd=tmp_path, env=dict(os.environ))
    await task.proc.wait()
    assert registry.read_new_output(task).splitlines() == [r"\| echo PWNED"]
    await registry.aclose()


@on_windows
async def test_hooks_run_the_command_as_written(tmp_path: Path) -> None:
    runner = HookRunner(HookConfig(post_tool_use=[r"printf '%s' 'a\\b' > out.txt"]), tmp_path)
    await runner.post_tool_use(ToolUse(id="1", name="bash", input={}), ToolResult(output="ok"))
    assert (tmp_path / "out.txt").read_text(encoding="utf-8") == r"a\\b"


@on_windows
async def test_a_child_left_in_the_background_survives_a_normal_end(tool_ctx: ToolContext) -> None:
    # POSIX の前景と同じく、正常に終わったコマンドが cmd & で残した子は止めない
    # （Job は空になるまで閉じない。SATSUMAESTRO が終わるとハンドルが閉じて止まる）
    pid_file = tool_ctx.workspace_root / "pid.txt"
    res = await Bash().run(
        Bash.Input(command=f"{_sleeper(pid_file)} >/dev/null 2>&1 &", timeout_s=30), tool_ctx
    )
    assert not res.is_error, res.output
    pid = await _pid_from(pid_file)
    try:
        await asyncio.sleep(0.5)
        # 次の子を起こしても（空の Job を片付ける時）、残した子は止まらない
        await Bash().run(Bash.Input(command="true"), tool_ctx)
        assert _alive(pid)
    finally:
        os.kill(pid, 9)  # Windows の os.kill は TerminateProcess
