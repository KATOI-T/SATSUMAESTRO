"""守りの検査が、シェルが書き替えるコマンド名と、大小を畳むファイルシステムの名前を読む。"""

from __future__ import annotations

from pathlib import Path

import pytest

from satsumaestro.osdep import paths as paths_mod
from satsumaestro.osdep import shell as shell_mod
from satsumaestro.osdep.host import Host
from satsumaestro.security import deletion_guard, self_invocation_guard, state_write_guard
from satsumaestro.security.deletion_guard import simple_commands


@pytest.fixture
def ws(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("SATSUMA_CONFIG_HOME", str(tmp_path / "config"))
    work = tmp_path / "work"
    (work / ".satsuma").mkdir(parents=True)
    return work


@pytest.mark.parametrize(
    "command",
    [
        "X=stro; $X repl",
        '"$X" repl',
        "${x}ro repl",
        "${X/abc/stro} repl",
        '"$DIR/$CMD"',
        'uv run "$X"',
        'python -m "$M"',
        "$PY -m satsumaestro",
        "/opt/homebrew/bin/st?o repl",
        "/opt/homebrew/bin/sats*",
        "alias x='$Y'",
        'bash -c "$X"',
        'eval "$X"',
    ],
)
def test_a_command_name_the_shell_expands_is_refused(command: str) -> None:
    reason = self_invocation_guard.check_bash(command)
    assert reason is not None and "cannot tell which command" in reason


@pytest.mark.parametrize(
    "command",
    [
        "STRO repl",
        "Satsuma repl",
        "SatsumaEstro --version",
        "/opt/homebrew/bin/STRO",
        "PYTHON3 -m satsumaestro",
        "python -m SATSUMAESTRO",
        "UV run stro",
        "ENV stro",
        "NICE -n 5 stro",
        "COMMAND stro",
        "SH -c 'stro repl'",
        "BASH -c stro",
        "find . -exec STRO {} +",
        "alias x=stro\nx repl",
        "eval 'alias w=stro'\nw",
        "hash -p /opt/homebrew/bin/stro y; y repl",
        "hash -rp/x/STRO y",
        "hash -p /opt/homebrew/bin/st?o y",
    ],
)
def test_self_invocation_in_any_letter_case_alias_or_hash_is_refused(command: str) -> None:
    assert self_invocation_guard.check_bash(command) is not None


def test_a_name_in_capitals_is_shown_as_the_program_it_runs() -> None:
    reason = self_invocation_guard.check_bash("STRO repl")
    assert reason is not None and "stro repl cannot be started" in reason


@pytest.mark.parametrize(
    "command",
    [
        '"$DIR/tool" --help',
        "$HOME/bin/tool",
        "echo $X",
        "cat stro",
        "stro_x",
        "ls [abc]",
        "[ -f x ]",
        "python -m pytest",
        "PYTHON3 -m pytest",
        "alias ll='ls -l'",
        "hash -p /bin/ls l",
        "hash -r",
    ],
)
def test_ordinary_commands_still_run(command: str) -> None:
    assert self_invocation_guard.check_bash(command) is None


@pytest.mark.parametrize(
    "command",
    [
        "RM -rf .satsuma",
        "/bin/RM -rf .satsuma",
        "FIND .satsuma -delete",
        "find . -exec RM -rf {} +",
        "alias x='rm -rf .satsuma'",
        "alias x='rm -rf ../.satsuma'",
        "CD /tmp; rm -rf .satsuma",
    ],
)
def test_deletions_in_capitals_or_in_an_alias_are_refused(ws: Path, command: str) -> None:
    assert deletion_guard.check_bash(command, ws) is not None


@pytest.mark.parametrize(
    "command",
    [
        "CP a .satsuma/policy.md",
        "TEE .satsuma/policy.md < a",
        "alias x='cp a .satsuma/policy.md'",
        "CD /tmp; touch .satsuma/policy.md",
    ],
)
def test_state_writes_in_capitals_or_in_an_alias_are_refused(ws: Path, command: str) -> None:
    assert state_write_guard.check_bash(command, ws) is not None


@pytest.mark.parametrize("command", ["alias ll='ls -l'", "alias c='rm -rf build'", "RM -rf build"])
def test_ordinary_aliases_and_deletions_still_run(ws: Path, command: str) -> None:
    assert deletion_guard.check_bash(command, ws) is None
    assert state_write_guard.check_bash(command, ws) is None


def test_simple_commands_keep_the_letter_case(monkeypatch: pytest.MonkeyPatch) -> None:
    # POSIX のシェルは名前の大小を区別する（Windows が畳むのは test_windows_permissions で見る）
    for module in (shell_mod, paths_mod):
        monkeypatch.setattr(module, "current_host", lambda: Host("posix", "arm64"))
    assert simple_commands("LS -l; ENV rm x; sudo RM -rf b") == [
        (False, "LS", ["-l"]),
        (False, "ENV", ["rm", "x"]),
        (True, "RM", ["-rf", "b"]),
    ]
