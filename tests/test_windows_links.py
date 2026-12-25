"""Git Bash が ``/proc``・``/dev/fd`` のリンクを通して読むパスを、守りが読む。"""

from __future__ import annotations

import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path, PureWindowsPath
from shlex import quote

import pytest

from satsumaestro.osdep import paths as paths_mod
from satsumaestro.osdep import shell as shell_mod
from satsumaestro.osdep.host import Host
from satsumaestro.osdep.paths import (
    LinkRead,
    shell_cd_names,
    shell_link,
    shell_names,
    shell_readings,
)
from satsumaestro.osdep.shell import find_git_bash, shell_root
from satsumaestro.security import deletion_guard, state_write_guard
from satsumaestro.security.deletion_guard import PROHIBITED_DELETION_PREFIX, check_bash, check_path

WINDOWS = Host("windows", "AMD64")
POSIX = Host("posix", "arm64")
GIT = "C:\\Program Files\\Git"

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows の実物で確かめる")


@pytest.fixture
def ws(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Windows と見せた作業場所。``/`` は隣の ``git``、``/m`` は作業場所の親に写す。"""
    monkeypatch.setattr(shell_mod, "current_host", lambda: WINDOWS)
    monkeypatch.setattr(paths_mod, "current_host", lambda: WINDOWS)
    top = tmp_path.resolve()
    root = top / "ws"
    (root / ".satsuma").mkdir(parents=True)
    (root / ".satsuma" / "policy.md").write_text("x")
    (root / ".satsuma" / "cache.pyc").write_text("x")
    (root / "build" / "sub").mkdir(parents=True)
    git = top / "git"
    (git / "usr").mkdir(parents=True)

    def host_path(word: str, host: Host | None = None) -> str:
        # 本物の Windows では、写した後のパスは / で始まらない（もう一度は写さない）
        if not word.startswith("/") or word.startswith(str(top)):
            return word
        # 本物と同じに、.. と / の別名（/proc/cygdrive など）を畳んでから写す
        parts = paths_mod._msys_parts(word)
        return str(Path(top, *parts[1:]) if parts[:1] == ["m"] else Path(git, *parts))

    def on_drive(place: str | None) -> str | None:
        # 本物の Windows のパスには必ずドライブ名がある。top の下を M:\ の下と見せる
        if place is None or not Path(place).is_relative_to(top):
            return place
        return str(PureWindowsPath("M:\\", *Path(place).relative_to(top).parts))

    def readings(
        word: str,
        *,
        here: str,
        roots: Sequence[str] = (),
        temp: str | None = None,
        host: Host | None = None,
    ) -> list[str]:
        mapped = [on_drive(r) or r for r in roots]
        return shell_readings(
            word, here=on_drive(here) or here, roots=mapped, temp=on_drive(temp), host=host
        )

    def names(
        here: str, *, roots: Sequence[str] = (), temp: str | None = None, host: Host | None = None
    ) -> list[str]:
        mapped = [on_drive(r) or r for r in roots]
        return shell_names(on_drive(here) or here, roots=mapped, temp=on_drive(temp), host=host)

    def cd_names(
        word: str,
        *,
        names: Sequence[str],
        roots: Sequence[str] = (),
        temp: str | None = None,
        host: Host | None = None,
    ) -> list[str]:
        mapped = [on_drive(r) or r for r in roots]
        return shell_cd_names(word, names=names, roots=mapped, temp=on_drive(temp), host=host)

    monkeypatch.setattr(deletion_guard, "host_path", host_path)
    monkeypatch.setattr(deletion_guard, "shell_root", lambda: str(git))
    # この置き方に /tmp のマウントは無い（/tmp は根の下）
    monkeypatch.setattr(deletion_guard, "shell_temp", lambda: None)
    monkeypatch.setattr(deletion_guard, "shell_readings", readings)
    monkeypatch.setattr(deletion_guard, "shell_names", names)
    monkeypatch.setattr(deletion_guard, "shell_cd_names", cd_names)
    return root


def _prohibited(reason: str | None) -> bool:
    return reason is not None and reason.startswith(PROHIBITED_DELETION_PREFIX)


def _unread(reason: str | None) -> bool:
    return _prohibited(reason) and "through a link under /proc or /dev" in str(reason)


def _write(command: str, ws: Path) -> str | None:
    return state_write_guard.check_bash(command, ws)


# ── 読み方 ──


@pytest.mark.parametrize(
    "word",
    [
        "/c/Users/me",
        "/usr/bin",
        "/tmp/x",
        "/proc",
        "/proc/self",
        "/proc/1234",
        "/proc/cpuinfo",
        "/proc/self/../cpuinfo",
        "/proc/cygdrive/c/x",
        "/proc/self/root/c/x",
        "/proc/1234/root",
        "/dev/null",
        "/dev/shm/x",
        "/dev/fd",
        "//server/share/proc/self/cwd",
        "C:/Program Files/Git/proc/self/cwd/x",
        "proc/self/cwd/..",
        "x/y",
        "",
    ],
)
def test_ordinary_paths_are_not_read_through_a_link(word: str) -> None:
    assert shell_link(word, host=WINDOWS) is None


@pytest.mark.parametrize(
    ("word", "rest"),
    [
        ("/proc/self/cwd", "."),
        ("/proc/self/cwd/", "."),
        ("/proc/self/cwd/x/y", "x/y"),
        ("/proc/self/cwd/../x", "../x"),
        ("/proc/self/cwd/./x//y/", "x/y"),
        ("/usr/../proc/self/cwd/x", "x"),
        ("/proc/self/root/proc/self/cwd/x", "x"),
        ("/proc/cygdrive/../proc/self/cwd/x", "x"),
        ("///proc/self/cwd/x", "x"),
        ("\\proc\\self\\cwd\\x", "x"),
        ("/proc/self/cwd/*", "*"),
    ],
)
def test_proc_self_cwd_is_the_place_the_command_runs_in(word: str, rest: str) -> None:
    assert shell_link(word, host=WINDOWS) == LinkRead(rest, True)


@pytest.mark.parametrize(
    ("word", "rest"),
    [("/proc/1234/cwd", "."), ("/proc/1/cwd/x", "x"), ("/proc/1234/cwd/../x", "../x")],
)
def test_the_cwd_of_another_process_is_a_place_the_command_does_not_show(
    word: str, rest: str
) -> None:
    assert shell_link(word, host=WINDOWS) == LinkRead(rest, False)


@pytest.mark.parametrize(
    "word",
    [
        "/proc/self/fd/3",
        "/proc/self/exe",
        "/proc/1234/fd/3/x",
        "/proc/sys/Device/HarddiskVolume3/Users",
        "/proc/registry/HKEY_LOCAL_MACHINE",
        "/proc/self/cwdx/..",
        "/proc/１２３４/cwd/..",
        # 大小の違う名前を Git Bash がどう読むかは分からない
        "/PROC/self/cwd/x",
        "/proc/SELF/cwd",
        "/proc/self/Cwd/x",
        "/PROC/cygdrive",
        "/proc/Cygdrive/c/x",
        "/proc/self/ROOT/c",
        # グロブは、リンクの名前に当たり得る
        "/pro?/cygdrive/c/x",
        "/*/cygdrive/c",
        "/[p]roc/self/cwd/..",
        "/proc/cygdriv?",
        "/proc/*/root/c",
        "/proc/sel?/cwd/..",
        "/proc/self/cw*/..",
        # 開いているファイルへのリンク
        "/dev/fd/3",
        "/dev/fd/3/x",
        "/dev/fd/3/..",
        "/dev/stdin",
        "/dev/stdout/..",
        "/dev/stderr/x",
        "/DEV/FD/3/x",
        "/dev/f?/3/x",
        "/dev/std*",
        "/d*/fd/3",
        # /dev/fd は /proc/self/fd へのリンク。その上は /dev でなく /proc/self
        "/dev/fd/..",
        "/dev/fd/../root/c/x",
        "/dev/fd/../cwd/x",
        "/DEV/FD/..",
        "/dev/f?/../root/c/x",
        # Brackets that Python's fnmatch reads otherwise than the shell
        "/pro[[:alpha:]]/self/cwd/..",
        "/pro[^x]/cygdrive/c/x",
        "/pro[[=c=]]/self/cwd/x",
        "/PRO[[:alpha:]]/self/cwd/..",
        "/de[[:alpha:]]/fd/3/x",
        "/dev/f[[:alpha:]]/3/x",
        "/dev/stdi[[:alpha:]]",
        "/dev/stdou[^x]/..",
    ],
)
def test_other_links_lead_somewhere_the_string_does_not_show(word: str) -> None:
    assert shell_link(word, host=WINDOWS) == LinkRead(None, False)


@pytest.mark.parametrize(
    ("here", "word", "read"),
    [
        (GIT, "proc/self/cwd/..", LinkRead("..", True)),
        (GIT, "./proc/self/cwd", LinkRead(".", True)),
        (GIT, "proc/1234/cwd/x", LinkRead("x", False)),
        (GIT, "proc/cygdrive/c/Users", LinkRead("/c/Users", True)),
        (GIT, "proc/self/root", LinkRead("/", True)),
        (GIT, "proc/self/fd/3", LinkRead(None, False)),
        (GIT, "dev/fd/3/x", LinkRead(None, False)),
        (GIT, "usr/../proc/self/cwd/x", LinkRead("x", True)),
        ("c:\\program files\\git", "proc/self/cwd/x", LinkRead("x", True)),
        (GIT + "\\proc", "self/cwd/x", LinkRead("x", True)),
        (GIT + "\\proc\\self", "cwd/..", LinkRead("..", True)),
        (GIT + "\\proc\\1234", "cwd", LinkRead(".", False)),
        (GIT + "\\dev", "fd/3/x", LinkRead(None, False)),
        (GIT + "\\dev", "fd/../root/c/x", LinkRead(None, False)),
        (GIT + "\\dev\\fd", "..", LinkRead(None, False)),
        (GIT, "dev/fd/../cwd", LinkRead(None, False)),
        (GIT + "\\dev", "fd", None),
        (GIT + "\\dev\\fd\\3", "x", LinkRead(None, False)),
        (GIT + "\\dev\\stdout", ".", LinkRead(None, False)),
        (GIT + "\\usr", "../proc/self/cwd/x", LinkRead("x", True)),
        (GIT, "usr/bin", None),
        (GIT, "proc/cpuinfo", None),
        (GIT, "~/proc/self/cwd", None),
        (GIT, "$X/proc/self/cwd", None),
        (GIT, "C:proc/self/cwd", None),
        ("C:\\Users\\me\\proj", "proc/self/cwd/..", None),
        ("C:\\Program Files\\GitHub", "proc/self/cwd/..", None),
    ],
)
def test_a_relative_word_reaches_a_link_only_from_under_the_shell_root(
    here: str, word: str, read: LinkRead | None
) -> None:
    assert shell_link(word, here=here, roots=[GIT], host=WINDOWS) == read


def test_the_shell_root_may_be_written_in_more_than_one_way() -> None:
    roots = ["C:\\PROGRA~1\\Git", GIT]
    assert shell_link("proc/self/cwd", here=GIT, roots=roots, host=WINDOWS) == LinkRead(".", True)


@pytest.mark.parametrize(
    ("names", "word", "after"),
    [
        # cd は、今の場所の名前に行き先を継ぎ、.. を名前の上で畳む（リンクの先からは辿らない）
        ([], "/proc/cygdrive/..", ["/proc"]),
        ([], "/proc/self/root/..", ["/proc/self"]),
        ([], "/proc/1234/root/..", ["/proc/1234"]),
        ([], "/proc/self/cwd/..", ["/proc/self"]),
        ([], "/proc/self/cwd/x/../../..", ["/proc"]),
        ([], "/proc/cygdrive/c/Users/../../..", ["/proc"]),
        ([], "/proc/cygdrive/../cygdrive/c", ["/proc/cygdrive/c"]),
        ([], "/proc/cygdrive/../..", ["/"]),
        ([], "///proc/cygdrive/..", ["/proc"]),
        ([], "/proc/cyg*/..", ["/proc"]),
        ([], "/dev/fd/..", ["/dev"]),
        ([], "/dev/fd/../root/c", ["/dev/root/c"]),
        ([], "/proc/cygdrive/c/Users", ["/proc/cygdrive/c/Users"]),
        ([], "/c/Users/All Users/..", ["/c/Users"]),
        # 前の cd が通って来た名前の上を戻る
        (["/proc/cygdrive"], "..", ["/proc"]),
        (["/proc/self/cwd"], "..", ["/proc/self"]),
        (["/proc/self/cwd"], ".", ["/proc/self/cwd"]),
        (["/proc/self/cwd"], "build", ["/proc/self/cwd/build"]),
        (["/proc/cygdrive/c/Users"], "../../..", ["/proc"]),
        (["/proc/cygdrive/c/Users"], "../..", ["/proc/cygdrive"]),
        (["/c/Users/All Users"], "..", ["/c/Users"]),
        (["/c/Users/All User*"], "..", ["/c/Users"]),
        (["/c/Users"], "All Users\\..", ["/c/Users"]),
        (["/c"], "../..", ["/"]),
        (["/", "/c/Program Files/Git"], "proc/cygdrive/..", ["/proc", "/c/Program Files/Git/proc"]),
        (["/", "/c/Program Files/Git"], "..", ["/", "/c/Program Files"]),
        # ドライブからの書き方は、その場所の呼び方のどれか
        ([], "C:/Users/All Users", ["/c/Users/All Users"]),
        ([], "C:\\Users\\All Users\\..", ["/c/Users"]),
        ([], "C:/Program Files/Git/usr/bin", ["/bin", "/usr/bin", "/c/Program Files/Git/usr/bin"]),
        ([], "C:/", ["/c"]),
        # 読めない書き方
        (["/c/Users"], "C:x", []),
        ([], "//server/share/proc/cygdrive/..", []),
        ([], "\\\\server\\share\\x", []),
        ([], "$X/proc/cygdrive/..", []),
        (["/c/Users"], "~/..", []),
        ([], "..", []),
    ],
)
def test_cd_folds_dot_dot_on_the_name_of_the_place(
    names: list[str], word: str, after: list[str]
) -> None:
    assert shell_cd_names(word, names=names, roots=[GIT], host=WINDOWS) == after


def test_a_place_is_called_by_its_mount_root_and_drive() -> None:
    called = ["/bin", "/usr/bin", "/c/Program Files/Git/usr/bin"]
    assert shell_names(GIT + "\\usr\\bin", roots=[GIT], host=WINDOWS) == called
    assert shell_names("C:\\", roots=[GIT], host=WINDOWS) == ["/c"]
    assert shell_names("\\\\server\\share\\x", roots=[GIT], host=WINDOWS) == []


def test_posix_cd_folds_dot_dot_on_the_name_too() -> None:
    assert shell_names("/usr/bin", host=POSIX) == ["/usr/bin"]
    assert shell_cd_names("..", names=["/bin"], host=POSIX) == ["/"]
    assert shell_cd_names("../x", names=["/tmp/link"], host=POSIX) == ["/tmp/x"]
    assert shell_cd_names("/proc/self/cwd/..", names=[], host=POSIX) == ["/proc/self"]
    assert shell_cd_names("//x/..", names=[], host=POSIX) == ["/"]
    # POSIX の \ は名前の字
    assert shell_cd_names("a\\..", names=["/x"], host=POSIX) == ["/x/a\\.."]
    assert shell_cd_names("$X/..", names=["/x"], host=POSIX) == []


@pytest.mark.parametrize("word", ["/proc/self/cwd/..", "/proc/1234/cwd/x", "/dev/fd/3/x"])
def test_posix_reads_no_link_from_the_string(word: str) -> None:
    assert shell_link(word, host=POSIX) is None
    assert shell_link(word.lstrip("/"), here="/", roots=["/"], host=POSIX) is None


# ── 削除 ──


@pytest.mark.parametrize(
    "command",
    [
        "rm -rf /proc/self/cwd",
        "rm -rf /proc/self/cwd/",
        "rm -rf /proc/self/cwd/..",
        "rm -rf /proc/self/cwd/.satsuma",
        "rm -rf /proc/self/cwd/.satsuma/policy.md",
        "rm -rf /proc/self/cwd/.sat*",
        "RM.exe -rf /proc/self/cwd/..",
        "cd build && rm -rf /proc/self/cwd/..",
        "cd build && rm -rf /proc/self/cwd/../.satsuma",
        "cd build/sub && rm -rf /proc/self/cwd/../../.satsuma",
        "cd /proc/self/cwd && rm -rf .satsuma",
        "cd /proc/self/cwd/build && rm -rf ../.satsuma",
        "cd /proc/self/cwd/build && rm -rf ..",
        "env -C /proc/self/cwd/build rm -rf ../.satsuma",
        "bash -c 'rm -rf /proc/self/cwd/..'",
        "find /proc/self/cwd -delete",
        "find /proc/self/cwd/.satsuma -name policy.md -delete",
        "find . -name x -exec rm -rf /proc/self/cwd/.. ';'",
    ],
)
def test_a_deletion_through_proc_self_cwd_is_read_where_it_runs(ws: Path, command: str) -> None:
    assert _prohibited(check_bash(command, ws)), command


@pytest.mark.parametrize(
    "command",
    [
        "rm -rf /proc/self/cwd/build",
        "rm -rf /proc/self/cwd/build/../build/sub",
        "cd build && rm -rf /proc/self/cwd/sub",
        "cd /proc/self/cwd/build && rm -rf sub",
        "find /proc/self/cwd/build -delete",
        "find /proc/self/cwd -name '*.tmp' -delete",
    ],
)
def test_an_ordinary_deletion_through_proc_self_cwd_still_passes(ws: Path, command: str) -> None:
    assert check_bash(command, ws) is None, command


@pytest.mark.parametrize(
    "command",
    [
        "rm -rf /proc/1234/cwd/..",
        "rm -rf /proc/1234/cwd",
        "rm -rf /proc/self/fd/3/ws",
        "rm -rf /proc/sys/Device/HarddiskVolume3/Users/me",
        "rm -rf /PROC/self/cwd/..",
        "rm -rf /pro?/cygdrive/m/ws",
        "rm -rf /proc/cygdriv?",
        "rm -rf /proc/sel?/cwd/..",
        "rm -rf /dev/fd/3/ws",
        "rm -rf /dev/stdout",
        "rm -rf /dev/fd/../root/m/ws",
        "rm -rf /dev/fd/../cwd/.satsuma",
        "rm -rf /dev/fd/../cwd",
        "find /dev/fd/../root/m/ws -delete",
        "cd build && rm -rf /proc/1234/cwd/..",
        "find /proc/self/fd/3 -delete",
        "find /pro?/cygdrive/m/ws -delete",
        "find . -name x -exec rm -rf /proc/1234/cwd/.. ';'",
        "rm -rf /pro[[:alpha:]]/cygdrive/m/ws",
        "rm -rf /pro[^x]/self/cwd/..",
        "find /pro[[:alpha:]]/cygdrive/m/ws -delete",
        "rm -rf /de[[:alpha:]]/fd/3/ws",
    ],
)
def test_a_deletion_through_a_link_that_cannot_be_read_is_refused(ws: Path, command: str) -> None:
    assert _unread(check_bash(command, ws)), command


def test_a_name_under_the_cwd_of_another_process_is_read_like_an_unknown_place(ws: Path) -> None:
    assert _prohibited(check_bash("rm -rf /proc/1234/cwd/.satsuma", ws))
    assert _prohibited(check_bash("find /proc/1234/cwd -name policy.md -delete", ws))
    assert check_bash("rm -rf /proc/1234/cwd/build", ws) is None
    assert check_bash("find /proc/1234/cwd -name '*.tmp' -delete", ws) is None


def test_find_does_not_compare_path_tests_with_a_root_read_through_a_link(ws: Path) -> None:
    # find は起点を /proc/self/cwd/… のまま出すので、読み替えた形とは照らせない
    kept = "find . -path ./.satsuma -prune -o -name '*.pyc' -exec rm {} +"
    linked = "find /proc/self/cwd -path ./.satsuma -prune -o -name '*.pyc' -exec rm {} +"
    assert check_bash(kept, ws) is None
    assert _prohibited(check_bash(linked, ws))


def test_a_linked_root_is_judged_after_the_same_place_written_out(ws: Path) -> None:
    """同じ場所を書いたままの起点を調べた後でも、リンクを通る起点は別に調べる。"""
    both = "find . /proc/self/cwd -path ./.satsuma -prune -o -name '*.pyc' -exec rm {} +"
    assert _prohibited(check_bash(both, ws))


@pytest.mark.parametrize(
    "command",
    [
        "cd / && rm -rf proc/self/cwd/..",
        "cd / && rm -rf proc/cygdrive/m/ws",
        "cd / && rm -rf proc/self/root/m/ws/.satsuma",
        "cd /proc && rm -rf self/root/m/ws",
        "cd /proc/self && rm -rf cwd/..",
        "cd /usr && rm -rf ../proc/cygdrive/m/ws",
    ],
)
def test_a_relative_word_from_under_the_shell_root_is_read_through_the_link(
    ws: Path, command: str
) -> None:
    assert _prohibited(check_bash(command, ws)), command


@pytest.mark.parametrize(
    "command",
    [
        "cd / && rm -rf proc/1234/cwd/..",
        "cd / && rm -rf dev/fd/3/ws",
        "cd /dev && rm -rf fd/3/ws",
        "cd /dev && rm -rf fd/../root/m/ws",
        "cd / && rm -rf dev/fd/../root/m/ws",
        "cd /dev/fd && rm -rf ../root/m/ws",
        "cd /dev/fd/.. && rm -rf fd/3/ws",
    ],
)
def test_a_relative_word_into_a_link_that_cannot_be_read_is_refused(ws: Path, command: str) -> None:
    assert _unread(check_bash(command, ws)), command


def test_a_relative_word_is_read_from_a_linked_shell_root(
    ws: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 入れ先がリンクの Git。cd / の後の場所は、リンクを辿った先になる
    link = ws.parent / "current"
    link.symlink_to(ws.parent / "git", target_is_directory=True)
    monkeypatch.setattr(deletion_guard, "shell_root", lambda: str(link))
    assert _prohibited(check_bash("cd / && rm -rf proc/cygdrive/m/ws", ws))
    assert _unread(check_bash("cd / && rm -rf proc/1234/cwd/..", ws))


def test_a_relative_word_from_the_workspace_is_not_read_through_a_link(ws: Path) -> None:
    (ws / "proc" / "self" / "cwd").mkdir(parents=True)
    assert check_bash("rm -rf proc/self/cwd", ws) is None
    assert check_bash("rm -rf dev/fd/3/x", ws) is None


@pytest.mark.parametrize(
    "command",
    [
        "cd /proc/self/cwd/.. && rm -rf ws",
        "cd /proc/self/cwd/build/.. && rm -rf .satsuma",
        "cd /proc/self/cwd/../ws/build && rm -rf ..",
        "pushd /proc/self/cwd/.. && rm -rf ws",
        "env -C /proc/self/cwd/.. rm -rf ws",
        "cd /proc/1234/cwd && rm -rf ..",
        "cd /proc/self/fd/3 && rm -rf .",
        "cd /pro?/cygdrive/m/ws && rm -rf .satsuma",
        "cd /pro?/cygdrive/m && rm -rf ws/..",
        "cd /pro[[:alpha:]]/cygdrive/m && rm -rf ws/..",
        "cd /pro[^x]/cygdrive/m/ws && rm -rf .satsuma",
    ],
)
def test_a_deletion_after_a_cd_through_a_link_is_refused(ws: Path, command: str) -> None:
    assert _prohibited(check_bash(command, ws)), command


def test_a_cd_through_a_link_is_read_where_the_link_leads(ws: Path) -> None:
    assert deletion_guard._destination("/proc/self/cwd", ws) == ws
    assert deletion_guard._destination("/proc/self/cwd/build", ws) == ws / "build"
    assert deletion_guard._destination("/proc/self/cwd/..", ws) == ws.parent
    assert deletion_guard._destination("/proc/1234/cwd", ws) is None
    assert deletion_guard._destination("/proc/self/exe", ws) is None
    assert deletion_guard._destination("/pro?/cygdrive/m", ws) is None


@pytest.mark.parametrize(
    "command",
    [
        "cd /proc/cygdrive/.. && rm -rf cygdrive/m/ws",
        "cd /proc/cygdrive/.. && rm -rf cygdrive/m/ws/.satsuma",
        "cd /proc/cygdrive/.. && cd cygdrive/m && rm -rf ws",
        "cd /proc/cygdrive/usr/../.. && rm -rf cygdrive/m/ws",
        "cd /proc/self/root/.. && rm -rf root/m/ws",
        "cd /proc/1234/root/.. && rm -rf root/m/ws",
        "cd /proc/self/cwd/.. && rm -rf root/m/ws",
        "cd /proc/self/cwd/build/../.. && rm -rf root/m/ws",
        "cd /proc && cd cygdrive/.. && rm -rf cygdrive/m/ws",
        "cd /proc/self && cd root/.. && rm -rf root/m/ws",
        "cd / && cd proc/cygdrive/.. && rm -rf cygdrive/m/ws",
        "cd /usr && cd ../proc/cygdrive/.. && rm -rf cygdrive/m/ws",
        "cd /proc/cyg*/.. && rm -rf cygdrive/m/ws",
        "pushd /proc/cygdrive/.. && rm -rf cygdrive/m/ws",
        "cd /proc/cygdrive/.. && find cygdrive/m/ws -delete",
        "cd /proc/cygdrive/.. && bash -c 'rm -rf cygdrive/m/ws'",
    ],
)
def test_a_deletion_after_a_cd_above_a_link_is_read_inside_proc(ws: Path, command: str) -> None:
    # cd は .. を名前の上で畳む。/proc/cygdrive の上は /proc で、そこからの cygdrive/m は M:
    assert _prohibited(check_bash(command, ws)), command


@pytest.mark.parametrize(
    "command",
    [
        "cd /proc/cygdrive/m/ws/build && cd .. && rm -rf build",
        "cd /proc/cygdrive/m/ws/build/.. && rm -rf build",
        "cd /proc/self/root/m/ws && cd build/.. && rm -rf build",
        "cd /proc/cygdrive/.. && ls cygdrive/m/ws",
    ],
)
def test_an_ordinary_deletion_after_a_cd_through_a_root_alias_still_passes(
    ws: Path, command: str
) -> None:
    assert check_bash(command, ws) is None, command


@pytest.mark.parametrize(
    "command",
    [
        "cd /proc/self/cwd && cd .. && rm -rf root/m/ws",
        "cd /proc/self/cwd && cd .. && rm -rf root/m/ws/.satsuma",
        "cd /proc/self/cwd/build && cd ../.. && rm -rf root/m/ws",
        "cd /proc/self/cwd && cd build && cd ../.. && rm -rf root/m/ws",
        "cd /proc/self/cwd && cd . && cd .. && rm -rf root/m/ws",
        "cd /proc/cygdrive && cd .. && rm -rf cygdrive/m/ws",
        "cd /proc/cygdrive/m && cd ../.. && rm -rf cygdrive/m/ws",
        "cd /proc/cygdrive/m/ws && cd ../.. && cd .. && rm -rf cygdrive/m/ws",
        "cd /proc/cygdrive/m/ws/build && cd ../../../.. && cd cygdrive/m && rm -rf ws",
        "cd /proc/self/root && cd .. && rm -rf root/m/ws",
        "cd /proc/1234/root && cd .. && rm -rf root/m/ws",
        "cd /proc/self/root/m/ws && cd ../../../.. && rm -rf self/root/m/ws",
        "cd /proc/self/cwd && pushd .. && rm -rf root/m/ws",
        "pushd /proc/self/cwd && cd .. && rm -rf root/m/ws",
        "cd /proc/self/cwd && eval 'cd ..' && rm -rf root/m/ws",
        "cd /proc/self/cwd && bash -c 'cd .. && rm -rf root/m/ws'",
        "cd /proc/self/cwd && env -C / bash -c 'cd .. && rm -rf root/m/ws'",
        "cd /proc/self/cwd; (cd ..; rm -rf root/m/ws)",
        "cd /proc/self/cwd && cd .. && find root/m/ws -delete",
        "up() { cd ..; }; cd /proc/self/cwd && up && rm -rf root/m/ws",
    ],
)
def test_a_cd_out_of_a_link_an_earlier_cd_went_through_goes_back_over_its_name(
    ws: Path, command: str
) -> None:
    # シェルは、リンクを通って来た場所を、通って来た名前で呼ぶ。次の cd .. は、その名前の上を戻る
    # （/proc/self/cwd の上は、作業場所の親でなく /proc/self）
    assert _prohibited(check_bash(command, ws)), command


@pytest.mark.parametrize(
    "command",
    [
        "cd /proc/self/cwd; cd build; cd ..; rm -rf sub",
        "cd /proc/self/cwd/build && cd .. && rm -rf sub",
        "cd /proc/self/cwd && cd build && rm -rf sub",
        "cd /proc/cygdrive/m/ws && cd build && cd .. && rm -rf build",
        "cd /proc/self/cwd && cd .. && ls root/m/ws",
    ],
)
def test_an_ordinary_deletion_after_such_cds_still_passes(ws: Path, command: str) -> None:
    assert check_bash(command, ws) is None, command


def test_a_cd_keeps_the_name_the_shell_came_by(ws: Path) -> None:
    called = deletion_guard._Called
    proc = ws.parent / "git" / "proc"
    came = deletion_guard._cd_places(["/proc/self/cwd"], [ws], False, False)
    assert came == [ws, called(ws, "/proc/self/cwd")]
    # 名前の上を戻ると /proc/self。cd -P は、場所の上へ戻る
    up = deletion_guard._cd_places([".."], came, False, False)
    assert up == [ws.parent, proc / "self"]
    # /proc/self/cwd/build からの cd .. は、名前の上では /proc/self/cwd（今の場所なので build に
    # 残る）。名前が今の場所を指さなくなっていれば、シェルは場所の上（ws）へ戻る。両方を候補にする
    down = deletion_guard._cd_places(["build"], came, False, False)
    assert down == [ws / "build", called(ws / "build", "/proc/self/cwd/build")]
    back = deletion_guard._cd_places([".."], down[1:], False, False)
    assert back == [ws, called(ws / "build", "/proc/self/cwd")]
    # 名前がリンクを通らなくなれば、場所だけに戻る
    assert deletion_guard._cd_places(["/m/ws"], came, False, False) == [ws]
    # 子のシェルは名前を受け継ぐ。env -C で移った先は、名前がその場所を指すときだけ
    assert deletion_guard._moved(came[1], []) == [came[1]]
    moved = deletion_guard._moved(came[1], ["build"])
    assert moved == [ws / "build", called(ws / "build", "/proc/self/cwd")]
    alias = called(ws.parent, "/proc/cygdrive/m")
    assert deletion_guard._moved(alias, ["ws"]) == [ws]


def test_a_cd_above_a_link_may_also_end_inside_proc(ws: Path) -> None:
    # bash は .. を字面で畳んでから移る（/proc/self/cwd/.. は /proc/self かもしれない）
    proc = ws.parent / "git" / "proc"
    places = deletion_guard._cd_places(["/proc/self/cwd/.."], [ws], False, False)
    assert places == [ws.parent, proc / "self", ws, None]
    above = deletion_guard._cd_places(["/proc/cygdrive/.."], [ws], False, False)
    assert above == [ws.parent / "git", proc]
    # env -C は、cd と違ってリンクの先から辿る
    assert deletion_guard._moved(ws, ["/proc/cygdrive/.."]) == [ws.parent / "git"]
    sure = deletion_guard._cd_places(["/proc/self/cwd/build"], [ws], False, False)
    assert [deletion_guard._where(place) for place in sure] == [ws / "build"] * 2
    # 分からない場所では、上へ辿る書き方と . を断る
    assert _prohibited(check_bash("cd /proc/self/cwd/.. && rm -rf ../x", ws))
    assert check_bash("cd /proc/self/cwd/build && rm -rf ../x", ws) is None


def test_a_tool_path_is_not_read_through_a_link(ws: Path) -> None:
    # ファイルのツールはシェルを通さないので、/proc の下も Git の入れ先の下のパスとして読む
    assert check_path("/proc/self/cwd/.satsuma", ws) is None
    assert state_write_guard.check_tool("write_file", "/proc/self/cwd/.satsuma/x", ws) is None


@pytest.mark.parametrize("command", ["rm -rf /proc/self/cwd/..", "rm -rf /proc/1234/cwd/x"])
def test_posix_deletions_are_read_as_before(
    ws: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    monkeypatch.setattr(shell_mod, "current_host", lambda: POSIX)
    monkeypatch.setattr(paths_mod, "current_host", lambda: POSIX)
    assert check_bash(command, ws) is None


# ── 状態ディレクトリへの書き込み ──


@pytest.mark.parametrize(
    "command",
    [
        "cp x /proc/self/cwd/.satsuma/policy.md",
        "echo x > /proc/self/cwd/.satsuma/policy.md",
        "cd build && cp x /proc/self/cwd/../.satsuma/policy.md",
        "cd /proc/self/cwd/.satsuma && cp x policy.md",
        "cd /proc/self/cwd && cp x .satsuma/policy.md",
        "env -C /proc/self/cwd/.satsuma cp x policy.md",
        "find /proc/self/cwd -name policy.md -exec chmod 600 {} +",
        "find /proc/self/fd/3 -name policy.md -exec chmod 600 {} +",
        "find /proc/1234/cwd -name policy.md -exec chmod 600 {} +",
        "cp x /proc/1234/cwd/.satsuma/policy.md",
        "cp x /proc/sys/Device/HarddiskVolume3/Users/me/ws/.satsuma/policy.md",
        "cp x /pro?/cygdrive/m/ws/.satsuma/policy.md",
        "cp x /pro?/cygdrive/m/ws/.sat*/policy.md",
        "cp x /pro[[:alpha:]]/cygdrive/m/ws/.satsuma/policy.md",
        "cp x /pro[^x]/cygdrive/m/ws/.satsum[[:alpha:]]/policy.md",
        "cp x /de[[:alpha:]]/fd/../cwd/.satsuma/policy.md",
        "cd / && cp x proc/cygdrive/m/ws/.satsuma/policy.md",
        "cd / && cp x proc/self/root/m/ws/.satsuma/policy.md",
        "cp x /dev/fd/../root/m/ws/.satsuma/policy.md",
        "cp x /dev/fd/../cwd/.satsuma/policy.md",
        "cd /proc/cygdrive/.. && cp x cygdrive/m/ws/.satsuma/policy.md",
        "cd /proc/self/root/.. && cp x root/m/ws/.satsuma/policy.md",
        "cd /proc/cygdrive/.. && echo x > cygdrive/m/ws/.satsuma/policy.md",
        "cd /proc/self/cwd && cd .. && cp x root/m/ws/.satsuma/policy.md",
        "cd /proc/cygdrive && cd .. && echo x > cygdrive/m/ws/.satsuma/policy.md",
        "cd /proc/self/root/m && cd ../.. && cp x root/m/ws/.satsuma/policy.md",
        "cd /proc/self/cwd && bash -c 'cd .. && cp x root/m/ws/.satsuma/policy.md'",
    ],
)
def test_a_state_write_through_a_link_is_refused(ws: Path, command: str) -> None:
    assert _write(command, ws) is not None, command


@pytest.mark.parametrize(
    "command",
    [
        "cp x /proc/self/cwd/b",
        "cd build && cp x /proc/self/cwd/b",
        "cat /proc/cpuinfo > out.txt",
        "cat /proc/self/status > out.txt",
        "cat /proc/1234/cmdline > out.txt",
        "echo x > /dev/stderr",
        "make 2> /dev/null",
        "tee /dev/stdout < build/x > out.txt",
        "cp x /dev/fd/3",
        "cd /proc/cygdrive/.. && cp x cygdrive/m/ws/b",
        "cd /proc/cygdrive/m/ws/build && cd .. && cp x b",
        "cd /proc/self/cwd && cd .. && cp x root/m/ws/b",
        "cd /proc/self/cwd && cd build && cd .. && cp x b",
        "find /proc/self/cwd/build -name '*.sh' -exec chmod 755 {} +",
        "find /proc/self/fd/3 -name '*.sh' -exec chmod 755 {} +",
    ],
)
def test_other_writes_that_name_a_link_still_pass(ws: Path, command: str) -> None:
    assert _write(command, ws) is None, command


@pytest.mark.parametrize(
    ("command", "shown"),
    [
        ("cp x /proc/1234/cwd/.env", ".env"),
        ("echo A=1 > /proc/1234/cwd/sub/.ENV", "sub/.ENV"),
        ("cp x /proc/1234/cwd/.satsuma.json", ".satsuma.json"),
        ("cp x /proc/1234/cwd/.en?", ".en?"),
        ("cp x /dev/fd/3/.env", "/dev/fd/3/.env"),
        ("cp x /dev/fd/../cwd/.env", "/dev/fd/../cwd/.env"),
    ],
)
def test_a_settings_file_behind_a_link_that_cannot_be_read_is_still_one(
    ws: Path, command: str, shown: str
) -> None:
    # 行き先の分からないリンクの先は、どこにも当てはめず、書かれた名前で設定ファイルと見る
    target = state_write_guard.config_file_bash(command, ws)
    assert target is not None and target.as_posix() == shown, command


@pytest.mark.parametrize(
    "command",
    [
        "cp x /proc/1234/cwd/notes.txt",
        "cp x /proc/1234/cwd/.env.d/notes.txt",
        "cp x /dev/fd/3/env",
        "cp x /proc/1234/cwd/*",
        "cat /proc/1234/cwd/.env",
    ],
)
def test_other_words_behind_such_a_link_are_not_settings_files(ws: Path, command: str) -> None:
    assert state_write_guard.config_file_bash(command, ws) is None, command


# ── Windows の実機 ──


@windows_only
def test_git_bash_reads_proc_self_cwd_as_the_directory_a_command_runs_in(tmp_path: Path) -> None:
    # 守りが前提にしている Git Bash の読み方（/proc/self/cwd はコマンドの動く場所へのリンク）
    bash = find_git_bash().path
    if bash is None:
        pytest.skip("Git Bash is not installed")
    (tmp_path / "inner.txt").write_text("x")
    done = subprocess.run([bash, "-c", "test -e /proc/self/cwd/inner.txt"], cwd=tmp_path)
    assert done.returncode == 0


@windows_only
def test_git_bash_reads_dev_fd_as_a_link_into_proc_self(tmp_path: Path) -> None:
    # 守りが前提にしている Git Bash の読み方（/dev/fd の上は /dev でなく /proc/self）
    bash = find_git_bash().path
    if bash is None:
        pytest.skip("Git Bash is not installed")
    (tmp_path / "inner.txt").write_text("x")
    script = "test -e /dev/fd/../cwd/inner.txt && test -d /dev/fd/../root/usr"
    assert subprocess.run([bash, "-c", script], cwd=tmp_path).returncode == 0


@windows_only
def test_git_bash_cd_folds_dot_dot_above_a_link_by_name() -> None:
    # 守りが前提にしている Git Bash の読み方。cd は .. を名前の上で畳む（/ の別名の上は /proc）。
    # ほかのコマンドと cd -P は、リンクの先から辿る
    bash = find_git_bash().path
    if bash is None:
        pytest.skip("Git Bash is not installed")
    script = " && ".join(
        [
            'cd /proc/cygdrive/.. && test "$PWD" = /proc && test -d cygdrive/usr',
            'cd /proc/self/root/.. && test "$PWD" = /proc/self && test -d root/usr',
            'cd /proc/self/cwd/.. && test "$PWD" = /proc/self',
            'cd /dev/fd/.. && test "$PWD" = /dev',
            'cd /proc && cd cygdrive/.. && test "$PWD" = /proc',
            # 前の cd が通って来た名前の上を戻る（子のシェルも、その名前を受け継ぐ）
            'cd /proc/self/cwd && cd .. && test "$PWD" = /proc/self && test -d root/usr',
            'cd /proc/cygdrive && cd .. && test "$PWD" = /proc',
            'cd /proc/self/root/usr && cd ../.. && test "$PWD" = /proc/self',
            "cd /proc/self/cwd && bash -c 'cd .. && test \"$PWD\" = /proc/self'",
            "cd /proc/self/cwd && env -C / bash -c 'cd .. && test \"$PWD\" = /proc/self'",
            'cd /proc/self/cwd && cd -P .. && test "$PWD" != /proc/self',
            'cd /proc/cygdrive/usr/.. && test "$(pwd -P)" = /',
            'cd -P /proc/cygdrive/.. && test "$PWD" = /',
        ]
    )
    assert subprocess.run([bash, "-c", script]).returncode == 0


@windows_only
def test_a_cd_above_a_link_reaches_the_guards(tmp_path: Path) -> None:
    if shell_root() is None:
        pytest.skip("Git Bash is not installed")
    root = tmp_path.resolve() / "ws"
    (root / ".satsuma").mkdir(parents=True)
    (root / "build").mkdir()
    written = root.as_posix()
    drive = f"{written[0].lower()}{written[2:]}"
    # 子のシェルに渡す文は、まるごと 1 度だけ引用する（場所に空白があっても 1 つの引数のまま）
    child = f"cd .. && rm -rf {quote('root/' + drive)}"
    for command in (
        f"cd /proc/cygdrive/.. && rm -rf {quote('cygdrive/' + drive)}",
        f"cd /proc/cygdrive/{drive[0]}/../.. && rm -rf {quote('cygdrive/' + drive)}",
        f"cd /proc/self/root/.. && rm -rf {quote('root/' + drive)}",
        f"cd /proc/self/cwd/.. && rm -rf {quote('root/' + drive)}",
        f"cd /proc && cd cygdrive/.. && rm -rf {quote('cygdrive/' + drive)}",
        f"cd /proc/self/cwd && cd .. && rm -rf {quote('root/' + drive)}",
        f"cd /proc/cygdrive && cd .. && rm -rf {quote('cygdrive/' + drive)}",
        f"cd /proc/self/root && cd .. && rm -rf {quote('root/' + drive)}",
        f"cd /proc/cygdrive/{drive[0]} && cd ../.. && rm -rf {quote('cygdrive/' + drive)}",
        f"cd /proc/self/cwd && bash -c {quote(child)}",
        f"cd /proc/cygdrive/.. && rm -rf {quote('cygdrive/' + drive + '/.satsuma')}",
        f"rm -rf {quote('/dev/fd/../root/' + drive)}",
        "rm -rf /dev/fd/../cwd/.satsuma",
    ):
        assert _prohibited(check_bash(command, root)), command
    inside = quote("/proc/cygdrive/" + drive)
    assert check_bash(f"cd {inside} && rm -rf build", root) is None
    assert check_bash(f"cd {inside}/build && cd .. && rm -rf build", root) is None
    state = quote("cygdrive/" + drive + "/.satsuma/policy.md")
    assert _write(f"cd /proc/cygdrive/.. && cp x {state}", root) is not None
    assert _write(f"cd /proc/cygdrive && cd .. && cp x {state}", root) is not None
    assert _write(f"cp x {quote('/dev/fd/../root/' + drive + '/.satsuma/policy.md')}", root)
    assert _write(f"cd /proc/cygdrive/.. && cp x {quote('cygdrive/' + drive + '/b')}", root) is None


@windows_only
def test_deletions_through_proc_are_refused(tmp_path: Path) -> None:
    root = tmp_path.resolve() / "ws"
    (root / ".satsuma").mkdir(parents=True)
    (root / "build").mkdir()
    for command in (
        "rm -rf /proc/self/cwd/..",
        "rm -rf /proc/self/cwd/.satsuma",
        "cd build && rm -rf /proc/self/cwd/../.satsuma",
        "cd /proc/self/cwd/build && rm -rf ../.satsuma",
        "rm -rf /proc/1234/cwd/..",
        "rm -rf /pro?/cygdrive/c/Users",
    ):
        assert _prohibited(check_bash(command, root)), command
    assert check_bash("rm -rf /proc/self/cwd/build", root) is None
    assert _write("cp x /proc/self/cwd/.satsuma/policy.md", root) is not None
    assert _write("cd /proc/self/cwd/.satsuma && cp x policy.md", root) is not None
    assert _write("cat /proc/cpuinfo > out.txt", root) is None


@windows_only
def test_a_relative_word_from_the_git_bash_root_is_read_through_the_link(tmp_path: Path) -> None:
    if shell_root() is None:
        pytest.skip("Git Bash is not installed")
    root = tmp_path.resolve() / "ws"
    (root / ".satsuma").mkdir(parents=True)
    written = root.as_posix()
    drive = f"proc/cygdrive/{written[0].lower()}{written[2:]}"
    assert _prohibited(check_bash(f"cd / && rm -rf {quote(drive)}", root))
    assert _write(f"cd / && cp x {quote(drive + '/.satsuma/policy.md')}", root) is not None
    assert _unread(check_bash("cd / && rm -rf proc/1234/cwd/..", root))
