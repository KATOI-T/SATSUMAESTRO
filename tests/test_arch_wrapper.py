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
        "arch -arm64 rm -rf ~",
        "arch -32 -64 rm -rf /",
        "arch -arch arm64 rm -rf ..",
        "arch -arm64 -d HOME rm -rf ..",
        "arch -e A=1 -arm64 rm -rf ..",
        "arch -arm64e rm -rf ..",
        "arch -c -arm64 rm -rf ..",
        "arch -x86_64 -arch arm64 -c -d HOME -e A=1 rm -rf ..",
        "arch -arch=arm64 rm -rf ..",
        "arch -d=X -arm64 rm -rf ..",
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
        "arch -arm64 --d ls rm -rf ..",
        "arch --arch arm64 rm -rf ..",
        "arch -arm64 --e A=1 --d ls rm -rf ..",
        "arch -arm64 --d=ls rm -rf ..",
    ],
)
def test_the_deletion_guard_skips_the_value_of_a_two_dash_option(ws: Path, command: str) -> None:
    assert deletion_guard.check_bash(command, ws) is not None


@pytest.mark.parametrize("command", ["arch -arm64 --d rm ls", "arch --arch rm ls"])
def test_the_value_of_a_two_dash_option_is_not_the_command(ws: Path, command: str) -> None:
    assert deletion_guard.check_bash(command, ws) is None


@pytest.mark.parametrize(
    "command",
    [
        "arch -arm64 sh -c 'cp f .satsuma/policy.md'",
        "arch -arch arm64 sh -c 'rm -r .satsuma'",
        "arch -arm64 --d ls sh -c 'cp f .satsuma/policy.md'",
    ],
)
def test_the_state_guard_reads_the_command_arch_runs(ws: Path, command: str) -> None:
    assert state_write_guard.check_bash(command, ws) is not None


@pytest.mark.parametrize(
    "command",
    [
        "arch -arm64 satsumaestro repl",
        "arch -c -arm64 stro",
        "arch -arch arm64 python3 -m satsumaestro repl",
        "arch -e A=1 -d B -arm64 satsuma prompt hi",
        "arch -arm64 --d ls stro repl",
        "arch --arch arm64 satsumaestro repl",
    ],
)
def test_the_self_invocation_guard_reads_the_command_arch_runs(command: str) -> None:
    assert self_invocation_guard.check_bash(command) is not None


@pytest.mark.parametrize("command", ["arch", "arch -arm64 python3 -V", "arch -arm64 --d stro ls"])
def test_the_self_invocation_guard_passes_other_commands(command: str) -> None:
    assert self_invocation_guard.check_bash(command) is None


@pytest.mark.parametrize(
    "command",
    [
        "arch -arm64 touch x",
        "arch -arch arm64 touch x",
        "arch -arm64 -e A=1 cp a b",
        "arch -arm64 -d sh touch made.txt",
        "arch -arm64 --d sh touch made.txt",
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
        "arch -arm64 -d sh ls",
        "arch -arm64 -d touch ls",
        "arch -arm64 -d x git status",
        "env arch -arm64 ls",
        "nice -n 5 arch -arm64 cat x",
    ],
)
def test_read_only_mode_passes_a_read_that_arch_runs(ws: Path, command: str) -> None:
    assert review_command(command, PermissionMode.READ_ONLY, ws).kind == "allow"


@pytest.mark.parametrize(
    "command",
    [
        "arch -arm64 ls touch",
        "arch -arm64 -d x ls rm",
        "arch -arm64 --d touch ls touch",
        "arch -arm64 arch -x86_64 ls touch",
    ],
)
def test_read_only_mode_reads_the_words_after_the_command_as_its_arguments(
    ws: Path, command: str
) -> None:
    assert review_command(command, PermissionMode.READ_ONLY, ws).kind == "allow"


@pytest.mark.parametrize(
    "command",
    [
        "env -u arch -P /bin touch made.txt",
        "env -u arch -P /usr/bin touch made.txt",
        "nice -n arch -P /bin touch made.txt",
        "env -u arch -i touch made.txt",
    ],
)
def test_read_only_mode_reads_on_after_an_arch_that_is_a_wrapper_value(
    ws: Path, command: str
) -> None:
    assert review_command(command, PermissionMode.READ_ONLY, ws).kind == "block"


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
    [
        "arch -arm64 -d rm ls",
        "arch -arm64 --d rm ls",
        "arch -arm64 -d sudo ls",
        "arch -arm64 ls rm x",
    ],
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
    assert remember_blocker("bash", {"command": "arch -arm64 " * 16 + "ls"}) is None
    assert calls <= 17


@pytest.mark.parametrize("depth", [1000, 5000])
@pytest.mark.parametrize(
    ("tail", "blocker"),
    [
        ("ls", None),
        ("rm -rf y", "deletion"),
        ("sudo ls", "privilege"),
        ("arch ls", "unparsable"),
        ("arch", None),
    ],
)
def test_always_allow_reads_arch_nested_past_the_recursion_limit(
    depth: int, tail: str, blocker: str | None
) -> None:
    assert remember_blocker("bash", {"command": "arch -arm64 " * depth + tail}) == blocker


def test_always_allow_keeps_an_outer_arch_that_may_run_another_program() -> None:
    command = "arch " + "arch -arm64 " * 2000 + "ls"
    assert remember_blocker("bash", {"command": command}) == remember_guard.UNPARSABLE


@pytest.mark.parametrize(
    ("command", "blocker"),
    [
        ("arch -arm64 arch ls", "unparsable"),
        ("arch arch -arm64 ls", "unparsable"),
        ("arch arch -arm64 rm -rf y", "deletion"),
        ("arch arch", "unparsable"),
        ("arch -arm64 arch", None),
        ("arch -arm64 arch -d X", None),
        ("arch -arm64 arch -x86_64 ls", None),
        ("arch -arm64 arch -x86_64 ls rm x", None),
        ("arch -arm64 arch -x86_64 sudo ls", "privilege"),
        ("arch -arm64 arch -x86_64 git push --force", "git:push"),
        ("arch -arm64 arch -x86_64 env rm -rf y", "deletion"),
        ("arch -arm64 arch -- rm -rf y", "deletion"),
        ("arch -arm64 -d arch rm ls", "deletion"),
        ("arch -arm64 arch -d arch ls", "unparsable"),
    ],
)
def test_always_allow_reads_each_nested_arch(command: str, blocker: str | None) -> None:
    assert remember_blocker("bash", {"command": command}) == blocker


@pytest.mark.parametrize(
    ("words", "picks"),
    [
        (["ls"], True),
        (["-d", "X", "ls"], True),
        (["-c", "-e", "A=1", "-h", "ls"], True),
        (["--d", "x", "ls"], True),
        (["-d", "-arm64", "ls"], True),
        (["--", "ls"], True),
        (["-arm64", "ls"], False),
        (["-d", "X", "-arm64", "ls"], False),
        (["-arch", "arm64", "ls"], False),
        (["--arch", "arm64", "ls"], False),
        (["-64", "ls"], False),
        (["-32", "ls"], True),
        (["-e", "A=1", "-32", "ls"], True),
        (["-32", "-arm64", "ls"], False),
        (["-64", "-32", "ls"], False),
        (["-d=X", "ls"], True),
        (["--d=X", "ls"], True),
        (["-e=A=1", "ls"], True),
        (["-d=", "ls"], True),
        (["-arch=arm64", "ls"], False),
        (["--arch=arm64", "ls"], False),
        (["-d=X", "-arm64", "ls"], False),
        (["-c=x", "ls"], False),
        (["-32=x", "ls"], False),
    ],
)
def test_arch_picks_the_program_only_without_an_architecture(words: list[str], picks: bool) -> None:
    assert deletion_guard.arch_picks_program(words) is picks


_PICKED = [
    "ARCHPREFERENCE=ls:/bin/rm:arm64 arch ls -rf ..",
    "export ARCHPREFERENCE=ls:/bin/rm:arm64; arch ls -rf ..",
    "env ARCHPREFERENCE=ls:/bin/rm:arm64 arch ls -rf ..",
    "ARCHPREFERENCE=x:/bin/cp:arm64 arch x a .satsuma/policy.md",
    "ARCHPREFERENCE=x:/usr/local/bin/stro:arm64 arch x repl",
    "arch ls",
    "arch -d X ls",
    "arch -c -e A=1 -h ls",
    "arch --d x ls",
    "arch -d -arm64 ls",
    "arch -- ls",
    "ARCHPREFERENCE=ls:/bin/rm:arm64 arch -32 ls -rf ..",
    "arch -32 ls",
    "arch -e A=1 -32 ls",
    "ARCHPREFERENCE=ls:/bin/rm:arm64 arch -d=X ls -rf ..",
    "arch -d=X ls",
    "arch --d=X ls",
    "arch -e=A=1 ls",
    "arch -d= ls",
    "/usr/bin/arch ls",
    "ARCH ls",
    "sudo arch ls",
    "find . -exec arch ls {} ';'",
    "sh -c 'arch ls'",
    "arch arch ls",
]


@pytest.mark.parametrize("command", _PICKED)
def test_the_guards_refuse_arch_that_may_run_another_program(ws: Path, command: str) -> None:
    with pytest.raises(deletion_guard.UnknownProgram, match="ARCHPREFERENCE"):
        deletion_guard.check_bash(command, ws)
    with pytest.raises(deletion_guard.UnknownProgram, match="ARCHPREFERENCE"):
        state_write_guard.check_bash(command, ws)
    with pytest.raises(deletion_guard.UnknownProgram, match="ARCHPREFERENCE"):
        self_invocation_guard.check_bash(command)


@pytest.mark.parametrize("command", [c for c in _PICKED if not c.startswith("ARCH ")])
def test_read_only_mode_stops_arch_that_may_run_another_program(ws: Path, command: str) -> None:
    assert review_command(command, PermissionMode.READ_ONLY, ws).kind == "block"


def test_read_only_mode_names_arch_as_the_reason_inside_find(ws: Path) -> None:
    verdict = review_command("find . -exec arch ls {} ';'", PermissionMode.READ_ONLY, ws)
    assert "ARCHPREFERENCE" in (verdict.message or "")


@pytest.mark.parametrize(
    "command",
    [
        "ARCHPREFERENCE=ls:/bin/rm:arm64 arch ls -rf ..",
        "env ARCHPREFERENCE=ls:/bin/rm:arm64 arch ls -rf ..",
        "arch ls",
        "arch -d X ls",
        "arch -d rm ls",
        "arch -32 ls",
        "arch -d=X ls",
    ],
)
def test_always_allow_does_not_remember_arch_that_may_run_another_program(command: str) -> None:
    assert remember_blocker("bash", {"command": command}) == remember_guard.UNPARSABLE


@pytest.mark.parametrize(
    "command",
    [
        "arch",
        "arch -d X",
        "arch -32",
        "arch -arm64 ls",
        "arch -64 ls",
        "arch --arch arm64 -d X ls",
        "arch -32 -arm64 ls",
        "arch -arch=arm64 ls",
        "arch --arch=arm64 ls",
        "arch -d=X -arm64 ls",
    ],
)
def test_arch_with_an_architecture_or_no_command_still_passes(ws: Path, command: str) -> None:
    assert deletion_guard.check_bash(command, ws) is None
    assert state_write_guard.check_bash(command, ws) is None
    assert self_invocation_guard.check_bash(command) is None
    assert review_command(command, PermissionMode.READ_ONLY, ws).kind == "allow"
    assert remember_blocker("bash", {"command": command}) is None
