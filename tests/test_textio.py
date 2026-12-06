"""テキストファイルの読み書き（改行・BOM・モードを保つ）と、子の出力の復号・子の環境。"""

from __future__ import annotations

import errno
import json
import locale
import logging
import os
import stat
from pathlib import Path
from types import SimpleNamespace

import pytest

from satsumaestro.osdep import proctext, textio
from satsumaestro.osdep.host import Host
from satsumaestro.osdep.proctext import child_env, console_codepage, decode_output
from satsumaestro.osdep.textio import (
    TextFile,
    read_existing,
    read_text_file,
    replace_atomic,
    write_text_file,
)
from satsumaestro.security.sandbox import Isolation, bash_environment
from satsumaestro.tools.base import ToolContext
from satsumaestro.tools.builtins.append_file import AppendFile
from satsumaestro.tools.builtins.edit_file import EditFile
from satsumaestro.tools.builtins.grep_search import GrepSearch
from satsumaestro.tools.builtins.notebook_edit import NotebookEdit
from satsumaestro.tools.builtins.read_file import ReadFile
from satsumaestro.tools.builtins.write_file import WriteFile
from satsumaestro.tools.read_ledger import ReadLedger
from satsumaestro.util.jsonl import write_atomic

POSIX = Host("posix", "arm64")
WINDOWS = Host("windows", "AMD64")
BOM = b"\xef\xbb\xbf"


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def _default_mode() -> int:
    umask = os.umask(0)
    os.umask(umask)
    return 0o666 & ~umask


# ── 読む ──


@pytest.mark.parametrize(
    ("data", "text", "newline"),
    [
        (b"a\r\nb\r\n", "a\nb\n", "\r\n"),
        (b"a\nb\n", "a\nb\n", "\n"),
        (b"a\r\nb\n", "a\nb\n", "\n"),  # 混在は \n に寄る
        (b"a\rb\r\n", "a\nb\n", "\n"),  # 単独の \r も行の区切り（今の read_text と同じ）
        (b"no newline", "no newline", None),  # 改行の形が分からないので本文のまま書く
        (b"", "", None),
    ],
)
def test_read_text_file_normalizes_newlines(
    tmp_path: Path, data: bytes, text: str, newline: str | None
) -> None:
    f = tmp_path / "f.txt"
    f.write_bytes(data)
    assert read_text_file(f) == TextFile(text, newline, False)


def test_read_text_file_strips_and_remembers_the_bom(tmp_path: Path) -> None:
    f = tmp_path / "f.txt"
    f.write_bytes(BOM + b"a\r\nb\r\n")
    assert read_text_file(f) == TextFile("a\nb\n", "\r\n", True)


def test_read_text_file_refuses_non_utf8(tmp_path: Path) -> None:
    f = tmp_path / "f.txt"
    f.write_bytes("日本語".encode("cp932"))
    with pytest.raises(UnicodeDecodeError):
        read_text_file(f)
    assert read_text_file(f, errors="replace").text.count("�") > 0


def test_read_existing_is_none_for_a_missing_file(tmp_path: Path) -> None:
    assert read_existing(tmp_path / "missing.txt") is None


# ── 書く ──


def test_write_text_file_converts_to_the_given_newline(tmp_path: Path) -> None:
    f = tmp_path / "f.txt"
    write_text_file(f, "a\nb\r\nc\n", newline="\r\n", bom=True)
    # モデルが渡した \r\n を \r\r\n にしない。
    assert f.read_bytes() == BOM + b"a\r\nb\r\nc\r\n"


def test_write_text_file_writes_lf_text_as_is(tmp_path: Path) -> None:
    f = tmp_path / "f.txt"
    write_text_file(f, "a\r\nb\n")
    assert f.read_bytes() == b"a\r\nb\n"


@pytest.mark.parametrize(
    ("newline", "expected"),
    [("\n", b"x\ny\nz\n"), ("\r\n", b"x\r\ny\r\nz\r\n")],
)
def test_write_text_file_brings_the_text_to_the_files_newline(
    tmp_path: Path, newline: str, expected: bytes
) -> None:
    f = tmp_path / "f.txt"
    write_text_file(f, "x\r\ny\rz\n", newline=newline)
    assert f.read_bytes() == expected


def test_replace_atomic_leaves_a_file_at_the_old_temporary_name_alone(tmp_path: Path) -> None:
    f = tmp_path / "f.py"
    f.write_bytes(b"print(1)\n")
    mine = tmp_path / ".f.py.tmp"
    mine.write_bytes(b"user data\n")
    replace_atomic(f, b"print(2)\n")
    assert f.read_bytes() == b"print(2)\n"
    assert mine.read_bytes() == b"user data\n"
    assert list(tmp_path.glob("*.tmp")) == [mine]


@pytest.mark.posix_only  # 権限ビットを写すのは POSIX だけ
def test_replace_atomic_creates_a_new_temporary_file_readable_only_by_the_owner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened: list[tuple[int, int]] = []
    real_open = os.open

    def spy(path: str | os.PathLike[str], flags: int, mode: int = 0o777) -> int:
        opened.append((flags, mode))
        return real_open(path, flags, mode)

    monkeypatch.setattr(textio.os, "open", spy)
    secret = tmp_path / "secret.txt"
    secret.write_bytes(b"old")
    secret.chmod(0o600)
    replace_atomic(secret, b"new")
    replace_atomic(tmp_path / "new.txt", b"x")
    assert [mode for _, mode in opened] == [0o600, 0o666]
    assert all(flags & os.O_EXCL and flags & os.O_CREAT for flags, _ in opened)
    assert _mode(secret) == 0o600 and _mode(tmp_path / "new.txt") == _default_mode()


def test_replace_atomic_gives_up_when_every_temporary_name_is_taken(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(textio.secrets, "token_hex", lambda n: "taken")
    (tmp_path / ".f.txt.taken.tmp").write_bytes(b"someone else")
    with pytest.raises(FileExistsError):
        replace_atomic(tmp_path / "f.txt", b"x")
    assert (tmp_path / ".f.txt.taken.tmp").read_bytes() == b"someone else"


@pytest.mark.posix_only  # 権限ビットを写すのは POSIX だけ
def test_replace_atomic_keeps_the_mode_of_the_old_file(tmp_path: Path) -> None:
    f = tmp_path / "run.sh"
    f.write_bytes(b"#!/bin/sh\n")
    f.chmod(0o755)
    replace_atomic(f, b"#!/bin/sh\necho hi\n")
    assert _mode(f) == 0o755
    assert f.read_bytes() == b"#!/bin/sh\necho hi\n"
    assert list(tmp_path.glob("*.tmp")) == []


def test_replace_atomic_new_file_uses_the_default_mode(tmp_path: Path) -> None:
    f = tmp_path / "sub" / "new.txt"
    replace_atomic(f, b"x")
    assert _mode(f) == _default_mode()


def test_replace_atomic_refuses_a_directory(tmp_path: Path) -> None:
    with pytest.raises(IsADirectoryError):
        replace_atomic(tmp_path, b"x")
    assert list(tmp_path.parent.glob(f".{tmp_path.name}.*.tmp")) == []


def test_replace_atomic_does_not_copy_the_mode_on_windows(tmp_path: Path) -> None:
    # Windows のモードは読み取り専用の印だけ。tmp に写すと、置き換えに失敗した tmp を消せない。
    f = tmp_path / "f.txt"
    f.write_bytes(b"old")
    f.chmod(0o444)
    if os.name == "nt":
        # 実機の Windows は、読み取り専用のファイルを os.replace で置き換えられない。書き込みは
        # 待たずに失敗として返り、元の中身が残り、tmp は消せている（ファイル系のツールは、その
        # 手前の write_text_file で読み取り専用として断る）
        with pytest.raises(PermissionError):
            replace_atomic(f, b"new", WINDOWS)
        assert f.read_bytes() == b"old"
        assert list(tmp_path.glob("*.tmp")) == []
        return
    replace_atomic(f, b"new", WINDOWS)
    assert f.read_bytes() == b"new"
    assert _mode(f) == _default_mode()


def _refuse_chmod(path: object, mode: int) -> None:
    raise PermissionError(errno.EPERM, "Operation not permitted")


@pytest.mark.posix_only  # 権限ビットを写すのは POSIX だけ
def test_replace_atomic_writes_and_logs_when_the_mode_cannot_be_copied(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    # chmod を受け付けない置き場でも書き込みは通し、権限が変わったことをログに残す
    f = tmp_path / "tool"
    f.write_bytes(b"old")
    f.chmod(0o755)
    monkeypatch.setattr(textio.os, "chmod", _refuse_chmod)
    with caplog.at_level(logging.WARNING, logger=textio.__name__):
        replace_atomic(f, b"new")
    assert f.read_bytes() == b"new"
    assert _mode(f) == 0o600
    assert list(tmp_path.glob("*.tmp")) == []
    assert [r.getMessage() for r in caplog.records] == [
        f"{f} is written with mode 600, not 755: [Errno 1] Operation not permitted"
    ]


@pytest.mark.posix_only  # 権限ビットを写すのは POSIX だけ
def test_replace_atomic_logs_nothing_when_a_refused_mode_is_already_there(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    f = tmp_path / "f.json"
    f.write_bytes(b"old")
    f.chmod(0o600)
    monkeypatch.setattr(textio.os, "chmod", _refuse_chmod)
    with caplog.at_level(logging.WARNING, logger=textio.__name__):
        replace_atomic(f, b"new")
    assert f.read_bytes() == b"new"
    assert _mode(f) == 0o600
    assert caplog.records == []


def test_replace_atomic_copies_only_the_permission_bits(tmp_path: Path) -> None:
    f = tmp_path / "tool"
    f.write_bytes(b"old")
    f.chmod(0o4755)
    if not f.stat().st_mode & stat.S_ISUID:
        pytest.skip("this filesystem does not keep the setuid bit")
    replace_atomic(f, b"new")
    assert _mode(f) == 0o755


@pytest.mark.posix_only  # 権限ビットを写すのは POSIX だけ
def test_session_jsonl_keeps_lf_and_mode(tmp_path: Path) -> None:
    f = tmp_path / "s.jsonl"
    f.write_bytes(b"{}\n")
    f.chmod(0o600)
    write_atomic(f, [{"a": "日本"}, {"b": 2}])
    assert f.read_bytes() == '{"a": "日本"}\n{"b": 2}\n'.encode()
    assert _mode(f) == 0o600


# ── ファイル系のツール ──


async def test_edit_file_keeps_crlf(tool_ctx: ToolContext) -> None:
    f = tool_ctx.workspace_root / "f.txt"
    f.write_bytes(b"a\r\nb\r\nc\r\n")
    res = await EditFile().run(EditFile.Input(path="f.txt", old="b", new="B\r\nB2"), tool_ctx)
    assert not res.is_error, res.output
    assert f.read_bytes() == b"a\r\nB\r\nB2\r\nc\r\n"


async def test_append_file_keeps_crlf(tool_ctx: ToolContext) -> None:
    f = tool_ctx.workspace_root / "f.txt"
    f.write_bytes(b"a\r\nb\r\n")
    res = await AppendFile().run(AppendFile.Input(path="f.txt", content="c\nd\n"), tool_ctx)
    assert not res.is_error, res.output
    assert f.read_bytes() == b"a\r\nb\r\nc\r\nd\r\n"


async def test_write_file_overwrite_keeps_crlf(tool_ctx: ToolContext) -> None:
    f = tool_ctx.workspace_root / "f.txt"
    f.write_bytes(b"old\r\n")
    res = await WriteFile().run(WriteFile.Input(path="f.txt", content="x\ny\n"), tool_ctx)
    assert not res.is_error, res.output
    assert f.read_bytes() == b"x\r\ny\r\n"


async def test_write_file_overwrite_keeps_lf(tool_ctx: ToolContext) -> None:
    f = tool_ctx.workspace_root / "f.txt"
    f.write_bytes(b"old\n")
    await WriteFile().run(WriteFile.Input(path="f.txt", content="x\ny\n"), tool_ctx)
    assert f.read_bytes() == b"x\ny\n"


async def test_write_file_brings_crlf_text_to_an_lf_file(tool_ctx: ToolContext) -> None:
    f = tool_ctx.workspace_root / "f.txt"
    f.write_bytes(b"old\n")
    await WriteFile().run(WriteFile.Input(path="f.txt", content="x\r\ny\n"), tool_ctx)
    assert f.read_bytes() == b"x\ny\n"


async def test_write_file_over_a_file_without_line_endings_writes_the_text_as_given(
    tool_ctx: ToolContext,
) -> None:
    f = tool_ctx.workspace_root / "run.bat"
    f.write_bytes(b"echo hi")
    content = "@echo off\r\necho hi\r\n"
    await WriteFile().run(WriteFile.Input(path="run.bat", content=content), tool_ctx)
    assert f.read_bytes() == content.encode()


async def test_write_file_new_file_is_written_as_is(tool_ctx: ToolContext) -> None:
    f = tool_ctx.workspace_root / "new.txt"
    await WriteFile().run(WriteFile.Input(path="new.txt", content="x\r\ny\n"), tool_ctx)
    assert f.read_bytes() == b"x\r\ny\n"


async def test_mixed_newlines_are_written_as_lf(tool_ctx: ToolContext) -> None:
    # 混在のファイルは行ごとには保たない（今と同じく \n に寄る）。
    f = tool_ctx.workspace_root / "f.txt"
    f.write_bytes(b"a\r\nb\nc\n")
    await EditFile().run(EditFile.Input(path="f.txt", old="c", new="C"), tool_ctx)
    assert f.read_bytes() == b"a\nb\nC\n"


@pytest.mark.parametrize("tool", ["edit", "append", "write"])
@pytest.mark.posix_only  # 実行権限は POSIX だけ
async def test_file_tools_keep_the_executable_bit(tool_ctx: ToolContext, tool: str) -> None:
    f = tool_ctx.workspace_root / "run.sh"
    f.write_bytes(b"#!/bin/sh\necho a\n")
    f.chmod(0o755)
    if tool == "edit":
        res = await EditFile().run(EditFile.Input(path="run.sh", old="a", new="b"), tool_ctx)
    elif tool == "append":
        res = await AppendFile().run(AppendFile.Input(path="run.sh", content="echo c\n"), tool_ctx)
    else:
        res = await WriteFile().run(
            WriteFile.Input(path="run.sh", content="#!/bin/sh\necho d\n"), tool_ctx
        )
    assert not res.is_error, res.output
    assert _mode(f) == 0o755


async def test_bom_is_hidden_from_the_model_and_kept_on_disk(tool_ctx: ToolContext) -> None:
    f = tool_ctx.workspace_root / "f.txt"
    f.write_bytes(BOM + b"a\nb\n")
    read = await ReadFile().run(ReadFile.Input(path="f.txt"), tool_ctx)
    assert read.output == "     1\ta\n     2\tb\n"
    ranged = await ReadFile().run(ReadFile.Input(path="f.txt", offset=1, limit=1), tool_ctx)
    assert ranged.output.startswith("     1\ta\n[read_file: showing lines 1-1 of 2.")
    await EditFile().run(EditFile.Input(path="f.txt", old="a", new="A"), tool_ctx)
    assert f.read_bytes() == BOM + b"A\nb\n"
    await WriteFile().run(WriteFile.Input(path="f.txt", content="x\n"), tool_ctx)
    assert f.read_bytes() == BOM + b"x\n"


async def test_grep_search_does_not_show_the_bom(tool_ctx: ToolContext) -> None:
    # read_file・edit_file と同じ本文で見せる（1 行目に BOM を付けない）。
    (tool_ctx.workspace_root / "f.txt").write_bytes(BOM + b"alpha\r\nbeta\r\n")
    res = await GrepSearch().run(GrepSearch.Input(pattern="alpha"), tool_ctx)
    assert res.output == "f.txt:1:alpha"


async def test_read_file_shows_crlf_files_with_lf(tool_ctx: ToolContext) -> None:
    (tool_ctx.workspace_root / "f.txt").write_bytes(b"a\r\nb\r\nc\r\n")
    whole = await ReadFile().run(ReadFile.Input(path="f.txt"), tool_ctx)
    assert whole.output == "     1\ta\n     2\tb\n     3\tc\n"
    ranged = await ReadFile().run(ReadFile.Input(path="f.txt", offset=2, limit=1), tool_ctx)
    assert ranged.output.startswith("     2\tb\n[read_file: showing lines 2-2 of 3.")


async def test_reading_a_bom_file_does_not_look_stale(tool_ctx: ToolContext) -> None:
    # 読んだ時点と同じ中身なら、edit_file の不一致に「読んだ後で変わった」を添えない。
    tool_ctx.reads = ReadLedger()
    f = tool_ctx.workspace_root / "f.txt"
    f.write_bytes(BOM + b"a\r\nb\r\n")
    await ReadFile().run(ReadFile.Input(path="f.txt"), tool_ctx)
    res = await EditFile().run(EditFile.Input(path="f.txt", old="zzz", new="y"), tool_ctx)
    assert res.is_error
    assert "since you last read it" not in res.output


async def test_notebook_edit_keeps_crlf_and_bom(tool_ctx: ToolContext) -> None:
    nb = {"cells": [{"id": "c1", "cell_type": "code", "source": "1", "metadata": {}}]}
    f = tool_ctx.workspace_root / "n.ipynb"
    f.write_bytes(BOM + json.dumps(nb, indent=1).replace("\n", "\r\n").encode() + b"\r\n")
    res = await NotebookEdit().run(
        NotebookEdit.Input(notebook_path="n.ipynb", cell_id="c1", new_source="2"), tool_ctx
    )
    assert not res.is_error, res.output
    data = f.read_bytes()
    assert data.startswith(BOM) and data.count(b"\n") == data.count(b"\r\n") > 1
    assert json.loads(data[len(BOM) :])["cells"][0]["source"] == "2"


# ── 子の出力と環境 ──


def test_posix_decode_is_unchanged() -> None:
    data = b"ok\r\n\xff\xfe end"
    assert decode_output(data, POSIX) == data.decode(errors="replace")


def test_windows_decode_reads_each_line_as_utf8_or_the_codepage() -> None:
    data = "git: 日本語\r\n".encode() + "dir: 日本語\r\n".encode("cp932") + b"\xb8\n"
    assert decode_output(data, WINDOWS, codepage="cp932") == "git: 日本語\ndir: 日本語\nｸ\n"


def test_windows_decode_replaces_what_neither_can_read() -> None:
    assert decode_output(b"\x81\n", WINDOWS, codepage="cp932") == "�\n"


def test_console_codepage_falls_back_to_the_locale_off_windows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Windows でも、コンソールを訊く口が無い（POSIX と同じ）ことにして確かめる
    monkeypatch.delattr(proctext.ctypes, "windll", raising=False)
    assert console_codepage() == locale.getencoding()


def _fake_console(monkeypatch: pytest.MonkeyPatch, codepage: int, oem: int = 20127) -> None:
    # 0 はコンソールが無いとき（OEM のコードページで読む。20127 は Python に無い）
    kernel32 = SimpleNamespace(GetConsoleOutputCP=lambda: codepage, GetOEMCP=lambda: oem)
    windll = SimpleNamespace(kernel32=kernel32)
    monkeypatch.setattr(proctext.ctypes, "windll", windll, raising=False)


def test_console_codepage_names_the_codepage_of_the_console(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fake_console(monkeypatch, 932)
    assert console_codepage() == "cp932"


@pytest.mark.parametrize("codepage", [20127, 28591, 54936, 0])
def test_console_codepage_falls_back_when_python_has_no_such_codec(
    monkeypatch: pytest.MonkeyPatch, codepage: int
) -> None:
    _fake_console(monkeypatch, codepage)
    assert console_codepage() == locale.getencoding()
    # 復号は落ちない。
    assert decode_output(b"ok\r\n", WINDOWS) == "ok\n"


def test_child_env_adds_pythonioencoding_only_on_windows() -> None:
    base = {"PATH": "/bin"}
    assert child_env(base, POSIX) == base
    assert child_env(base, WINDOWS) == {"PATH": "/bin", "PYTHONIOENCODING": "utf-8"}
    mine = {"PYTHONIOENCODING": "cp932"}
    assert child_env(mine, WINDOWS) == mine


@pytest.mark.posix_only  # Windows の bash の環境には PYTHONIOENCODING を足す
def test_bash_environment_on_posix_has_no_pythonioencoding() -> None:
    env = bash_environment({"PATH": "/bin"}, isolation=Isolation())
    assert "PYTHONIOENCODING" not in env


def test_allow_list_still_hands_pythonioencoding_to_children_on_windows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(proctext, "current_host", lambda: WINDOWS)
    env = bash_environment(
        {"PATH": "/bin", "PYTHONIOENCODING": "latin-1"},
        isolation=Isolation(env_mode="allow-list"),
    )
    assert env["PYTHONIOENCODING"] == "utf-8"
