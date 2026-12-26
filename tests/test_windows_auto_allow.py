"""Windows の自動許可は、Git Bash の読み方（MSYS の形・``..`` の畳み方・リンク）で判定する。"""

from __future__ import annotations

import glob
import os
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path, PureWindowsPath
from typing import Any

import pytest

from satsumaestro.osdep import paths as paths_mod
from satsumaestro.osdep import shell as shell_mod
from satsumaestro.osdep.host import Host
from satsumaestro.osdep.paths import shell_readings
from satsumaestro.osdep.shell import find_git_bash
from satsumaestro.security import auto_allow, deletion_guard
from satsumaestro.security import jail as jail_mod
from satsumaestro.security.auto_allow import (
    _DEFAULT_SECRET_PATTERNS,
    AutoAllowVerdict,
    SecretMatcher,
    evaluate_auto_allow,
)
from satsumaestro.security.jail import WorkspaceJail

WINDOWS = Host("windows", "AMD64")
POSIX = Host("posix", "arm64")

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows の実物で確かめる")


def _windows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *parts: str) -> Path:
    """Windows と見せた作業場所（/ は git、/tmp は temp、/m は top に写す）。"""
    monkeypatch.setattr(shell_mod, "current_host", lambda: WINDOWS)
    monkeypatch.setattr(paths_mod, "current_host", lambda: WINDOWS)
    top = tmp_path.resolve()
    root = top.joinpath(*parts)
    (root / "sub").mkdir(parents=True)
    (root / "sub" / "f.txt").write_text("t\n")
    (root / "a.txt").write_text("TODO: x\n")
    (root / ".env").write_text("KEY=1\n")
    (root / "k.pem").write_text("pem\n")
    git, temp = top / "git", top / "temp"
    (git / "usr" / "bin").mkdir(parents=True)
    temp.mkdir(exist_ok=True)
    places = {"m": top, "tmp": temp, "bin": git / "usr" / "bin"}

    def host_path(word: str, host: Host | None = None) -> str:
        # 本物の Windows では、写した後のパスは / で始まらない（もう一度は写さない）
        if not word.startswith("/") or word.startswith(str(top)):
            return word
        if word.startswith("//") and not word.startswith("///"):
            return str(PureWindowsPath(word))
        names = paths_mod._msys_parts(word)
        base = places.get(names[0]) if names else None
        return str(Path(git, *names) if base is None else Path(base, *names[1:]))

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
        return shell_readings(
            word,
            here=on_drive(here) or here,
            roots=[on_drive(r) or r for r in roots],
            temp=on_drive(temp),
            host=host,
        )

    def problem(path: str) -> str | None:
        # top の下を M:\ の下と見せる（POSIX の絶対パスは、Windows では根からのパスに見える）
        if path.startswith(str(top)):
            path = "M:" + path[len(str(top)) :]
        return paths_mod.windows_path_problem(path)

    monkeypatch.setattr(auto_allow, "host_path", host_path)
    monkeypatch.setattr(deletion_guard, "shell_root", lambda: str(git))
    monkeypatch.setattr(deletion_guard, "shell_temp", lambda: str(temp))
    monkeypatch.setattr(deletion_guard, "shell_readings", readings)
    monkeypatch.setattr(jail_mod, "windows_path_problem", problem)
    return root


@pytest.fixture
def ws(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Windows と見せた ``M:\\ws``（Git Bash は ``/m/ws`` と呼ぶ）。"""
    return _windows(tmp_path, monkeypatch, "ws")


@pytest.fixture
def tws(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """一時のフォルダの下の作業場所（Git Bash は ``/tmp/ws`` とも ``/m/temp/ws`` とも呼ぶ）。"""
    return _windows(tmp_path, monkeypatch, "temp", "ws")


def _verdict(root: Path, command: str, *, names: bool = False) -> AutoAllowVerdict:
    # names: 名前の検査も Windows の規則で（jail が Windows のときだけ、使えない名前を断る）
    jail = WorkspaceJail(root, host=WINDOWS if names else None)
    return evaluate_auto_allow(command, jail=jail, secrets=SecretMatcher(_DEFAULT_SECRET_PATTERNS))


# ── MSYS の形 ──


@pytest.mark.parametrize(
    "command",
    ["cat /m/ws/a.txt", "wc -l /m/ws/sub/f.txt", "ls /m/ws", "rg TODO /m/ws/a.txt"],
)
def test_a_path_in_the_git_bash_form_is_read_where_git_bash_reads_it(
    ws: Path, command: str
) -> None:
    assert _verdict(ws, command).kind == "allow"


@pytest.mark.parametrize(
    ("command", "secret"),
    [
        ("cat /m/ws/.env", ".env"),
        ("cat /m/ws/*.pem", "k.pem"),
        ("cat /proc/self/root/m/ws/.env", ".env"),
        ("cat /proc/cygdrive/m/ws/.env", ".env"),
    ],
)
def test_a_secret_in_the_git_bash_form_is_reported(ws: Path, command: str, secret: str) -> None:
    v = _verdict(ws, command)
    assert v.kind == "secret" and v.paths == (secret,)


def test_a_jq_glob_in_the_git_bash_form_is_read_where_git_bash_reads_it(ws: Path) -> None:
    assert _verdict(ws, "jq -n /m/ws/e*").kind == "allow"
    (ws / "env").write_text("")
    verdict = _verdict(ws, "jq -n /m/ws/e*")
    assert verdict.kind == "reject"
    assert "glob the shell may expand to a jq program" in (verdict.reason or "")


def test_a_path_in_the_git_bash_form_outside_the_workspace_is_refused(ws: Path) -> None:
    assert _verdict(ws, "cat /usr/bin/x").kind == "reject"
    assert _verdict(ws, "cat /tmp/x").kind == "reject"


# ── 置き場所の外へ上がる .. ──


def test_a_climb_above_the_drive_reads_from_the_shell_root(ws: Path) -> None:
    # Git Bash は /m/ws/../.. を / と読み、その下の m をドライブと読む（Windows は top の親の m）
    v = _verdict(ws, "cat ../../m/ws/.env")
    assert v.kind == "secret" and v.paths == (".env",)
    assert _verdict(ws, "cat ../../m/ws/a.txt").kind == "allow"
    assert _verdict(ws, "cat ../../usr/bin/x").kind == "reject"


def test_a_place_called_in_two_ways_is_judged_in_both(tws: Path) -> None:
    # /m/temp/ws からは作業場所の中、/tmp/ws からは Git の入れ先の temp。どちらでも読み得る
    v = _verdict(tws, "cat ../../temp/ws/a.txt")
    assert v.kind == "reject" and "git" in v.reason
    # 外と読む呼び方で断っても、中と読む呼び方で秘密に当たれば秘密として知らせる
    v = _verdict(tws, "cat ../../temp/ws/.env")
    assert v.kind == "secret" and v.paths == (".env",)
    assert _verdict(tws, "cat ../ws/a.txt").kind == "allow"


def test_a_cd_the_shell_reads_differently_stops_the_auto_allow(tws: Path) -> None:
    v = _verdict(tws, "cd ../../temp/ws/sub && cat f.txt")
    assert v.kind == "reject" and v.reason.startswith("cd: cd target read differently")
    assert _verdict(tws, "cd /proc/self/cwd/sub && cat f.txt").kind == "reject"
    assert _verdict(tws, "cd sub && cat f.txt").kind == "allow"


def test_a_cd_in_the_git_bash_form_moves_the_place(ws: Path) -> None:
    assert _verdict(ws, "cd /m/ws/sub && cat f.txt").kind == "allow"
    assert _verdict(ws, "cd /m/ws/sub && cat ../.env").kind == "secret"


# ── /proc と /dev/fd のリンク ──


def test_proc_self_cwd_is_the_place_the_command_runs_in(ws: Path) -> None:
    v = _verdict(ws, "cat /proc/self/cwd/.env")
    assert v.kind == "secret" and v.paths == (".env",)
    assert _verdict(ws, "cat /proc/self/cwd/a.txt").kind == "allow"
    assert _verdict(ws, "cd sub && cat /proc/self/cwd/../a.txt").kind == "allow"
    assert _verdict(ws, "rg TODO /proc/self/cwd/a.txt").kind == "allow"


def test_a_link_whose_destination_the_command_does_not_show_is_refused(ws: Path) -> None:
    v = _verdict(ws, "cat /proc/1/cwd/a.txt")
    assert v.kind == "reject" and "does not show" in v.reason
    # 場所は分からなくても、名前が秘密のファイルなら秘密として知らせる
    v = _verdict(ws, "cat /proc/1/cwd/.env")
    assert v.kind == "secret" and v.paths == ("/proc/1/cwd/.env",)
    for command in ("cat /dev/fd/3", "cat /proc/self/fd/3", "cat /dev/stdin"):
        v = _verdict(ws, command)
        assert v.kind == "reject" and v.reason.startswith("path read through a link"), command


# ── 別の共有 ──


def test_another_share_is_refused_without_touching_it(
    ws: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    touched: list[str] = []
    real_glob = glob.glob
    real_is_file = Path.is_file

    def spy_glob(pattern: str, *args: object, **kwargs: object) -> list[str]:
        touched.append(pattern)
        return real_glob(pattern, *args, **kwargs)  # type: ignore[arg-type]

    def spy_is_file(self: Path, *args: object, **kwargs: object) -> bool:
        touched.append(str(self))
        return real_is_file(self)

    monkeypatch.setattr(glob, "glob", spy_glob)
    monkeypatch.setattr(Path, "is_file", spy_is_file)
    for command in ("cat //server/share/x", "cat //server/share/*.txt", "rg x //server/s/a.txt"):
        assert _verdict(ws, command).kind == "reject", command
    assert not [t for t in touched if "server" in t]


def _touched(monkeypatch: pytest.MonkeyPatch, mark: str) -> list[str]:
    """``mark`` を含むパスに触れた呼び出しを控える一覧。"""
    touched: list[str] = []

    def watch(module: Any, name: str) -> None:
        real = getattr(module, name)

        def call(path: Any, *args: Any, **kwargs: Any) -> Any:
            if mark in str(path):
                touched.append(f"{name} {path}")
            return real(path, *args, **kwargs)

        monkeypatch.setattr(module, name, call)

    for name in ("stat", "lstat", "scandir", "listdir", "readlink", "access"):
        watch(os, name)
    for name in ("glob", "iglob"):
        watch(glob, name)
    return touched


def _jq_verdict(root: Path, command: str, env: Mapping[str, str]) -> AutoAllowVerdict:
    jail = WorkspaceJail(root, host=WINDOWS)
    matcher = SecretMatcher(_DEFAULT_SECRET_PATTERNS)
    return evaluate_auto_allow(command, jail=jail, secrets=matcher, env=env)


def _mount_on_a_share(monkeypatch: pytest.MonkeyPatch) -> None:
    """Git Bash の ``/net`` を、別の共有 ``\\\\server\\share`` に写して見せる。"""
    real = auto_allow.host_path

    def host_path(word: str, host: Host | None = None) -> str:
        if not word.startswith("/net"):
            return real(word, host)
        return "\\\\server\\share" + word[4:].replace("/", "\\")

    monkeypatch.setattr(auto_allow, "host_path", host_path)


@pytest.mark.parametrize("names", [False, True])
@pytest.mark.parametrize(
    "command",
    [
        "jq . //server/share/*.json",
        "jq -n //server/share/e*",
        "jq . a.txt //server/share/[ab].json",
        "jq . '\\\\server\\share\\*.json'",
        "jq . a.txt --arg x //server/share/*",
        "jq . /net/*.json",
    ],
)
def test_a_jq_glob_on_another_share_is_refused_without_touching_it(
    ws: Path, monkeypatch: pytest.MonkeyPatch, command: str, names: bool
) -> None:
    _mount_on_a_share(monkeypatch)
    touched = _touched(monkeypatch, "server")
    verdict = _verdict(ws, command, names=names)
    assert (verdict.kind, touched) == ("reject", [])
    assert "outside workspace" in verdict.reason


def test_the_jq_glob_reading_refuses_another_share_without_the_path_check(ws: Path) -> None:
    jail = WorkspaceJail(ws, host=WINDOWS)
    why = auto_allow._jq_reads_elsewhere("jq", ["//server/share/*.json"], ws, jail)
    assert why == "outside workspace: \\\\server\\share\\*.json"


@pytest.mark.parametrize(
    "env",
    [
        {"HOME": "//server/share"},
        {"HOME": "\\\\server\\share\\me"},
        {"HOME": "/net/me"},
        {"HOMEDRIVE": "\\\\server\\share", "HOMEPATH": "\\me"},
        {"USERPROFILE": "\\\\server\\share\\me"},
        {"HOMEDRIVE": "M:", "HOMEPATH": "\\ws", "USERPROFILE": "//server/share"},
    ],
)
def test_jq_with_a_home_on_another_share_is_refused_without_touching_it(
    ws: Path, monkeypatch: pytest.MonkeyPatch, env: dict[str, str]
) -> None:
    _mount_on_a_share(monkeypatch)
    touched = _touched(monkeypatch, "server")
    verdict = _jq_verdict(ws, "jq . a.txt", env)
    assert (verdict.kind, touched) == ("reject", [])
    assert verdict.reason == "jq: jq may read the file .jq of a home folder on another share"


def test_a_secret_file_named_beside_another_share_is_still_a_secret(
    ws: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    touched = _touched(monkeypatch, "server")
    assert _verdict(ws, "jq . //server/share/*.json k.pem").kind == "secret"
    assert _jq_verdict(ws, "jq . k.pem", {"HOME": "//server/share"}).kind == "secret"
    assert touched == []


def test_a_home_on_another_share_stops_no_other_command(
    ws: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    touched = _touched(monkeypatch, "server")
    assert _jq_verdict(ws, "cat a.txt", {"HOME": "//server/share"}).kind == "allow"
    assert _jq_verdict(ws, "jq . a.txt", {"HOME": "/m/ws/sub"}).kind == "allow"
    assert touched == []


@pytest.mark.parametrize("command", ["jq . a.txt", "jq -n keys", "cd sub && jq . f.txt"])
def test_jq_asks_when_the_environment_names_no_home(ws: Path, command: str) -> None:
    # With no home named, Git Bash takes one from the account of the user
    verdict = _jq_verdict(ws, command, {"PATH": "C:\\Windows"})
    assert verdict.kind == "reject"
    assert verdict.reason == (
        "jq: jq may read the file .jq of a home folder the environment does not name"
    )
    assert _jq_verdict(ws, command, {"USERPROFILE": "/m/ws/sub"}).kind == "allow"
    assert _jq_verdict(ws, command, {"HOMEDRIVE": "M:", "HOMEPATH": "\\ws\\sub"}).kind == "allow"


@pytest.mark.parametrize("lone", [{"HOMEDRIVE": "M:"}, {"HOMEPATH": "\\ws\\sub"}])
def test_jq_asks_when_the_environment_names_half_a_drive_home(
    ws: Path, monkeypatch: pytest.MonkeyPatch, lone: dict[str, str]
) -> None:
    # Git Bash joins the two only when both are set, so one of them names no home
    touched = _touched(monkeypatch, ".jq")
    verdict = _jq_verdict(ws, "jq . a.txt", lone)
    assert (verdict.kind, touched) == ("reject", [])
    assert verdict.reason == (
        "jq: jq may read the file .jq of a home folder the environment does not name"
    )
    assert _jq_verdict(ws, "jq . a.txt", {**lone, "USERPROFILE": "/m/ws/sub"}).kind == "allow"
    assert _jq_verdict(ws, "jq . a.txt .env", lone).kind == "secret"


def test_a_home_the_environment_does_not_name_stops_no_other_command(ws: Path) -> None:
    assert _jq_verdict(ws, "jq . a.txt .env", {}).kind == "secret"
    assert _jq_verdict(ws, "cat a.txt", {}).kind == "allow"


# ── Windows が読み替える名前 ──


@pytest.mark.parametrize(
    "command",
    [
        'grep -n "TODO:" a.txt',
        'grep -in "TODO:" a.txt',
        'grep -c --color=never "x." a.txt',
        'egrep "a:b" a.txt',
        'rg -n "x:" a.txt',
        "tr ':' '-' < a.txt",
        "cat a.txt | grep -n 'TODO: x'",
        # 値を次の語で取るオプションの後ろ（値を検索語と取り違えない）
        'grep -A 1 "TODO:" a.txt',
        'grep -n -m 2 "TODO:" a.txt',
        'grep -nA 1 -B1 "TODO:" a.txt',
        'grep --max-count 2 "TODO:" a.txt',
        'grep -C 2 -- "TODO:" a.txt',
        'grep --label -A "TODO:" a.txt',
        'rg -g "*.txt" -m 1 "x:" a.txt',
        'rg --max-count 1 "x:" a.txt',
    ],
)
def test_a_pattern_is_not_refused_as_a_name(ws: Path, command: str) -> None:
    assert _verdict(ws, command, names=True).kind == "allow"


@pytest.mark.parametrize(
    ("command", "name"),
    [
        ("cat a.txt.", "a.txt."),
        ("cat a.txt:x", "a.txt:x"),
        ('grep -n "TODO" a.txt:x', "a.txt:x"),
        ("grep -eTODO a.txt.", "a.txt."),
        ('grep --regexp="TODO" a.txt.', "a.txt."),
        ('grep --reg="TODO" a.txt.', "a.txt."),
        ("grep -fa.txt sub/f.txt.", "sub/f.txt."),
        ("grep - a.txt.", "a.txt."),
        ('grep -A 1 "TODO" a.txt.', "a.txt."),
        ('grep -m 1 "TODO:" a.txt:x', "a.txt:x"),
        ('grep --exclude-from a.txt. "TODO:" sub/f.txt', "a.txt."),
        # 値は - で始まっていても値（--label の値が -A）。その次が検索語で、ファイルは検査する
        ('grep --label -A "TODO" a.txt.', "a.txt."),
        ('grep -m -1 "TODO" a.txt.', "a.txt."),
        # 途中までの長い名前は、値を取るか決められないので、どの語も検査する
        ('grep --lab -A "TODO" a.txt.', "a.txt."),
        ('grep --max 2 "TODO:" a.txt', "TODO:"),
        ("rg --files a.txt. sub/f.txt", "a.txt."),
        ("git show HEAD:a.txt", "HEAD:a.txt"),
    ],
)
def test_a_name_windows_reads_as_another_file_is_refused(ws: Path, command: str, name: str) -> None:
    v = _verdict(ws, command, names=True)
    assert v.kind == "reject" and v.reason == f"path not usable on Windows: {name}"


def test_a_secret_beside_a_refused_name_is_reported(ws: Path) -> None:
    v = _verdict(ws, "git show HEAD:.env", names=True)
    assert v.kind == "secret" and v.paths == (".env",)
    v = _verdict(ws, "cat a.txt. k.pem", names=True)
    assert v.kind == "secret" and v.paths == ("k.pem",)


def test_a_refused_name_is_also_judged_as_the_file_windows_reads(
    ws: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Windows は末尾のドットを落として開く（k.pem. は k.pem）。その読み方でも秘密を見る
    monkeypatch.setattr(auto_allow, "_as_windows_reads", lambda p: Path(str(p).rstrip(". ")))
    v = _verdict(ws, "cat k.pem.", names=True)
    assert v.kind == "secret" and v.paths == ("k.pem",)
    v = _verdict(ws, 'grep -n "TODO" k.pem.', names=True)
    assert v.kind == "secret" and v.paths == ("k.pem",)


def test_a_cd_to_a_name_windows_reads_as_another_place_is_refused(ws: Path) -> None:
    v = _verdict(ws, "cd sub. && cat f.txt", names=True)
    assert v.kind == "reject" and v.reason == "cd: path not usable on Windows: sub."


# ── POSIX ──


def test_posix_reads_the_words_as_written(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Windows の上でも POSIX と見せて読む（本物の Windows では /m/ws を M:\ws に写すので）
    for module in (shell_mod, paths_mod, jail_mod):
        monkeypatch.setattr(module, "current_host", lambda: POSIX)
    root = tmp_path.resolve() / "ws"
    root.mkdir()
    (root / ".env").write_text("K=1\n")
    v = _verdict(root, f"cat ../../{tmp_path.name}/ws/.env")
    assert v.kind == "secret" and v.paths == (".env",)
    v = _verdict(root, "cat /m/ws/.env")
    assert v.kind == "reject" and v.reason == "outside workspace: /m/ws/.env"
    assert _verdict(root, "cat /proc/self/cwd/x").kind == "reject"


# ── Windows の実物 ──


def _drive_form(path: Path) -> str:
    """``C:\\x\\y`` を Git Bash の ``c/x/y`` の形に（先頭の ``/`` は付けない）。"""
    posix = path.as_posix()
    return posix[0].lower() + posix[2:]


@windows_only
def test_on_windows_paths_are_judged_where_git_bash_reads_them(tmp_path: Path) -> None:
    bash = find_git_bash().path
    if bash is None:
        pytest.skip("Git Bash is not installed")
    root = tmp_path.resolve() / "ws"
    root.mkdir()
    (root / "a.txt").write_text("TODO: x\n")
    (root / ".env").write_text("K=1\n")
    up = "../" * len(root.parts)
    # Windows は C:\.. を C:\ と読むが、Git Bash は / と読む。/ の下の Users は Git の入れ先の中
    beside = f"{up}{root.as_posix()[3:]}/a.txt"
    done = subprocess.run([bash, "-c", 'test -e "$1"', "bash", beside], cwd=root)
    assert done.returncode != 0
    assert _verdict(root, f"cat '{beside}'").kind == "reject"
    for command in (
        f"cat '{up}{_drive_form(root)}/.env'",
        f"cat '/{_drive_form(root)}/.env'",
        "cat /proc/self/cwd/.env",
        "cat .env.",
    ):
        v = _verdict(root, command)
        assert v.kind == "secret" and v.paths == (".env",), command
    for command in (
        f"cat '/{_drive_form(root)}/a.txt'",
        "cat /proc/self/cwd/a.txt",
        'grep -n "TODO:" a.txt',
    ):
        assert _verdict(root, command).kind == "allow", command
    assert _verdict(root, "cat a.txt.").reason == "path not usable on Windows: a.txt."
