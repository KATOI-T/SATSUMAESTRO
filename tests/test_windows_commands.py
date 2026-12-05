"""コマンドの検査と永続許可が読む Windows の入れ子のシェル・コマンド・システムのパス。"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from satsumaestro.osdep import paths as paths_mod
from satsumaestro.osdep import shell as shell_mod
from satsumaestro.osdep.host import Host
from satsumaestro.security import bash_pipeline
from satsumaestro.security.bash_pipeline import CommandKind, command_kind, review_command
from satsumaestro.security.enforcer import PermissionMode
from satsumaestro.security.jail import WorkspaceJail
from satsumaestro.security.remember_guard import DESTRUCTIVE, UNPARSABLE, remember_blocker
from satsumaestro.tools.bash_validation import validate_bash
from satsumaestro.tools.builtins.bash import _runs_tests, benign_exit
from satsumaestro.util.errors import PathEscapeError

WINDOWS = Host("windows", "AMD64")
POSIX = Host("posix", "arm64")
RO = PermissionMode.READ_ONLY
WW = PermissionMode.WORKSPACE_WRITE
DFA = PermissionMode.DANGER_FULL_ACCESS

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows の実物で確かめる")


@pytest.fixture
def on_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    """コマンドの検査が見る OS を Windows にする（字句の規則だけを試す）。"""
    for module in (shell_mod, paths_mod, bash_pipeline):
        monkeypatch.setattr(module, "current_host", lambda: WINDOWS)


@pytest.fixture
def on_posix(monkeypatch: pytest.MonkeyPatch) -> None:
    for module in (shell_mod, paths_mod, bash_pipeline):
        monkeypatch.setattr(module, "current_host", lambda: POSIX)


# ── 入れ子のシェルと Windows の状態を変えるコマンド ──

_WINDOWS_COMMANDS = [
    ("cmd //c del x", "another shell"),
    ("CMD.EXE /c dir", "another shell"),
    ("C:/Windows/System32/cmd.exe /c dir", "another shell"),
    ("powershell -c Get-ChildItem", "another shell"),
    ("pwsh -NoProfile -c ls", "another shell"),
    ("wsl ls /mnt/c", "another shell"),
    ("start notepad", "another shell"),
    ("ls && reg add HKCU/x", "Windows system state"),
    ("ls | xargs taskkill //IM x.exe //F", "Windows system state"),
    ("sh -c 'icacls a //grant x:F'", "Windows system state"),
    ("timeout 5 robocopy a b //MIR", "Windows system state"),
    ("attrib -r note.txt", "Windows system state"),
    ("shutdown //s //t 0", "Windows system state"),
    ("wevtutil cl Application", "Windows system state"),
    ("winpty cmd //c del x", "another shell"),
    ("winpty -Xallow-non-tty reg add HKCU/x", "Windows system state"),
    ("$COMSPEC //c del x", "another shell"),
    ('"${ComSpec}" //c del x', "another shell"),
    ("conhost cmd //c del x", "another shell"),
    ("wt cmd //c del x", "another shell"),
    ("forfiles //c 'cmd /c del @file'", "another shell"),
    ("cscript x.vbs", "another shell"),
    ("rundll32 url.dll,FileProtocolHandler x", "another shell"),
    ("explorer x.bat", "another shell"),
    ("find . -name x -exec CMD.exe //c del {} ';'", "another shell"),
    ("eval 'reg delete HKCU/x'", "Windows system state"),
]


@pytest.mark.usefixtures("on_windows")
@pytest.mark.parametrize(("command", "word"), _WINDOWS_COMMANDS)
def test_windows_commands_go_to_the_card_and_stop_in_read_only(
    tmp_path: Path, command: str, word: str
) -> None:
    for mode in (WW, DFA):
        verdict = review_command(command, mode, tmp_path)
        assert verdict.kind == "warn" and word in verdict.message, (mode, verdict)
    assert review_command(command, RO, tmp_path).kind == "block"
    assert remember_blocker("bash", {"command": command}) in (UNPARSABLE, DESTRUCTIVE)


@pytest.mark.usefixtures("on_windows")
@pytest.mark.parametrize(
    "command",
    [
        "f() { reg add HKCU/x; }; f",
        "bash <<< 'cmd //c del x'",
        "bash <<EOF\ncmd //c del x\nEOF",
        "sh -s <<< 'reg add HKCU/x'",
        "{cmd,} //c del x",
        "env -S 'cmd //c del x'",
        "cat <(cmd //c dir)",
    ],
)
def test_windows_commands_are_read_wherever_the_guards_read(tmp_path: Path, command: str) -> None:
    # 削除の守りと同じ範囲を読む（関数・シェルへの入力・ブレース展開・env -S・置き換え）
    for mode in (WW, DFA):
        assert review_command(command, mode, tmp_path).kind == "warn", (command, mode)
    stopped = review_command(command, RO, tmp_path)
    assert stopped.kind == "block" and "read-only mode" in stopped.message, stopped
    assert remember_blocker("bash", {"command": command}) in (UNPARSABLE, DESTRUCTIVE)


@pytest.mark.usefixtures("on_windows")
def test_a_windows_name_in_text_a_shell_does_not_run_is_not_a_command(tmp_path: Path) -> None:
    # シェルに渡さない入力と引数の中の名前は、コマンドではない
    for command in ("cat <<EOF\ncmd is a word\nEOF", "bash <<< 'echo cmd'", "grep -n reg a.txt"):
        assert review_command(command, RO, tmp_path).kind == "allow", command
        assert review_command(command, WW, tmp_path).kind == "allow", command
        assert remember_blocker("bash", {"command": command}) is None, command


@pytest.mark.usefixtures("on_windows")
def test_a_command_too_complex_to_read_goes_to_the_card(tmp_path: Path) -> None:
    verdict = review_command("echo {1..2000}", DFA, tmp_path)
    assert verdict.kind == "warn" and "too complex" in verdict.message
    assert remember_blocker("bash", {"command": "echo {1..2000}"}) == UNPARSABLE


_HIDDEN_SHELL = "bash <<< 'cmd //c del x'"


@pytest.mark.usefixtures("on_windows")
@pytest.mark.parametrize(
    "command",
    [
        f"{_HIDDEN_SHELL}; echo {{1..2000}}",
        f"f() {{ f; }}; f; {_HIDDEN_SHELL}",
        "".join(f"true && cd /tmp/c{k}; " for k in range(16)) + _HIDDEN_SHELL,
    ],
    ids=["braces", "recursion", "places"],
)
def test_a_command_too_complex_to_read_stops_in_read_only(tmp_path: Path, command: str) -> None:
    # 読み切れない文は、中の Windows のシェルも見えないので、read-only では確認に回さずに止める
    assert review_command(command, RO, tmp_path).kind == "block"
    for mode in (WW, DFA):
        verdict = review_command(command, mode, tmp_path)
        assert verdict.kind == "warn" and "too complex" in verdict.message, (mode, verdict)


@pytest.mark.usefixtures("on_windows")
def test_ordinary_commands_are_unchanged_on_windows(tmp_path: Path) -> None:
    for command in ("ls -la", "git status", "grep -rn foo .", "echo format", "winpty ls -la"):
        assert review_command(command, RO, tmp_path).kind == "allow", command
        assert review_command(command, WW, tmp_path).kind == "allow", command
        assert remember_blocker("bash", {"command": command}) is None, command


@pytest.mark.usefixtures("on_posix")
def test_posix_does_not_learn_the_windows_vocabulary(tmp_path: Path) -> None:
    # Windows の名前は、POSIX では知らない語のまま
    for command in (
        "cmd //c del x",
        "reg add x",
        "attrib -r a",
        "winpty rm -r x",
        "wt x",
        "bash <<< 'cmd //c del x'",
        "env -S 'reg add x'",
    ):
        assert review_command(command, RO, tmp_path).kind == "allow", command
        assert review_command(command, WW, tmp_path).kind == "allow", command
        assert remember_blocker("bash", {"command": command}) is None, command


# ── 先頭の語の読み方 ──


@pytest.mark.usefixtures("on_posix")
@pytest.mark.parametrize(
    "command",
    [
        "/opt/homebrew/bin/npm install",
        "/usr/local/bin/pip install requests",
        "/usr/bin/touch x",
        "/bin/rm -r -f build",
        "ls -l tools/rm -R -f",
    ],
)
def test_posix_matches_the_leading_word_as_written(tmp_path: Path, command: str) -> None:
    # 名前に直すと、コマンドの置き場所をシステムのパスに数え、引数の rm にも当たる
    for mode in (WW, DFA):
        assert review_command(command, mode, tmp_path).kind == "allow", mode


@pytest.mark.usefixtures("on_posix")
def test_posix_kind_of_a_command_written_with_a_path_is_unknown() -> None:
    assert command_kind("/usr/bin/sed -i s/a/b/ f") is CommandKind.UNKNOWN
    assert command_kind("/bin/rm x") is CommandKind.UNKNOWN
    assert command_kind("rm x") is CommandKind.DESTROY


@pytest.mark.usefixtures("on_windows")
def test_windows_matches_the_leading_word_by_name(tmp_path: Path) -> None:
    for command in ("RM.exe -r -f build", "/usr/bin/rm.exe -r -f build", "SHRED.EXE secret"):
        for mode in (WW, DFA):
            assert review_command(command, mode, tmp_path).kind == "warn", (command, mode)
    assert review_command("SED.exe -i s/a/b/ f", RO, tmp_path).kind == "block"
    assert command_kind("C:/Tools/RM.EXE x") is CommandKind.DESTROY
    assert command_kind("/usr/bin/SED.exe -i s/a/b/ f") is CommandKind.MODIFY
    assert command_kind("REG.exe add x") is CommandKind.ADMIN


@pytest.mark.usefixtures("on_windows")
def test_windows_names_reach_the_other_checks() -> None:
    assert benign_exit("GREP.EXE foo a.txt", 1)
    assert benign_exit("'C:\\Git\\usr\\bin\\grep.exe' foo a.txt", 1)
    assert _runs_tests("PYTEST.EXE -q")
    assert remember_blocker("bash", {"command": "RM.EXE -f a.txt"}) is not None
    assert remember_blocker("bash", {"command": "timeout 5 SHRED.exe x"}) is not None


@pytest.mark.usefixtures("on_posix")
def test_posix_names_of_the_other_checks_are_unchanged() -> None:
    assert benign_exit("/usr/bin/grep foo a.txt", 1)
    assert not benign_exit("GREP.EXE foo a.txt", 1)
    assert remember_blocker("bash", {"command": "RM.EXE -f a.txt"}) is None


# ── システムのパス ──


@pytest.mark.usefixtures("on_windows")
@pytest.mark.parametrize(
    "command",
    [
        "cp a.txt /c/Windows/System32/",
        "cp a.txt 'C:\\Windows\\System32\\x'",
        "cp a.txt C:/ProgramData/x",
        "mv a '/c/Program Files/app/'",
        "cp a $SYSTEMROOT/x",
        'cp a "${SYSTEMROOT}/System32/x"',
        'cp a "${WinDir}/x"',
        'mv a "${ProgramFiles}/app/"',
        'cp a "${PROGRAMDATA:-C:/tmp}/x"',
        "CP.exe a.txt /C/WINDOWS/x",
    ],
)
def test_writes_to_windows_system_paths_go_to_the_card(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    for var, value in (
        ("SystemRoot", "C:\\Windows"),
        ("ProgramFiles", "C:\\Program Files"),
        ("ProgramData", "C:\\ProgramData"),
    ):
        monkeypatch.setenv(var, value)
    verdict = review_command(command, WW, tmp_path)
    assert verdict.kind == "warn" and "system path" in verdict.message


@pytest.mark.usefixtures("on_windows")
def test_reading_windows_system_paths_runs(tmp_path: Path) -> None:
    assert review_command("ls /c/Windows/System32", WW, tmp_path).kind == "allow"


@windows_only
@pytest.mark.parametrize(
    "command",
    [
        "echo x > /c/Windows/System32/x",
        'echo x >> "C:/ProgramData/x"',
        'echo x > "$SYSTEMROOT/x"',
        'echo x > "${SYSTEMROOT}/x"',
    ],
)
def test_a_redirect_to_a_windows_system_path_is_refused_before_it_runs(
    tmp_path: Path, command: str
) -> None:
    # 書き込み先が作業場所の外のリダイレクトは、どのモードでも、コマンドの種類に関係なく動かさない
    for mode in (WW, DFA):
        with pytest.raises(PathEscapeError):
            validate_bash(command, WorkspaceJail(tmp_path), mode=mode, workspace=tmp_path)


@pytest.mark.usefixtures("on_posix")
def test_posix_system_paths_are_unchanged(tmp_path: Path) -> None:
    assert review_command("cp a.txt /c/Windows/x", WW, tmp_path).kind == "allow"
    assert review_command("cp a.txt /etc/x", WW, tmp_path).kind == "warn"
