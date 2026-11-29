"""守りの検査が、cd の効く範囲（サブシェル・置き換え・eval・包み）をシェルと同じにたどる。"""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path

import pytest

from satsumaestro.security import deletion_guard, state_write_guard
from satsumaestro.security.command_words import commands, scopes, tokenize

_ACTS: dict[str, tuple[str, Callable[[str, Path], str | None]]] = {
    "deletion": ("rm -rf .satsuma", deletion_guard.check_bash),
    "state write": ("echo x > .satsuma/policy.md", state_write_guard.check_bash),
}


@pytest.fixture
def ws(tmp_path: Path) -> Path:
    work = tmp_path / "work"
    (work / ".satsuma").mkdir(parents=True)
    (work / ".satsuma" / "policy.md").write_text("rules\n")
    (work / "sub").mkdir()
    return work


def _check(guard: str, template: str, ws: Path) -> str | None:
    act, check = _ACTS[guard]
    return check(template.format(act=act, ws=ws), ws)


@pytest.mark.parametrize("guard", list(_ACTS))
@pytest.mark.parametrize(
    "template",
    [
        "(cd /tmp); {act}",
        "(cd /tmp) && {act}",
        "( (cd /tmp); {act} )",
        'echo "$(cd /tmp)"; {act}',
        "echo `cd /tmp`; {act}",
        "cat <(cd /tmp); {act}",
        "cd /tmp; eval 'cd {ws}'; {act}",
        "cd sub; eval 'cd ..'; {act}",
        "( eval 'cd /tmp' ); {act}",
        "env cd /tmp; {act}",
        "nice cd /tmp; {act}",
        "sudo cd /tmp; {act}",
        "/usr/bin/cd /tmp; {act}",
        "timeout 5 eval 'cd /tmp'; {act}",
        "sh -c 'cd /tmp'; {act}",
        "cat <<EOF; cd /tmp\n$({act})\nEOF",
        "f() {{ cd /tmp; }}; {act}",
        "f () {{ cd /tmp; }}\n{act}",
        "f()\n{{ cd /tmp; }}\n{act}",
        "function f {{ cd /tmp; }}; {act}",
        "function f() {{ cd /tmp; }}; {act}",
        "f() if true; then cd /tmp; fi; {act}",
        "f() for x in a; do cd /tmp; done; {act}",
        "f() case x in x) cd /tmp;; esac; {act}",
        "f() {{ g() {{ cd /tmp; }}; {{ cd /tmp; }}; }}; {act}",
    ],
)
def test_commands_after_a_cd_that_does_not_move_this_shell_are_checked_here(
    ws: Path, guard: str, template: str
) -> None:
    assert _check(guard, template, ws) is not None


@pytest.mark.parametrize("guard", list(_ACTS))
@pytest.mark.parametrize(
    "template",
    [
        "cd /tmp && {act}",
        "(cd /tmp && {act})",
        'echo "$(cd /tmp && {act})"',
        "cd /tmp; ({act})",
        "(cd /tmp; ({act}))",
        "{{ cd /tmp; }}; {act}",
        "command cd /tmp; {act}",
        "builtin cd /tmp; {act}",
        "time cd /tmp; {act}",
        "X=1 cd /tmp; {act}",
        "eval 'cd /tmp'; {act}",
        "command eval 'cd /tmp'; {act}",
        "eval \"eval 'cd /tmp'\"; {act}",
        "case x in x) cd /tmp;; esac; {act}",
        "cd /tmp; cat <<EOF\n$({act})\nEOF",
    ],
)
def test_commands_after_a_cd_that_moves_this_shell_are_checked_there(
    ws: Path, guard: str, template: str
) -> None:
    assert _check(guard, template, ws) is None


@pytest.mark.parametrize(
    ("command", "check"),
    [
        ("f() { cd sub; rm -rf ../.satsuma; }", deletion_guard.check_bash),
        ("f() { cd sub; echo x > ../.satsuma/policy.md; }", state_write_guard.check_bash),
        ("function f { cd sub && rm -rf ../.satsuma; }", deletion_guard.check_bash),
    ],
)
def test_a_cd_inside_a_function_body_moves_the_commands_after_it_in_the_body(
    ws: Path, command: str, check: Callable[[str, Path], str | None]
) -> None:
    assert check(command, ws) is not None


def test_a_cd_inside_a_case_branch_of_a_subshell_stays_in_the_subshell(ws: Path) -> None:
    command = "(cd sub; case x in x) ;; esac; rm -rf ../.satsuma)"
    assert deletion_guard.check_bash(command, ws) is not None
    assert deletion_guard.check_bash(command + "; rm -rf ../.satsuma", ws) is not None


def test_each_command_knows_the_environment_it_runs_in() -> None:
    tokens = tokenize('(cd /a; echo "$(cd /b)"); cd /c')
    assert tokens is not None
    found = commands(tokens)
    words = [["cd", "/a"], ["cd", "/b"], ["echo", "$(cd /b)"], ["cd", "/c"]]
    assert [c.words for c in found] == words
    subshell, substitution, echo, last = (c.scope for c in found)
    assert subshell is not None and subshell.outer is None
    assert substitution is not None and substitution.outer is subshell
    assert echo is subshell
    assert last is None


def test_a_function_body_has_its_own_environment_and_the_name_is_not_a_command() -> None:
    tokens = tokenize("f() { cd /a; }; function g { b; }; a=(); c")
    assert tokens is not None
    found = commands(tokens)
    assert [c.words for c in found] == [["cd", "/a"], ["b"], ["a="], ["c"]]
    first, second, assignment, last = (c.scope for c in found)
    assert first is not None and first.outer is None
    assert second is not None and second.outer is None and second is not first
    assert assignment is None and last is None


def test_tokens_in_a_function_body_know_its_environment() -> None:
    tokens = tokenize("f() { a; }; b")
    assert tokens is not None
    marks = scopes(tokens)
    texts = [t.text for t in tokens]
    assert texts == ["f", "(", ")", "{", "a", ";", "}", ";", "b"]
    assert marks[3] is not None and marks[3] is marks[4] is marks[5]
    assert all(marks[i] is None for i in (0, 1, 2, 6, 7, 8))


def test_substitutions_in_a_heredoc_run_before_the_command_that_reads_it() -> None:
    tokens = tokenize("cat <<EOF; cd /tmp\n$(rm x)\nEOF")
    assert tokens is not None
    assert [c.words for c in commands(tokens)] == [["rm", "x"], ["cat"], ["cd", "/tmp"]]


def test_each_token_knows_the_environment_it_runs_in() -> None:
    tokens = tokenize("(a) b; case x in y) c;; esac")
    assert tokens is not None
    marks = scopes(tokens)
    assert len(marks) == len(tokens)
    assert marks[0] is not None and marks[0] is marks[1]
    assert all(mark is None for mark in marks[2:])


def test_deeply_nested_subshells_are_read_quickly(ws: Path) -> None:
    depth = 20000
    command = "(" * depth + "cd /tmp" + ")" * depth + "; rm -rf .satsuma"
    started = time.monotonic()
    assert deletion_guard.check_bash(command, ws) is not None
    assert time.monotonic() - started < 5
