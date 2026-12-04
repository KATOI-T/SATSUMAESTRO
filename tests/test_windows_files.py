"""Windows のファイルとパス（MSYS の形・使えない名前・別の共有・読み取り専用・消し方・LSP）。"""

from __future__ import annotations

import ctypes
import errno
import ntpath
import os
import stat
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from satsumaestro.cli import render as render_mod
from satsumaestro.config.models import RuntimeConfig
from satsumaestro.osdep import files
from satsumaestro.osdep import paths as paths_mod
from satsumaestro.osdep import process as process_mod
from satsumaestro.osdep import shell as shell_mod
from satsumaestro.osdep import textio as textio_mod
from satsumaestro.osdep.host import Host
from satsumaestro.osdep.paths import (
    foreign_share,
    msys_to_windows,
    same_file_uri,
    windows_path_problem,
)
from satsumaestro.osdep.process import launch_argv, which
from satsumaestro.osdep.shell import POSIX_SHELL, current_shell, host_path
from satsumaestro.osdep.textio import ReadOnlyFileError, replace_atomic, write_text_file
from satsumaestro.security import enforcer as enforcer_mod
from satsumaestro.security import policy as policy_mod
from satsumaestro.security.enforcer import PermissionMode, classify
from satsumaestro.security.jail import WorkspaceJail
from satsumaestro.security.policy import rule_input
from satsumaestro.tools import fs_errors
from satsumaestro.tools.base import ToolContext
from satsumaestro.tools.builtins.append_file import AppendFile
from satsumaestro.tools.builtins.delete_path import DeletePath
from satsumaestro.tools.builtins.edit_file import EditFile
from satsumaestro.tools.builtins.read_file import ReadFile
from satsumaestro.tools.builtins.write_file import WriteFile
from satsumaestro.util.errors import PathEscapeError, UnusablePathError

WINDOWS = Host("windows", "AMD64")
POSIX = Host("posix", "arm64")
GIT = r"C:\Program Files\Git"
TEMP = r"C:\Users\me\AppData\Local\Temp"
BS = "\\"

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows の実物で確かめる")


def _ctx(root: Path) -> ToolContext:
    jail = WorkspaceJail(root)
    return ToolContext(workspace_root=jail.root, jail=jail, config=RuntimeConfig())


# ── MSYS のパスの写し（Git for Windows の mount と cygpath -w で確かめた表） ──


@pytest.mark.parametrize(
    ("word", "expected"),
    [
        ("/c/Users/me", r"C:\Users\me"),
        ("/C/x", r"C:\x"),
        ("/c", "C:\\"),
        ("/q/x", r"Q:\x"),  # 無いドライブも 1 文字ならドライブ
        ("/tmp", TEMP),
        ("/tmp/x", TEMP + r"\x"),
        ("/TMP/x", TEMP + r"\x"),  # /tmp のマウントは名前の大小を区別しない
        ("/bin/ls", GIT + r"\usr\bin\ls"),  # /bin は /usr/bin のマウント
        ("/BIN/ls", GIT + r"\BIN\ls"),  # /bin のマウントは区別する（Git の入れ先の bin）
        ("/usr/bin/ls", GIT + r"\usr\bin\ls"),
        ("/etc/x", GIT + r"\etc\x"),
        ("/", GIT),
        ("/cygdrive/d/x", GIT + r"\cygdrive\d\x"),  # Git for Windows の cygdrive の接頭辞は /
        ("/mnt/c/x", GIT + r"\mnt\c\x"),  # WSL の形は Git Bash では Git の入れ先の下
        ("//server/share/x", r"\\server\share\x"),
        ("rel/x", "rel/x"),
        ("C:/x", "C:/x"),
        ("~/x", "~/x"),
    ],
)
def test_msys_paths_are_read_like_git_bash(word: str, expected: str) -> None:
    assert msys_to_windows(word, root=GIT, temp=TEMP) == expected


@pytest.mark.parametrize(
    ("word", "expected"),
    [
        ("/./c/Users/me", r"C:\Users\me"),
        ("/x/../c/Users/me", r"C:\Users\me"),
        ("///c/Users/me", r"C:\Users\me"),
        ("/tmp/../c/Users", r"C:\Users"),
        ("/c/Users/../..", GIT),
        ("/etc/./x", GIT + r"\etc\x"),
        ("/proc/cygdrive/c/Users/me", r"C:\Users\me"),
        ("/proc/cygdrive/tmp/x", TEMP + r"\x"),
        ("/proc/self/root/c/Users", r"C:\Users"),
        ("/proc/12/root/c/x", r"C:\x"),
        ("/proc/self/root", GIT),
        ("/proc/self/root/tmp/x", TEMP + r"\x"),
        ("/proc/self/root/proc/cygdrive/c", "C:\\"),
        ("/proc/self/root/c/ws/..", "C:\\"),
        ("/proc/self/root/../c/Users", r"C:\Users"),
        ("/c/proc/self/root/x", r"C:\proc\self\root\x"),
        ("/proc/self/cwd/x", GIT + r"\proc\self\cwd\x"),
        ("/proc/self/rootx/c", GIT + r"\proc\self\rootx\c"),
    ],
)
def test_msys_paths_are_folded_before_they_are_read(word: str, expected: str) -> None:
    # 畳まずに写すと、/./c/Users が Git の入れ先の下に見え、jail が外れる
    assert msys_to_windows(word, root=GIT, temp=TEMP) == expected


def test_msys_paths_without_git_bash_keep_only_the_drive_form() -> None:
    assert msys_to_windows("/c/x", root=None, temp=None) == r"C:\x"
    assert msys_to_windows("/etc/x", root=None, temp=None) == "/etc/x"
    assert msys_to_windows("/tmp/x", root=None, temp=None) == "/tmp/x"


def test_posix_reads_shell_paths_as_written() -> None:
    assert host_path("/c/Users/me", POSIX) == "/c/Users/me"
    assert current_shell(POSIX) is POSIX_SHELL and POSIX_SHELL.root == "/"


def test_windows_reads_shell_paths_under_the_git_bash_it_found(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(shell_mod, "shell_root", lambda host=None: GIT)
    monkeypatch.delenv("TMP", raising=False)
    monkeypatch.setenv("TEMP", TEMP)
    assert host_path("/c/Users/me", WINDOWS) == r"C:\Users\me"
    assert host_path("/etc/x", WINDOWS) == GIT + r"\etc\x"
    assert host_path("/tmp/x", WINDOWS) == TEMP + r"\x"
    assert host_path("rel/x", WINDOWS) == "rel/x"


@pytest.mark.parametrize(
    ("environ", "expected"),
    [
        ({"TMP": r"D:\scratch", "TEMP": TEMP}, r"D:\scratch\x"),
        ({"TEMP": TEMP}, TEMP + r"\x"),
        ({"USERPROFILE": r"C:\Users\me"}, r"C:\Users\me\x"),
    ],
)
def test_tmp_is_where_git_bash_mounts_it(
    monkeypatch: pytest.MonkeyPatch, environ: dict[str, str], expected: str
) -> None:
    # Git Bash の /tmp は GetTempPathW の場所（TMP → TEMP → USERPROFILE → Windows のフォルダ）
    monkeypatch.setattr(shell_mod, "shell_root", lambda host=None: GIT)
    for name in ("TMP", "TEMP", "USERPROFILE", "SystemRoot"):
        monkeypatch.delenv(name, raising=False)
    for name, value in environ.items():
        monkeypatch.setenv(name, value)
    assert host_path("/tmp/x", WINDOWS) == expected


@pytest.mark.parametrize(("answer", "expected"), [(r"C:\WINDOWS", r"C:\WINDOWS\x"), ("", None)])
def test_tmp_without_temp_variables_is_in_the_windows_directory(
    monkeypatch: pytest.MonkeyPatch, answer: str, expected: str | None
) -> None:
    # 最後は環境変数の SystemRoot でなく、GetTempPathW と同じく Windows の API に聞く
    monkeypatch.setattr(shell_mod, "shell_root", lambda host=None: GIT)
    for name in ("TMP", "TEMP", "USERPROFILE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("SystemRoot", r"D:\elsewhere")

    def windows_directory(buffer: Any, size: int) -> int:
        buffer.value = answer
        return len(answer)

    kernel32 = SimpleNamespace(GetWindowsDirectoryW=windows_directory)
    fake = SimpleNamespace(
        windll=SimpleNamespace(kernel32=kernel32),
        create_unicode_buffer=ctypes.create_unicode_buffer,
    )
    monkeypatch.setattr(shell_mod, "ctypes", fake)
    # 取れなければ、Git の入れ先の下の tmp（Git Bash が temp を持たないときと同じ）
    assert host_path("/tmp/x", WINDOWS) == (expected or GIT + r"\tmp\x")


# ── Windows で使えないパス（文字列だけ。どの OS でも） ──


@pytest.mark.parametrize(
    "path",
    [
        "a.txt",
        "src/app.py",
        "src\\app.py",
        "..\\a.txt",
        ".gitignore",
        "a.b.c",
        "CONSOLE.txt",  # 予約名は CON そのもの（拡張子の前まで）
        "my-con.txt",
        "C:\\Users\\me\\proj\\a.txt",
        "C:/Users/me/proj/a.txt",
        "\\\\server\\share\\x.txt",
        ".",
        "",
    ],
)
def test_usable_windows_paths(path: str) -> None:
    assert windows_path_problem(path) is None


@pytest.mark.parametrize(
    ("path", "word"),
    [
        ("a.txt:s", "alternate data stream"),
        ("C:\\proj\\a.txt::$DATA", "alternate data stream"),
        (".satsuma::$INDEX_ALLOCATION", "alternate data stream"),
        ("NUL", "reserved device name"),
        ("nul.txt", "reserved device name"),
        ("src/CON", "reserved device name"),
        ("com1.log", "reserved device name"),
        ("COM\u00b9", "reserved device name"),
        ("lpt9.tar.gz", "reserved device name"),
        ("conin$", "reserved device name"),
        ("a.", "ends with a dot or a space"),
        (".git.", "ends with a dot or a space"),
        (".satsuma ", "ends with a dot or a space"),
        ("dir./x.txt", "ends with a dot or a space"),
        ("\\x", "drive root"),
        ("/x", "drive root"),
        ("C:x", "drive-relative"),
        ("C:", "drive-relative"),
        ("\\\\?\\C:\\x", "prefixes"),
        ("//./C:/x", "prefixes"),
    ],
)
def test_unusable_windows_paths(path: str, word: str) -> None:
    problem = windows_path_problem(path)
    assert problem is not None and word in problem


def test_the_jail_on_posix_takes_the_path_as_written(tmp_path: Path) -> None:
    # POSIX では書かれたまま（MSYS の写しも名前の検査もしない）
    jail = WorkspaceJail(tmp_path, host=POSIX)
    assert jail.written_form("/c/Users/x") == "/c/Users/x"
    assert jail.written_form("a.txt:s") == "a.txt:s"


@pytest.mark.parametrize(
    "raw", ["a.txt:s", "NUL", "nul.txt", ".satsuma.", ".git ", "C:x", BS + "x"]
)
def test_the_windows_jail_refuses_names_windows_reads_differently(tmp_path: Path, raw: str) -> None:
    # 名前の検査は文字列だけを見るので、解決する前に断る
    jail = WorkspaceJail(tmp_path, host=WINDOWS)
    with pytest.raises(UnusablePathError, match="path not usable on Windows"):
        jail.resolve(raw)
    with pytest.raises(UnusablePathError):
        jail.written_form(raw)
    assert not jail.is_inside(raw) and not jail.hides(raw)


def test_the_windows_jail_refuses_a_nul_in_the_path(tmp_path: Path) -> None:
    with pytest.raises(PathEscapeError, match="cannot be resolved"):
        WorkspaceJail(tmp_path, host=WINDOWS).resolve("a\x00b.txt")


# ── 別の共有を指すパス（触れるだけで、そのサーバへ接続する） ──


@pytest.mark.parametrize(
    ("path", "root", "foreign"),
    [
        (r"\\evilhost\share\x", r"C:\proj", True),
        ("//evilhost/share/x", r"C:\proj", True),
        (r"\\evilhost", r"C:\proj", True),
        (r"\\?\C:\x", r"C:\proj", True),
        (r"\\.\pipe\x", r"C:\proj", True),
        (r"\\fs\other\x", r"\\fs\proj\w", True),
        (r"\\FS\Proj\x", r"\\fs\proj\w", False),  # 作業ディレクトリと同じ共有
        (r"C:\x", r"C:\proj", False),
        ("src/a.py", r"C:\proj", False),
    ],
)
def test_foreign_shares_are_told_from_the_string(path: str, root: str, foreign: bool) -> None:
    assert foreign_share(path, root, WINDOWS) is foreign
    assert foreign_share(path, root, POSIX) is False


@pytest.fixture
def touched(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Windows として動かし、``evilhost`` を含むパスに届いたファイルシステムの呼び出しを集める。"""
    for module in (shell_mod, paths_mod):
        monkeypatch.setattr(module, "current_host", lambda: WINDOWS)
    seen: list[str] = []

    def watch(module: object, name: str) -> None:
        real = getattr(module, name, None)
        if real is None:
            return

        def call(path: object, *args: object, **kwargs: object) -> object:
            if "evilhost" in str(path):
                # 控えるだけで OS には渡さない（渡すと、その名前のサーバを探しに行く）
                seen.append(f"{name}({path})")
                raise OSError(f"{name} reached another share: {path}")
            return real(path, *args, **kwargs)

        monkeypatch.setattr(module, name, call)

    for name in ("stat", "lstat", "scandir", "listdir", "readlink", "access"):
        watch(os, name)
    # Windows の Python は、パスの解決と種類の確かめを os.stat を通さずに行う
    for name in ("realpath", "exists", "lexists", "isdir", "isfile", "islink", "isjunction"):
        watch(os.path, name)
    watch(ntpath, "_getfinalpathname")
    return seen


@pytest.mark.parametrize("linked_home", [False, True])
@pytest.mark.parametrize("path", ["//evilhost/share/x", r"\\evilhost\share\x"])
def test_a_path_on_another_share_is_refused_without_touching_it(
    tmp_path: Path,
    touched: list[str],
    path: str,
    linked_home: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from satsumaestro.cli import render
    from satsumaestro.security import deletion_guard, state_write_guard
    from satsumaestro.security.enforcer import PermissionMode, classify
    from satsumaestro.security.policy import rule_input
    from satsumaestro.tools.bash_validation import validate_bash
    from satsumaestro.tools.mkdir_hint import pure_mkdir_targets

    ws = tmp_path.resolve() / "ws"
    ws.mkdir()
    if linked_home:
        # 設定の置き場所がリンクのときは、指す先でも見る（その確かめでも触れない）
        (tmp_path / "real-home").mkdir()
        (tmp_path / "home").symlink_to(tmp_path / "real-home", target_is_directory=True)
        monkeypatch.setenv("SATSUMA_CONFIG_HOME", str(tmp_path / "home"))
    jail = WorkspaceJail(ws, host=WINDOWS)
    quoted = "'" + path + "'"  # bash の中では、逆斜線が剥がれないように引用する

    # ファイル系のツール: policy → enforcer → 状態と設定の守り → カードの下書き → jail
    # 解決せず、Git Bash の読む形（UNC）のまま
    assert rule_input({"path": path}, ws)["path"] == r"\\evilhost\share\x"
    classify("write_file", {"path": path, "content": "x"}, PermissionMode.WORKSPACE_WRITE, ws)
    assert state_write_guard.check_tool("write_file", path, ws) is None
    assert state_write_guard.config_file_tool("write_file", path, ws) is None
    assert state_write_guard.plan_dir_guidance("write_file", path, ws, ".satsuma/p/a.md") is None
    deletion_guard.check_path(path, ws)
    assert render._read_current(ws, path) is None
    assert render._delete_preview(path, ws) is None
    with pytest.raises(PathEscapeError, match="not under the workspace"):
        jail.resolve(path)
    assert not jail.is_inside(path) and not jail.hides(path)

    # bash: 削除・状態と設定の守り（cd の先・find の起点・型つきも）・mkdir の案内とリダイレクト
    for command in (
        f"rm -rf {quoted}",
        f"rm -rf {quoted}/*.txt",
        f"cd {quoted} && rm -rf x ../y",
        f"env -C {quoted} rm -rf x",
        f"find {quoted} -delete",
        f"find {quoted}/* -name x -exec rm {{}} +",
        f"touch {quoted}",
        f"cd {quoted} && touch x && cp a .env",
        f"find {quoted} -exec chmod 600 {{}} +",
    ):
        deletion_guard.check_bash(command, ws)
        state_write_guard.check_bash(command, ws)
        state_write_guard.config_file_bash(command, ws)
    assert pure_mkdir_targets(f"mkdir -p {quoted}", ws) is None
    with pytest.raises(PathEscapeError):
        validate_bash(f"echo x > {quoted}", jail, None)

    assert touched == []


@pytest.mark.parametrize(
    ("path", "reason"),
    [
        ("//?/C:/x", "prefixes are not accepted"),
        (r"\\?\C:\x", "prefixes are not accepted"),
        (r"\\.\pipe\x", "prefixes are not accepted"),
        (r"\\evilhost\share\NUL", "reserved device name"),
    ],
)
def test_the_jail_names_the_unusable_form_before_the_share(
    tmp_path: Path, touched: list[str], path: str, reason: str
) -> None:
    # 接頭辞つきの形は、別の共有として外と断るより先に、使えない名前として理由を返す
    jail = WorkspaceJail(tmp_path.resolve(), host=WINDOWS)
    with pytest.raises(UnusablePathError, match=reason):
        jail.resolve(path)
    assert not jail.is_inside(path) and not jail.hides(path)
    assert touched == []


# ── 読み取り専用のファイルは書き換えない（どの OS でも） ──


@pytest.fixture
def read_only(tmp_path: Path) -> Path:
    if getattr(os, "geteuid", lambda: 1)() == 0:
        pytest.skip("root は書き込み権限が無くても書ける")
    path = tmp_path / "ro.txt"
    path.write_bytes(b"old\n")
    os.chmod(path, stat.S_IREAD)
    yield path
    os.chmod(path, stat.S_IREAD | stat.S_IWRITE)


def test_write_text_file_refuses_a_read_only_file(read_only: Path) -> None:
    with pytest.raises(ReadOnlyFileError):
        write_text_file(read_only, "new\n")
    assert read_only.read_bytes() == b"old\n"
    assert sorted(p.name for p in read_only.parent.iterdir()) == ["ro.txt"]  # tmp も作らない


@pytest.mark.parametrize("tool", ["edit", "write", "append"])
async def test_file_tools_name_the_read_only_reason(read_only: Path, tool: str) -> None:
    ctx = _ctx(read_only.parent)
    await ReadFile().run(ReadFile.Input(path="ro.txt"), ctx)
    if tool == "edit":
        res = await EditFile().run(EditFile.Input(path="ro.txt", old="old", new="new"), ctx)
    elif tool == "write":
        res = await WriteFile().run(WriteFile.Input(path="ro.txt", content="new\n"), ctx)
    else:
        res = await AppendFile().run(AppendFile.Input(path="ro.txt", content="more\n"), ctx)
    assert res.is_error
    assert res.output.startswith("read-only file: ro.txt (")
    assert "tell the user instead of changing its permissions" in res.output
    assert read_only.read_bytes() == b"old\n"


def test_read_only_error_reads_as_a_reason() -> None:
    e = ReadOnlyFileError(errno.EACCES, "read-only file", "/abs/x.md")
    text = fs_errors.describe(e, "x.md")
    assert text.startswith("read-only file: x.md (") and "/abs" not in text


def test_a_directory_opened_on_windows_reads_as_a_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Windows はディレクトリを開くと PermissionError を返す
    monkeypatch.setattr(fs_errors, "current_host", lambda: WINDOWS)
    e = PermissionError(errno.EACCES, "Permission denied", str(tmp_path))
    assert fs_errors.describe(e, "sub").startswith("path is a directory: sub")
    e = PermissionError(errno.EACCES, "Permission denied", str(tmp_path / "missing"))
    assert fs_errors.describe(e, "x").startswith("permission denied: x")
    monkeypatch.setattr(fs_errors, "current_host", lambda: POSIX)
    e = PermissionError(errno.EACCES, "Permission denied", str(tmp_path))
    assert fs_errors.describe(e, "sub").startswith("permission denied: sub")  # POSIX は今と同じ


# ── os.replace のやり直し ──


@pytest.fixture
def flaky_replace(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """最初の ``fails`` 回だけ PermissionError を出す os.replace（待つ時間は記録だけ）。"""
    state = SimpleNamespace(fails=2, calls=0, sleeps=[])
    real = os.replace

    def replace(src: object, dst: object) -> None:
        state.calls += 1
        if state.calls <= state.fails:
            raise PermissionError(errno.EACCES, "in use", str(dst))
        real(src, dst)  # type: ignore[arg-type]

    monkeypatch.setattr(os, "replace", replace)
    monkeypatch.setattr(textio_mod, "time", SimpleNamespace(sleep=state.sleeps.append))
    return state


def test_windows_retries_a_replace_that_another_program_blocks(
    tmp_path: Path, flaky_replace: SimpleNamespace
) -> None:
    path = tmp_path / "a.txt"
    path.write_bytes(b"old")
    replace_atomic(path, b"new", host=WINDOWS)
    assert path.read_bytes() == b"new"
    assert flaky_replace.calls == 3 and flaky_replace.sleeps == [0.05, 0.1]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["a.txt"]


def test_windows_gives_up_after_the_last_retry(
    tmp_path: Path, flaky_replace: SimpleNamespace
) -> None:
    flaky_replace.fails = 99
    path = tmp_path / "a.txt"
    path.write_bytes(b"old")
    with pytest.raises(PermissionError):
        replace_atomic(path, b"new", host=WINDOWS)
    assert path.read_bytes() == b"old"
    assert flaky_replace.calls == 5 and sum(flaky_replace.sleeps) == pytest.approx(0.75)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["a.txt"]  # tmp は消す


def test_posix_does_not_retry(tmp_path: Path, flaky_replace: SimpleNamespace) -> None:
    path = tmp_path / "a.txt"
    path.write_bytes(b"old")
    with pytest.raises(PermissionError):
        replace_atomic(path, b"new", host=POSIX)
    assert flaky_replace.calls == 1 and flaky_replace.sleeps == []


# ── 消し方（どの OS でも） ──


def test_count_entries_and_remove_tree_on_plain_directories(tmp_path: Path) -> None:
    (tmp_path / "d" / "sub").mkdir(parents=True)
    (tmp_path / "d" / "a").write_bytes(b"a")
    (tmp_path / "d" / "sub" / "b").write_bytes(b"b")
    assert files.count_entries(tmp_path / "d") == 3
    assert not files.is_link(tmp_path / "d")
    files.remove_tree(tmp_path / "d")
    assert not (tmp_path / "d").exists()


def test_a_symlink_is_a_link(tmp_path: Path) -> None:
    (tmp_path / "target").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "target", target_is_directory=True)
    assert files.is_link(tmp_path / "link")


# ── LSP のサーバと実行ファイルの探し方 ──


def test_lsp_servers_installed_by_npm_are_found_as_cmd(monkeypatch: pytest.MonkeyPatch) -> None:
    cmd = r"C:\npm\pyright-langserver.CMD"
    monkeypatch.setattr(process_mod.os.path, "isfile", lambda p: p == cmd)
    monkeypatch.setenv("PATHEXT", ".COM;.EXE;.BAT;.CMD")
    path = r".;C:\npm"
    assert launch_argv(["pyright-langserver", "--stdio"], WINDOWS, path) == [cmd, "--stdio"]
    # 直接起こす git や node には .CMD を返さない
    assert which("pyright-langserver", WINDOWS, path) is None


def test_posix_lsp_command_is_kept_as_written(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str | None] = []

    def fake_which(name: str, path: str | None = None) -> str | None:
        seen.append(path)
        return f"/usr/bin/{name}" if name == "pylsp" else None

    monkeypatch.setattr(process_mod.shutil, "which", fake_which)
    assert launch_argv(["pylsp"], POSIX, "/child/bin") == ["pylsp"]
    assert launch_argv(["gopls"], POSIX) is None
    assert seen == ["/child/bin", None]  # 子の PATH で探す


@pytest.mark.parametrize(
    "received",
    ["file:///c%3A/Users/me/a.py", "file:///C:/Users/me/a.py", "file:///c:/Users/me/a.py"],
)
def test_windows_lsp_uris_are_matched_to_the_opened_form(received: str) -> None:
    assert same_file_uri(received, WINDOWS) == "file:///C:/Users/me/a.py"


def test_posix_lsp_uris_are_kept_as_sent() -> None:
    assert same_file_uri("file:///Users/me/a%20b.py", POSIX) == "file:///Users/me/a%20b.py"
    assert same_file_uri("untitled:x", WINDOWS) == "untitled:x"


# ── 権限の判定・policy・画面も、jail と同じく Git Bash の形を写す ──


@pytest.fixture
def msys_ws(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """``/m/…`` を ``tmp_path`` の下と読む写し方に差し替えた作業場所。"""
    base = tmp_path.resolve()
    ws = base / "ws"
    ws.mkdir()

    def fake(word: str, host: Host | None = None) -> str:
        return str(base / word.removeprefix("/m/")) if word.startswith("/m/") else word

    for module in (enforcer_mod, policy_mod, render_mod):
        monkeypatch.setattr(module, "host_path", fake)
    return ws


def test_writing_into_git_through_a_link_by_its_shell_path_needs_full_access(
    msys_ws: Path,
) -> None:
    (msys_ws / ".git").mkdir()
    (msys_ws / "alias").symlink_to(msys_ws / ".git", target_is_directory=True)
    default = PermissionMode.WORKSPACE_WRITE
    into_git = classify("write_file", {"path": "/m/ws/alias/config"}, default, msys_ws)
    elsewhere = classify("write_file", {"path": "/m/ws/src/a.py"}, default, msys_ws)
    assert (into_git, elsewhere) == (PermissionMode.DANGER_FULL_ACCESS, default)


def test_policy_rules_see_shell_paths_as_workspace_paths(msys_ws: Path) -> None:
    got = rule_input({"path": "/m/ws/secrets/key.txt"}, msys_ws)
    assert got["path"] == "secrets/key.txt"
    assert got.written["path"] == "/m/ws/secrets/key.txt"


def test_previews_read_shell_paths_like_the_jail(msys_ws: Path) -> None:
    (msys_ws / "a.txt").write_text("before\n", encoding="utf-8")
    (msys_ws / "d").mkdir()
    (msys_ws / "d" / "x.txt").write_bytes(b"x")
    assert render_mod._read_current(msys_ws, "/m/ws/a.txt") == "before\n"
    shown = render_mod._delete_preview("/m/ws/d", msys_ws)
    assert shown is not None and "x.txt" in str(shown)


# ── Windows の実機: jail ──


def _msys(path: Path) -> str:
    """``C:\\x\\y`` を Git Bash の書き方（``/c/x/y``）にする。"""
    drive, rest = path.drive, path.as_posix()[len(path.drive) :]
    return f"/{drive[0].lower()}{rest}"


@windows_only
def test_msys_paths_reach_the_file_in_the_workspace(tmp_path: Path) -> None:
    ws = tmp_path.resolve()
    (ws / "a.txt").write_bytes(b"x")
    jail = WorkspaceJail(ws)
    assert jail.resolve(_msys(ws / "a.txt")) == ws / "a.txt"
    assert jail.resolve(_msys(ws / "new" / "b.txt")) == ws / "new" / "b.txt"
    temp = Path(os.environ.get("TEMP", "")).resolve()
    if ws.is_relative_to(temp):
        rel = ws.relative_to(temp).as_posix()
        assert jail.resolve(f"/tmp/{rel}/a.txt") == ws / "a.txt"


@windows_only
async def test_file_tools_take_msys_paths(tmp_path: Path) -> None:
    ws = tmp_path.resolve()
    ctx = _ctx(ws)
    res = await WriteFile().run(WriteFile.Input(path=_msys(ws / "m.txt"), content="hi\n"), ctx)
    assert not res.is_error, res.output
    res = await ReadFile().run(ReadFile.Input(path=_msys(ws / "m.txt")), ctx)
    assert not res.is_error and "hi" in res.output


@windows_only
def test_msys_paths_outside_the_workspace_stay_outside(tmp_path: Path) -> None:
    jail = WorkspaceJail(tmp_path / "ws")
    (tmp_path / "ws").mkdir()
    with pytest.raises(PathEscapeError, match="not under the workspace: /c/Windows"):
        jail.resolve("/c/Windows/win.ini")


@windows_only
def test_shell_paths_through_a_junction_are_judged_like_the_jail_reads_them(
    tmp_path: Path,
) -> None:
    ws = tmp_path.resolve()
    (ws / ".git").mkdir()
    _junction(ws / ".git", ws / "alias")
    default = PermissionMode.WORKSPACE_WRITE
    inp = {"path": _msys(ws / "alias" / "config")}
    assert classify("write_file", inp, default, ws) == PermissionMode.DANGER_FULL_ACCESS
    assert rule_input({"path": _msys(ws / "secrets" / "k.txt")}, ws)["path"] == "secrets/k.txt"
    (ws / "a.txt").write_text("before\n", encoding="utf-8")
    assert render_mod._read_current(ws, _msys(ws / "a.txt")) == "before\n"


@windows_only
@pytest.mark.parametrize("raw", ["//?/C:/x", "a.txt:s"])
def test_the_jail_refuses_names_windows_reads_differently(tmp_path: Path, raw: str) -> None:
    jail = WorkspaceJail(tmp_path)
    with pytest.raises(UnusablePathError, match="path not usable on Windows"):
        jail.resolve(raw)
    assert not jail.is_inside(raw) and not jail.hides(raw)


@windows_only
async def test_write_file_does_not_write_an_alternate_stream(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_bytes(b"a")
    with pytest.raises(UnusablePathError):
        await WriteFile().run(WriteFile.Input(path="a.txt:hidden", content="x"), _ctx(tmp_path))
    assert (tmp_path / "a.txt").stat().st_size == 1
    with pytest.raises(FileNotFoundError):
        (tmp_path / "a.txt:hidden").read_bytes()


# ── Windows の実機: 消し方 ──


def _junction(target: Path, link: Path) -> None:
    import _winapi  # type: ignore[import-not-found,unused-ignore]  # Windows にだけある

    _winapi.CreateJunction(str(target), str(link))


@pytest.fixture
def outside(tmp_path: Path) -> Path:
    out = tmp_path / "outside"
    out.mkdir()
    (out / "keep.txt").write_bytes(b"k")
    return out


@windows_only
async def test_delete_path_removes_a_junction_but_not_its_target(
    tmp_path: Path, outside: Path
) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    _junction(outside, ws / "j")
    res = await DeletePath().run(DeletePath.Input(path="j"), _ctx(ws))
    assert not res.is_error and res.output == "deleted j"
    assert not os.path.lexists(ws / "j")
    assert (outside / "keep.txt").exists()


@windows_only
async def test_delete_path_clears_read_only_marks_and_skips_junctions(
    tmp_path: Path, outside: Path
) -> None:
    ws = tmp_path / "ws"
    (ws / "build" / "objects").mkdir(parents=True)
    obj = ws / "build" / "objects" / "ab12"
    obj.write_bytes(b"o")
    os.chmod(obj, stat.S_IREAD)  # git の objects のように読み取り専用
    os.chmod(ws / "build" / "objects", stat.S_IREAD)  # ディレクトリの印も
    _junction(outside, ws / "build" / "linked")
    # 数えるのは objects・ab12・linked の 3 つ（ジャンクションの中は数えない）
    assert files.count_entries(ws / "build") == 3
    res = await DeletePath().run(DeletePath.Input(path="build", recursive=True), _ctx(ws))
    assert not res.is_error and res.output == "deleted directory build and 3 entries inside"
    assert not (ws / "build").exists()
    assert (outside / "keep.txt").exists()


@windows_only
async def test_delete_path_removes_a_read_only_file(tmp_path: Path) -> None:
    ro = tmp_path / "ro.txt"
    ro.write_bytes(b"r")
    os.chmod(ro, stat.S_IREAD)
    res = await DeletePath().run(DeletePath.Input(path=_msys(ro.resolve())), _ctx(tmp_path))
    assert not res.is_error, res.output
    assert not ro.exists()


@windows_only
async def test_delete_path_refuses_names_windows_reads_differently(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_bytes(b"a")
    with pytest.raises(UnusablePathError):
        await DeletePath().run(DeletePath.Input(path="a.txt."), _ctx(tmp_path))
    assert (tmp_path / "a.txt").exists()


# ── Windows の実機: 共有違反のやり直し ──


@windows_only
def test_write_waits_for_another_program_to_let_go(tmp_path: Path) -> None:
    import _winapi  # type: ignore[import-not-found,unused-ignore]

    path = tmp_path / "locked.txt"
    path.write_bytes(b"old\n")
    # 共有を許さずに開く（エディタやウイルス対策が掴んでいる状態）。少し後に放す
    handle = _winapi.CreateFile(str(path), _winapi.GENERIC_READ, 0, 0, _winapi.OPEN_EXISTING, 0, 0)
    timer = threading.Timer(0.12, _winapi.CloseHandle, args=(handle,))
    timer.start()
    try:
        write_text_file(path, "new\n")
    finally:
        timer.join()
    assert path.read_bytes() == b"new\n"
