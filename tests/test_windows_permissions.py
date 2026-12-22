"""権限の層の Windows の規則（コマンドの名前・包み・Git Bash の形のパス・システムの置き場所）。"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from shlex import quote

import pytest

from satsumaestro.osdep import paths as paths_mod
from satsumaestro.osdep import shell as shell_mod
from satsumaestro.osdep.host import Host, effective_uid
from satsumaestro.osdep.paths import windows_anchored, windows_system_dirs
from satsumaestro.osdep.shell import command_name, extra_wrappers, shell_root
from satsumaestro.security import deletion_guard, state_write_guard
from satsumaestro.security.deletion_guard import (
    PROHIBITED_DELETION_PREFIX,
    check_bash,
    check_path,
    simple_commands,
)
from satsumaestro.security.find_expr import FindExpression
from satsumaestro.security.self_invocation_guard import check_bash as self_invocation
from satsumaestro.security.state_write_guard import PROHIBITED_STATE_WRITE_PREFIX

WINDOWS = Host("windows", "AMD64")
POSIX = Host("posix", "arm64")

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows の実物で確かめる")


@pytest.fixture
def on_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    """権限の層が見る OS を Windows にする（字句の規則だけを試す）。"""
    for module in (shell_mod, paths_mod):
        monkeypatch.setattr(module, "current_host", lambda: WINDOWS)


@pytest.fixture
def on_posix(monkeypatch: pytest.MonkeyPatch) -> None:
    for module in (shell_mod, paths_mod):
        monkeypatch.setattr(module, "current_host", lambda: POSIX)


@pytest.fixture
def ws(tmp_path: Path) -> Path:
    root = tmp_path.resolve() / "ws"
    (root / ".satsuma").mkdir(parents=True)
    (root / ".satsuma" / "policy.md").write_bytes(b"x")
    (root / ".satsuma" / "cache.pyc").write_bytes(b"x")
    return root


@pytest.fixture
def msys(ws: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """``/m/…`` を作業場所の親の下と読む写し方に差し替える（Git Bash の ``/c/…`` の代わり）。"""
    base = ws.parent

    def fake(word: str, host: Host | None = None) -> str:
        inside = word == "/m" or word.startswith("/m/")
        return str(base / word[3:]) if inside else word

    monkeypatch.setattr(deletion_guard, "host_path", fake)
    return base


def _prohibited(reason: str | None) -> bool:
    return reason is not None and reason.startswith(PROHIBITED_DELETION_PREFIX)


def _rm(path: str) -> str:
    """``path`` を消す bash の文（空白のあるパスも 1 語になるように引用する）。"""
    return f"rm -rf {quote(path)}"


# ── コマンドの名前 ──


@pytest.mark.parametrize(
    ("word", "name"),
    [
        ("rm", "rm"),
        ("RM.exe", "rm"),
        ("C:\\Program Files\\Git\\usr\\bin\\rm.exe", "rm"),
        ("/usr/bin/Grep.EXE", "grep"),
        ("C:rm.exe", "rm"),
        ("npm.cmd", "npm"),
        ("build.bat", "build"),
        ("satsumaestro.exe", "satsumaestro"),
        (".exe", ".exe"),
        ("python3.13", "python3.13"),
    ],
)
def test_windows_command_names(word: str, name: str) -> None:
    assert command_name(word, WINDOWS) == name


def test_posix_command_names_are_the_basename() -> None:
    assert command_name("/usr/bin/RM.exe", POSIX) == "RM.exe"
    assert command_name("C:\\Tools\\rm", POSIX) == "C:\\Tools\\rm"
    assert command_name("rm", POSIX) == "rm"


@pytest.mark.usefixtures("on_windows")
@pytest.mark.parametrize(
    ("word", "name"),
    [
        ("RM.exe", "rm"),
        ("C:\\Tools\\RM.EXE", "rm"),
        ("C:/Tools/Rm.Exe", "rm"),
        ("C:rm.exe", "rm"),
        ("${TOOLS}/rm.exe", "rm"),
        ("${X:-C:\\a\\rm}.exe", "${x:-c:\\a\\rm}"),
        ("$X.exe", "$x"),
    ],
)
def test_the_guards_read_windows_program_names(word: str, name: str) -> None:
    assert deletion_guard.command_name(word) == name


@pytest.mark.usefixtures("on_posix")
def test_the_guards_keep_posix_program_names() -> None:
    assert deletion_guard.command_name("RM.exe") == "rm.exe"
    assert deletion_guard.command_name("C:\\Tools\\rm") == "c:\\tools\\rm"
    assert deletion_guard.command_name("/usr/bin/RM") == "rm"


@pytest.mark.usefixtures("on_windows")
@pytest.mark.parametrize(
    "command",
    [
        "RM.exe -rf ..",
        "'C:\\Program Files\\Git\\usr\\bin\\rm.exe' -rf ..",
        "C:/Tools/RM.EXE -rf ..",
        "C:rm.exe -rf ..",
        "winpty rm -rf ..",
        "winpty -Xallow-non-tty RM.EXE -rf ..",
        "w[i]npty rm -rf ..",
        "BASH.EXE -c 'rm -rf ..'",
        "find . -exec RM.exe -rf .. \\;",
        "RMDIR.exe ..",
    ],
)
def test_windows_names_are_still_prohibited_deletions(ws: Path, command: str) -> None:
    assert _prohibited(check_bash(command, ws)), command


@pytest.mark.usefixtures("on_posix")
@pytest.mark.parametrize(
    "command",
    ["RM.exe -rf ..", "'C:\\Tools\\rm' -rf ..", "winpty rm -rf ..", "BASH.EXE -c 'rm -rf ..'"],
)
def test_posix_does_not_read_windows_names(ws: Path, command: str) -> None:
    assert check_bash(command, ws) is None, command


@pytest.mark.usefixtures("on_windows")
@pytest.mark.parametrize(
    "command",
    [
        "satsumaestro.exe repl",
        "STRO.EXE",
        "'C:\\Users\\me\\.local\\bin\\satsuma.exe' repl",
        "PYTHON.EXE -m satsumaestro",
        "py.exe -3 -m satsumaestro",
        "winpty stro repl",
        "w[i]npty stro repl",
        "winpty -Xallow-non-tty python.exe -m satsumaestro",
        "uv.exe run satsumaestro",
        "bash.exe -c 'stro.exe repl'",
    ],
)
def test_windows_names_are_still_self_invocations(command: str) -> None:
    assert self_invocation(command) is not None, command


@pytest.mark.usefixtures("on_posix")
@pytest.mark.parametrize("command", ["satsumaestro.exe repl", "winpty stro repl"])
def test_posix_self_invocation_is_unchanged(command: str) -> None:
    assert self_invocation(command) is None, command


@pytest.mark.usefixtures("on_windows")
def test_windows_reads_the_names_of_simple_commands() -> None:
    assert simple_commands("GREP.EXE foo a.txt && C:/x/Sed.exe -n p") == [
        (False, "grep", ["foo", "a.txt"]),
        (False, "sed", ["-n", "p"]),
    ]


@pytest.mark.usefixtures("on_posix")
def test_posix_simple_commands_keep_the_written_name() -> None:
    assert simple_commands("GREP.EXE foo") == [(False, "GREP.EXE", ["foo"])]


def test_winpty_is_a_wrapper_only_on_windows() -> None:
    assert extra_wrappers(WINDOWS) == {"winpty"}
    assert extra_wrappers(POSIX) == frozenset()


# ── Git Bash の形のパス ──


def test_shell_paths_are_read_before_the_deletion_is_judged(ws: Path, msys: Path) -> None:
    for command in (
        "rm -rf /m/ws",
        "rm -rf /m/ws/..",
        "rm -rf /m/ws/.satsuma",
        "rm -rf /m/w*",
        "cd /m && rm -rf ws",
        "cd /m/ws/.satsuma && rm -rf policy.md",
        "env -C /m rm -rf ws",
        "find /m/ws -delete",
        "find /m/w? -name policy.md -delete",
        "find /m/ws -name policy.md -exec rm {} +",
    ):
        assert _prohibited(check_bash(command, ws)), command
    assert _prohibited(check_path("/m/ws/.satsuma", ws))
    (ws / "build").mkdir()
    assert check_bash("rm -rf /m/ws/build", ws) is None
    assert check_bash("find /m/ws/build -delete", ws) is None


def test_find_reads_its_path_tests_against_the_written_root(ws: Path, msys: Path) -> None:
    # find は起点を書かれた形のまま出すので、型は /m/ws/… と照らす
    kept = "find /m/ws -path /m/ws/.satsuma -prune -o -name '*.pyc' -exec rm {} +"
    other = f"find /m/ws -path {ws.as_posix()}/.satsuma -prune -o -name '*.pyc' -exec rm {{}} +"
    assert check_bash(kept, ws) is None
    assert _prohibited(check_bash(other, ws))


def test_shell_paths_are_read_before_a_state_write_is_judged(ws: Path, msys: Path) -> None:
    for command in (
        "cp a /m/ws/.satsuma/policy.md",
        "echo x > /m/ws/.satsuma/policy.md",
        "cd /m/ws/.satsuma && cp ../a policy.md",
        "find /m/ws -name policy.md -exec chmod 600 {} +",
    ):
        reason = state_write_guard.check_bash(command, ws)
        assert reason is not None and reason.startswith(PROHIBITED_STATE_WRITE_PREFIX), command
    assert state_write_guard.check_tool("write_file", "/m/ws/.satsuma/policy.md", ws) is not None
    assert state_write_guard.check_bash("cp a /m/ws/b", ws) is None
    assert state_write_guard.check_tool("write_file", "/m/ws/b", ws) is None


def test_the_place_the_shell_reads_as_its_root_is_not_deleted(
    ws: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    git = ws.parent / "git"
    (git / "usr" / "bin").mkdir(parents=True)
    # bash の文に書くので / 区切りにする（引用しない \ は bash が外す）
    written = git.as_posix()
    for command in (_rm(written), _rm(f"{written}/usr")):
        assert check_bash(command, ws) is None, command
    monkeypatch.setattr(deletion_guard, "shell_root", lambda: str(git))
    for command in (_rm(written), _rm(f"{written}/usr")):
        reason = check_bash(command, ws)
        assert _prohibited(reason) and "filesystem root" in str(reason), command
    assert check_bash(_rm(f"{written}/usr/bin"), ws) is None


def test_a_linked_shell_root_is_also_compared_by_where_it_points(
    ws: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 入れ先がリンクの Git（Scoop の current など）。対象は親を辿った形で比べられる
    real = ws.parent / "git-2.0"
    (real / "usr").mkdir(parents=True)
    link = ws.parent / "current"
    link.symlink_to(real, target_is_directory=True)
    monkeypatch.setattr(deletion_guard, "shell_root", lambda: str(link))
    for command in (_rm(f"{link.as_posix()}/usr"), _rm(f"{real.as_posix()}/usr")):
        assert _prohibited(check_bash(command, ws)), command


def test_a_shell_root_linked_to_another_place_later_is_followed(
    ws: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 動いている間にリンクの先が替わっても（Git の更新など）、替わった先を根として比べる
    old, new = ws.parent / "git-2.0", ws.parent / "git-2.1"
    for real in (old, new):
        (real / "usr").mkdir(parents=True)
    link = ws.parent / "current"
    link.symlink_to(old, target_is_directory=True)
    monkeypatch.setattr(deletion_guard, "shell_root", lambda: str(link))
    assert _prohibited(check_bash(_rm(f"{old.as_posix()}/usr"), ws))
    link.unlink()
    link.symlink_to(new, target_is_directory=True)
    for command in (_rm(f"{link.as_posix()}/usr"), _rm(f"{new.as_posix()}/usr")):
        reason = check_bash(command, ws)
        assert _prohibited(reason) and "filesystem root" in str(reason), command
    assert check_bash(_rm(f"{old.as_posix()}/usr"), ws) is None


def test_windows_system_locations_are_not_deleted(
    ws: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    system = ws.parent / "Windows"
    (system / "System32").mkdir(parents=True)
    (ws.parent / "other").mkdir()
    monkeypatch.setattr(deletion_guard, "effective_uid", lambda: None)
    monkeypatch.setattr(deletion_guard, "windows_system_dirs", lambda: [str(system)])
    reason = check_bash(_rm(f"{system.as_posix()}/System32"), ws)
    assert _prohibited(reason) and "Windows system location" in str(reason)
    assert check_bash(_rm(f"{ws.parent.as_posix()}/other"), ws) is None
    # 無い物は消せないので、断らない
    assert check_bash(_rm(f"{system.as_posix()}/missing"), ws) is None


def test_windows_system_dirs_follow_the_environment() -> None:
    env = {"SystemRoot": "D:\\WIN", "ProgramFiles": "relative\\path"}
    assert windows_system_dirs(env) == ["D:\\WIN", "C:\\Program Files (x86)", "C:\\ProgramData"]


def test_windows_has_no_effective_user_id() -> None:
    assert effective_uid(WINDOWS) is None


@pytest.mark.posix_only
def test_posix_has_an_effective_user_id() -> None:
    assert effective_uid(POSIX) == os.geteuid()


# ── cd と find ──


@pytest.mark.parametrize("word", ["C:\\x", "C:/x", "C:x", "\\x", ".\\x", "..\\x"])
def test_windows_bash_does_not_search_cdpath_for_these(word: str) -> None:
    assert windows_anchored(word, WINDOWS)
    assert not windows_anchored(word, POSIX)


def test_relative_words_are_still_searched_in_cdpath() -> None:
    assert not windows_anchored("sub/x", WINDOWS)


@pytest.mark.usefixtures("on_windows")
def test_a_drive_path_is_a_known_destination_with_cdpath(ws: Path) -> None:
    assert deletion_guard._cd(["C:/x"], ws, True) != [None]
    assert deletion_guard._cd(["x"], ws, True) == [None]


@pytest.mark.usefixtures("on_posix")
def test_posix_searches_cdpath_for_a_word_with_a_colon(ws: Path) -> None:
    assert deletion_guard._cd(["C:/x"], ws, True) == [None]


def test_path_tests_are_undecided_when_the_shown_root_is_unknown(ws: Path) -> None:
    tokens = ["-path", "./.satsuma", "-prune", "-o", "-name", "*.pyc", "-exec", "rm", "{}", "+"]
    expression = FindExpression(tokens, lambda words: True)
    state = ws / ".satsuma"
    assert expression.first_changed(".", ws, state) is None
    assert expression.first_changed(".", ws, state, exact=False) == state / "cache.pyc"
    assert expression.first_changed(".", ws, state) is None


@pytest.mark.parametrize("root", ["~/w", "$HOME/w", "${HOME}/w", "w*", "/m/w?", "[w]"])
def test_the_shell_expands_a_find_root_in_its_own_form_on_windows(
    root: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(shell_mod, "current_host", lambda: POSIX)
    assert deletion_guard._shown_as_written(root)
    monkeypatch.setattr(shell_mod, "current_host", lambda: WINDOWS)
    assert not deletion_guard._shown_as_written(root)
    assert deletion_guard._shown_as_written("/c/proj")
    assert deletion_guard._shown_as_written("C:/proj")


def test_find_from_an_expanded_root_on_windows_is_read_without_its_path_tests(
    ws: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # ~ の先は、POSIX は HOME、Windows は USERPROFILE から読まれる
    monkeypatch.setenv("HOME", str(ws.parent))
    monkeypatch.setenv("USERPROFILE", str(ws.parent))
    command = "find ~/ws -path '*/.satsuma' -prune -o -name '*.pyc' -exec rm {} +"
    monkeypatch.setattr(shell_mod, "current_host", lambda: POSIX)
    assert check_bash(command, ws) is None
    monkeypatch.setattr(shell_mod, "current_host", lambda: WINDOWS)
    # 展開した後のパスは OS の形。Linux のテストの置き場所（/tmp の下）を Git Bash の /tmp にしない
    real = deletion_guard.host_path
    native = str(ws.parent)
    monkeypatch.setattr(
        deletion_guard,
        "host_path",
        lambda word, host=None: word if word.startswith(native) else real(word, host),
    )
    assert _prohibited(check_bash(command, ws))
    # 名前の条件は、起点の書き方が分からなくても決まる
    assert check_bash("find ~/ws -name '*.tmp' -exec rm {} +", ws) is None


# ── Windows の実機 ──


def _msys(path: Path) -> str:
    drive, rest = path.drive, path.as_posix()[len(path.drive) :]
    return f"/{drive[0].lower()}{rest}"


@windows_only
def test_deleting_under_windows_system_dirs_is_prohibited(tmp_path: Path) -> None:
    # Windows を入れた場所は機械ごとに違うので、環境から読む（ふつうは C:\Windows）
    drivers = Path(windows_system_dirs()[0]) / "System32" / "drivers"
    assert drivers.is_dir()
    for written in (_msys(drivers), drivers.as_posix(), str(drivers)):
        reason = check_bash(_rm(written), tmp_path)
        assert _prohibited(reason) and "Windows system location" in str(reason), written


@windows_only
def test_deleting_the_git_bash_root_is_prohibited(tmp_path: Path) -> None:
    root = shell_root()
    if root is None:
        pytest.skip("Git Bash is not installed")
    for command in ("rm -rf /", "rm -rf /usr", f"rm -rf '{root}'", f"rm -rf '{root}\\usr'"):
        reason = check_bash(command, tmp_path)
        assert _prohibited(reason) and "filesystem root" in str(reason), command


@windows_only
def test_git_bash_paths_reach_the_guards(tmp_path: Path) -> None:
    root = tmp_path.resolve() / "ws"
    (root / ".satsuma").mkdir(parents=True)
    (root / "build").mkdir()
    shell = _msys(root)
    for command in (
        _rm(shell),
        _rm(f"{shell}/.."),
        f"RM.exe -rf {quote(shell + '/.satsuma')}",
        f"cd {quote(shell + '/..')} && rm -rf ws",
        f"find {quote(shell)} -delete",
    ):
        assert _prohibited(check_bash(command, root)), command
    assert check_bash(_rm(f"{shell}/build"), root) is None
    written = f"cp a {quote(shell + '/.satsuma/policy.md')}"
    assert state_write_guard.check_bash(written, root) is not None
    assert state_write_guard.check_tool("write_file", f"{shell}/.satsuma/x", root) is not None
