"""守りは macOS の arch を、後ろに書いたコマンドを動かす包みとして読む。"""

from __future__ import annotations

from pathlib import Path

import pytest

from satsumaestro.security import (
    deletion_guard,
    remember_guard,
    self_invocation_guard,
    state_write_guard,
)
from satsumaestro.security.bash_pipeline import review_command
from satsumaestro.security.enforcer import PermissionMode
from satsumaestro.security.remember_guard import remember_blocker


@pytest.fixture
def ws(tmp_path: Path) -> Path:
    root = tmp_path / "ws"
    root.mkdir()
    return root


@pytest.mark.parametrize(
    "command",
    [
        "arch -arm64 rm -rf ..",
        "arch rm -rf ~",
        "arch -32 -64 rm -rf /",
        "arch -arch arm64 rm -rf ..",
        "arch -d HOME rm -rf ..",
        "arch -e A=1 rm -rf ..",
        "arch -arm64e rm -rf ..",
        "arch -c rm -rf ..",
        "arch -x86_64 -arch arm64 -c -d HOME -e A=1 rm -rf ..",
        "arch -arm64 sh -c 'rm -rf ..'",
        "ls && arch -arm64 rm -rf ..",
    ],
)
def test_the_deletion_guard_reads_the_command_arch_runs(ws: Path, command: str) -> None:
    assert deletion_guard.check_bash(command, ws) is not None


@pytest.mark.parametrize("command", ["arch", "arch -arm64 rm -rf build", "arch -arch rm ls"])
def test_the_deletion_guard_still_passes_what_it_passed(ws: Path, command: str) -> None:
    assert deletion_guard.check_bash(command, ws) is None


def test_arch_reads_an_option_with_two_dashes_as_one_with_one() -> None:
    words = ["-arm64", "--d", "rm", "--arch", "arm64", "--e", "A=1", "-d=x", "--c", "ls", "-d", "y"]
    assert deletion_guard.arch_command_start(words) == 9
    assert deletion_guard.arch_command_start(["--", "ls"]) == 0


@pytest.mark.parametrize(
    "command",
    [
        "arch --d ls rm -rf ..",
        "arch --arch arm64 rm -rf ..",
        "arch -arm64 --e A=1 --d ls rm -rf ..",
        "arch --d=ls rm -rf ..",
    ],
)
def test_the_deletion_guard_skips_the_value_of_a_two_dash_option(ws: Path, command: str) -> None:
    assert deletion_guard.check_bash(command, ws) is not None


@pytest.mark.parametrize("command", ["arch --d rm ls", "arch --arch rm ls"])
def test_the_value_of_a_two_dash_option_is_not_the_command(ws: Path, command: str) -> None:
    assert deletion_guard.check_bash(command, ws) is None


@pytest.mark.parametrize(
    "command",
    [
        "arch -arm64 sh -c 'cp f .satsuma/policy.md'",
        "arch -arch arm64 sh -c 'rm -r .satsuma'",
        "arch --d ls sh -c 'cp f .satsuma/policy.md'",
    ],
)
def test_the_state_guard_reads_the_command_arch_runs(ws: Path, command: str) -> None:
    assert state_write_guard.check_bash(command, ws) is not None


@pytest.mark.parametrize(
    "command",
    [
        "arch -arm64 satsumaestro repl",
        "arch -c stro",
        "arch -arch arm64 python3 -m satsumaestro repl",
        "arch -e A=1 -d B satsuma prompt hi",
        "arch --d ls stro repl",
        "arch --arch arm64 satsumaestro repl",
    ],
)
def test_the_self_invocation_guard_reads_the_command_arch_runs(command: str) -> None:
    assert self_invocation_guard.check_bash(command) is not None


@pytest.mark.parametrize("command", ["arch", "arch -arm64 python3 -V", "arch --d stro ls"])
def test_the_self_invocation_guard_passes_other_commands(command: str) -> None:
    assert self_invocation_guard.check_bash(command) is None


@pytest.mark.parametrize(
    "command",
    [
        "arch -arm64 touch x",
        "arch -arch arm64 touch x",
        "arch -e A=1 cp a b",
        "arch -d sh touch made.txt",
        "arch --d sh touch made.txt",
        "arch -arm64 -e A=1 --e B=2 -d bash cp a b",
        "arch -arm64 arch -x86_64 touch x",
        "arch -arm64 env touch x",
        "arch -arm64 sh -c 'ls; touch x'",
    ],
)
def test_read_only_mode_stops_a_write_that_arch_runs(ws: Path, command: str) -> None:
    assert review_command(command, PermissionMode.READ_ONLY, ws).kind == "block"


@pytest.mark.parametrize(
    "command",
    [
        "arch",
        "arch -arm64",
        "arch -d",
        "arch -arm64 ls",
        "arch -d sh ls",
        "arch -d touch ls",
        "arch -d x git status",
    ],
)
def test_read_only_mode_passes_a_read_that_arch_runs(ws: Path, command: str) -> None:
    assert review_command(command, PermissionMode.READ_ONLY, ws).kind == "allow"


@pytest.mark.parametrize(
    "command",
    [
        "arch -arm64 ls touch",
        "arch -d x ls rm",
        "arch --d touch ls touch",
        "arch -arm64 arch -x86_64 ls touch",
    ],
)
def test_read_only_mode_reads_the_words_after_the_command_as_its_arguments(
    ws: Path, command: str
) -> None:
    assert review_command(command, PermissionMode.READ_ONLY, ws).kind == "allow"


@pytest.mark.parametrize(
    ("command", "blocker"),
    [
        ("arch -arm64 sudo ls", "privilege"),
        ("arch -arm64 git push --force", "git:push"),
        ("arch -arch arm64 git reset --hard", "git:reset"),
        ("arch -arm64 shred f", "destructive"),
        ("arch -arm64 make", None),
        ("arch -d x rm -rf y", "deletion"),
        ("arch --arch arm64 rm -rf y", "deletion"),
        ("arch -arm64 arch -x86_64 rm -rf y", "deletion"),
        ("arch -arm64 env rm -rf y", "deletion"),
        ("arch -- rm -rf y", "deletion"),
        ("arch", None),
        ("arch -d", None),
    ],
)
def test_always_allow_looks_inside_arch(command: str, blocker: str | None) -> None:
    assert remember_blocker("bash", {"command": command}) == blocker


@pytest.mark.parametrize(
    "command",
    ["arch -d rm ls", "arch --d rm ls", "arch -d sudo ls", "arch -arm64 ls rm x"],
)
def test_always_allow_reads_only_the_command_arch_runs(command: str) -> None:
    assert remember_blocker("bash", {"command": command}) is None


def test_always_allow_reads_repeated_arch_words_once_each(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = 0
    blocker = remember_guard._simple_blocker

    def counted(name: str, args: list[str]) -> str | None:
        nonlocal calls
        calls += 1
        return blocker(name, args)

    monkeypatch.setattr(remember_guard, "_simple_blocker", counted)
    assert remember_blocker("bash", {"command": "arch " * 16 + "ls"}) is None
    assert calls <= 17
