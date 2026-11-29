"""守りの検査が、同じコマンドの中で定義した関数を呼んだ所で、その本体を読み直す。"""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path

import pytest

from satsumaestro.security import deletion_guard, state_write_guard
from satsumaestro.security.command_words import CommandTooComplex, commands, tokenize

_Check = Callable[[str, Path], str | None]


@pytest.fixture
def ws(tmp_path: Path) -> Path:
    work = tmp_path / "work"
    (work / ".satsuma").mkdir(parents=True)
    (work / ".satsuma" / "policy.md").write_text("rules\n")
    (work / "sub").mkdir()
    return work


@pytest.mark.parametrize(
    ("command", "check"),
    [
        ("f() { rm -rf ../.satsuma; }; cd sub; f", deletion_guard.check_bash),
        ("f() { echo x > ../.satsuma/policy.md; }; cd sub; f", state_write_guard.check_bash),
        ("function f { rm -rf ../.satsuma; }; cd sub && f", deletion_guard.check_bash),
        ("f() ( rm -rf ../.satsuma ); cd sub; f", deletion_guard.check_bash),
        ("g() { rm -rf ../.satsuma; }; f() { cd sub; g; }; f", deletion_guard.check_bash),
        (
            "g() { echo x > ../.satsuma/policy.md; }; f() { cd sub; g; }; f",
            state_write_guard.check_bash,
        ),
        ("f() { rm -rf ../.satsuma; }; cd sub; X=1 time f", deletion_guard.check_bash),
        ("f() { rm -rf ../.satsuma; }; cd sub; eval f", deletion_guard.check_bash),
        ("f() { rm -rf ../.satsuma; }; cd sub; echo `f`", deletion_guard.check_bash),
        ("f() { cd sub; }; f; rm -rf ../.satsuma", deletion_guard.check_bash),
        ("f() { cd sub; }; f; echo x > ../.satsuma/policy.md", state_write_guard.check_bash),
        ("f() { eval 'cd sub'; }; f; rm -rf ../.satsuma", deletion_guard.check_bash),
        ("cd() { :; }; cd /tmp; rm -rf .satsuma", deletion_guard.check_bash),
        ("cd() { :; }; cd /tmp; echo x > .satsuma/policy.md", state_write_guard.check_bash),
    ],
)
def test_a_called_function_is_checked_where_it_is_called(
    ws: Path, command: str, check: _Check
) -> None:
    assert check(command, ws) is not None


@pytest.mark.parametrize(
    "command",
    [
        "f() { rm -rf ../x; }; cd sub; f",
        "f() { rm -rf ../.satsuma; }; cd sub; command f",
        "f() { rm -rf ../.satsuma; }; cd sub; env f",
    ],
)
def test_commands_that_do_not_call_the_function_do_not_read_its_body(
    ws: Path, command: str
) -> None:
    assert deletion_guard.check_bash(command, ws) is None


def test_each_command_knows_the_functions_defined_before_it() -> None:
    tokens = tokenize("f() { a; }; f")
    assert tokens is not None
    inside, call = commands(tokens)
    assert inside.functions.bodies == {}
    assert [t.text for t in call.functions.bodies["f"]] == ["{", "a", ";", "}"]


@pytest.mark.parametrize("check", [deletion_guard.check_bash, state_write_guard.check_bash])
@pytest.mark.parametrize(
    "command",
    [
        "f() { f; }; f",
        "f() { g; }; g() { f; }; f",
        "f() { :; }; g0() { f; }; "
        + "".join(f"g{k}() {{ " + f"g{k - 1}; " * 30 + "}; " for k in range(1, 8))
        + "g7",
    ],
    ids=["recursion", "mutual recursion", "many calls"],
)
def test_calls_past_the_limits_are_refused_quickly(ws: Path, command: str, check: _Check) -> None:
    started = time.monotonic()
    with pytest.raises(CommandTooComplex):
        check(command, ws)
    assert time.monotonic() - started < 2
