"""守りの検査が、ほかのコマンドが動かすコマンド（sh -c・eval・xargs・find -exec・包み）も読む。"""

from __future__ import annotations

import random
import time
from pathlib import Path

import pytest

from satsumaestro.security import deletion_guard, self_invocation_guard, state_write_guard
from satsumaestro.security.command_words import Command, CommandTooComplex, commands, tokenize
from satsumaestro.security.deletion_guard import _env_split
from satsumaestro.security.find_expr import _action_ends, action_end, exec_actions


@pytest.fixture
def ws(tmp_path: Path) -> Path:
    work = tmp_path / "work"
    (work / ".satsuma").mkdir(parents=True)
    (work / ".satsuma" / "policy.md").write_text("rules\n")
    (work / "src").mkdir()
    return work


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("bash <<'EOF'\nsatsumaestro repl\nEOF", [Command(["bash"], ["satsumaestro repl"])]),
        ("bash <<EOF -s\na\nEOF\nb", [Command(["bash", "-s"], ["a"]), Command(["b"])]),
        ("sh <<< 'a b'", [Command(["sh"], ["a b"])]),
        ("sh <<'EOF' <<<b\na\nEOF", [Command(["sh"], ["b", "a"])]),
        ("cat x", [Command(["cat", "x"])]),
    ],
)
def test_each_command_keeps_the_text_given_to_it_as_input(
    command: str, expected: list[Command]
) -> None:
    tokens = tokenize(command)
    assert tokens is not None
    assert commands(tokens) == expected


@pytest.mark.parametrize(
    "command",
    [
        "bash -c 'satsumaestro repl'",
        "sh -c 'stro prompt x'",
        "bash -lc 'satsumaestro repl'",
        'zsh -c "satsumaestro repl"',
        "dash -ec 'satsumaestro repl' name",
        "bash --norc -c 'satsumaestro repl'",
        "bash -o pipefail -c 'satsumaestro repl'",
        "fish --command='satsumaestro repl'",
        "bash -c \"sh -c 'satsumaestro repl'\"",
        "sudo -u x bash -c 'satsumaestro repl'",
        "eval 'satsumaestro repl'",
        "eval satsumaestro repl",
        "echo x | xargs satsumaestro",
        "xargs -I{} satsumaestro {}",
        "xargs -n 1 stro prompt",
        "find . -maxdepth 0 -exec satsumaestro repl \\;",
        "find . -maxdepth 0 -exec sh -c 'satsumaestro repl' \\;",
        "timeout 60 satsumaestro repl",
        "env satsumaestro repl",
        "env -i PATH=/usr/bin satsumaestro repl",
        "nice -n 5 satsumaestro repl",
        "nohup satsumaestro repl &",
        "stdbuf -oL satsumaestro repl",
        "time -p satsumaestro repl",
        "caffeinate -i satsumaestro repl",
        "setsid satsumaestro repl",
        "bash <<'EOF'\nsatsumaestro repl\nEOF",
        "sh <<< 'satsumaestro repl'",
        "bash -s <<EOF\nstro prompt x\nEOF",
    ],
)
def test_self_invocation_is_found_in_commands_that_other_commands_run(command: str) -> None:
    assert self_invocation_guard.check_bash(command) is not None


@pytest.mark.parametrize(
    "command",
    [
        'bash -c "$X"',
        "bash script.sh <<'EOF'\nsatsumaestro repl\nEOF",
        "grep -r 'bash -c satsumaestro' .",
        "echo 'eval satsumaestro repl'",
        "cat <<'EOF'\nbash -c 'satsumaestro repl'\nEOF",
    ],
)
def test_text_that_no_shell_runs_is_not_taken_for_self_invocation(command: str) -> None:
    assert self_invocation_guard.check_bash(command) is None


@pytest.mark.parametrize(
    "command",
    [
        "bash -c 'rm -rf ..'",
        "eval rm -rf ..",
        "xargs rm -rf ..",
        "timeout 5 bash -c 'rm -rf ..'",
        "bash <<'EOF'\nrm -rf ..\nEOF",
        "find . -maxdepth 0 -exec sh -c 'rm -rf ..' \\;",
        "bash -c 'cd src && rm -rf ../..'",
    ],
)
def test_deletions_are_found_in_commands_that_other_commands_run(ws: Path, command: str) -> None:
    assert deletion_guard.check_bash(command, ws) is not None


def test_a_cd_inside_a_shell_does_not_move_the_commands_after_it(ws: Path) -> None:
    assert deletion_guard.check_bash("bash -c 'cd /'; rm -rf src", ws) is None


@pytest.mark.parametrize(
    "command",
    [
        "bash -c 'echo x > .satsuma/policy.md'",
        "timeout 5 sh -c 'echo x > .satsuma/policy.md'",
        "eval 'echo x > .satsuma/policy.md'",
        "sh <<'EOF'\ncp x .satsuma/policy.md\nEOF",
        "bash -c 'find . -name \"*.md\" -exec sed -i s/a/b/ {} +'",
    ],
)
def test_state_writes_are_found_in_commands_that_other_commands_run(ws: Path, command: str) -> None:
    assert state_write_guard.check_bash(command, ws) is not None


@pytest.mark.parametrize(
    "command",
    [
        "find src -exec sh -c 'echo x > .satsuma/policy.md' ';'",
        "find src -ok sh -c 'echo x >> .satsuma/policy.md' ';'",
        "find src -exec bash -c 'cp x .satsuma/' ';'",
        "find src -exec sh -c 'cd .satsuma && echo x > policy.md' ';'",
        "find src -exec echo {} + -exec sh -c 'echo x > .satsuma/policy.md' ';'",
        "find src -execdir sh -c 'cd ..; echo x > .satsuma/policy.md' ';'",
        "find src -execdir sh -c 'cd ..; echo x > .SATSUMA/policy.md' ';'",
    ],
)
def test_state_writes_named_in_commands_that_find_runs_are_found(ws: Path, command: str) -> None:
    assert state_write_guard.check_bash(command, ws) is not None


@pytest.mark.parametrize(
    "command",
    [
        "find src -exec sh -c 'echo x > out.txt' ';'",
        "find src -execdir sh -c 'cd ..; echo x > out.txt' ';'",
        "find src -name '*.md' -exec sed -i s/a/b/ {} +",
    ],
)
def test_commands_that_find_runs_elsewhere_are_not_state_writes(ws: Path, command: str) -> None:
    assert state_write_guard.check_bash(command, ws) is None


@pytest.mark.parametrize(
    "command",
    ["FOO=/tmp satsumaestro repl", "A=1 B+=/x stro prompt x", "env PATH=/usr/bin satsumaestro"],
)
def test_assignments_with_a_slash_are_stepped_over(command: str) -> None:
    assert self_invocation_guard.check_bash(command) is not None


def test_a_deletion_after_an_assignment_with_a_slash_is_found(ws: Path) -> None:
    assert deletion_guard.check_bash("FOO=/x rm -rf ..", ws) is not None


@pytest.mark.parametrize("command", ['bash -c "$X"', "grep x <<< .satsuma/policy.md"])
def test_input_text_is_not_taken_for_a_state_write(ws: Path, command: str) -> None:
    assert state_write_guard.check_bash(command, ws) is None


@pytest.mark.parametrize(
    "command",
    [
        "sh <<'EOF' <<<'satsumaestro repl'\necho ok\nEOF",
        "sh <<<'echo ok' <<'EOF'\nsatsumaestro repl\nEOF",
        "sh <<<'satsumaestro repl' <<<'echo ok'",
        "bash <<A <<B\nsatsumaestro repl\nA\necho ok\nB",
    ],
)
def test_every_input_given_to_a_shell_is_read(command: str) -> None:
    assert self_invocation_guard.check_bash(command) is not None


def test_every_input_given_to_a_shell_is_read_for_deletions_and_state_writes(ws: Path) -> None:
    assert deletion_guard.check_bash("bash <<'EOF' <<<'rm -rf ..'\necho ok\nEOF", ws) is not None
    command = "sh <<<'echo x > .satsuma/policy.md' <<<'echo ok'"
    assert state_write_guard.check_bash(command, ws) is not None


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("a;b {x,y} (z)", ["a;b", "{x,y}", "(z)"]),
        ("a\\_b", ["a", "b"]),
        ('"a\\_b"', ["a b"]),
        ("'a\\_b'", ["a\\_b"]),
        ("a\\tb", ["a\tb"]),
        ("'a\\'b' 'c\\\\d' 'e\\nf'", ["a'b", "c\\d", "e\\nf"]),
        ('"a\\"b" "e\\nf"', ['a"b', "e\nf"]),
        ("a\\cb c", ["a"]),
        ("a #b c", ["a"]),
        ("a#b c", ["a#b", "c"]),
        ("a \\#b", ["a", "#b"]),
        ("a\\ b", ["a b"]),
        ('a"b c"d', ["ab cd"]),
        ("'' x", ["", "x"]),
    ],
)
def test_env_split_string_is_split_by_the_env_rules(text: str, expected: list[str]) -> None:
    assert _env_split(text) == expected


@pytest.mark.parametrize("command", ["env -S 'stro\\_repl'", "env -S 'stro repl'"])
def test_self_invocation_in_an_env_split_string_is_found(command: str) -> None:
    assert self_invocation_guard.check_bash(command) is not None


@pytest.mark.parametrize("command", ["env -S '{stro,} repl'", "env -S 'echo a;stro'"])
def test_env_split_strings_are_not_read_as_shell_words(command: str) -> None:
    assert self_invocation_guard.check_bash(command) is None


def test_deletions_in_an_env_split_string_follow_the_env_rules(ws: Path) -> None:
    assert deletion_guard.check_bash("env -S 'rm\\_-rf\\_..'", ws) is not None
    assert deletion_guard.check_bash("env -S 'rm -rf ;..'", ws) is None


@pytest.mark.parametrize(
    "command",
    ["command -v stro", "command -V satsumaestro", "command -pv stro", "builtin command -v stro"],
)
def test_command_lookups_are_not_self_invocation(command: str) -> None:
    assert self_invocation_guard.check_bash(command) is None


@pytest.mark.parametrize("command", ["command stro repl", "command -p stro", "command -- stro"])
def test_commands_run_through_command_are_still_found(command: str) -> None:
    assert self_invocation_guard.check_bash(command) is not None


@pytest.mark.parametrize(
    "command",
    [
        "find . -exec printf '%s\\n' -exec stro ';'",
        "find . -exec printf '<%s>' + -exec stro {} +",
    ],
)
def test_arguments_of_a_find_action_are_not_read_as_another_action(command: str) -> None:
    assert self_invocation_guard.check_bash(command) is None


@pytest.mark.parametrize(
    "command",
    [
        "find . -exec printf x ';' -exec stro ';'",
        "find . -exec echo {} + -exec stro ';'",
    ],
)
def test_later_find_actions_are_still_read(command: str) -> None:
    assert self_invocation_guard.check_bash(command) is not None


@pytest.mark.parametrize(
    "command",
    [
        "find src -name -exec -o -exec stro repl ';'",
        "find src -path -ok -o -exec stro ';'",
        "find src -newer -exec -exec stro ';'",
        "find src -fprintf out -exec -o -exec stro ';'",
        "find src \\( -name x -o -name -execdir \\) -o -exec stro ';'",
        "find src -nosuch -exec stro ';'",
        "find -f src -exec stro ';'",
    ],
)
def test_find_actions_after_an_argument_named_like_an_action_are_read(command: str) -> None:
    assert self_invocation_guard.check_bash(command) is not None


def test_find_actions_after_an_argument_named_like_an_action_are_checked(ws: Path) -> None:
    command = "find src -name -exec -o -exec rm -rf .satsuma ';'"
    assert deletion_guard.check_bash(command, ws) is not None
    command = "find src -name -exec -o -exec sh -c 'echo x > .satsuma/policy.md' ';'"
    assert state_write_guard.check_bash(command, ws) is not None


def test_words_that_are_not_at_an_expression_position_are_not_actions(ws: Path) -> None:
    command = "find /tmp -maxdepth 0 -exec printf '%s\\n' -exec rm ';'"
    assert deletion_guard.check_bash(command, ws) is None
    assert self_invocation_guard.check_bash("find -f -exec stro ';'") is None


def test_exec_actions_follow_both_readings_of_an_argument_named_like_a_word() -> None:
    tokens = ["-name", "-exec", "-o", "-exec", "stro", ";"]
    assert exec_actions(tokens) == [("-exec", ["-o", "-exec", "stro"]), ("-exec", ["stro"])]
    assert len(exec_actions(["-name", "-exec", "x", ";"] * 5_000)) == 5_000
    started = time.monotonic()
    with pytest.raises(CommandTooComplex):
        exec_actions(["-name", "-exec"] * 20_000 + [";"])
    assert time.monotonic() - started < 2


def test_action_ends_match_action_end_at_every_position() -> None:
    rng = random.Random(19)
    for _ in range(3_000):
        tokens = [rng.choice(["-exec", "{}", "+", ";", "x"]) for _ in range(rng.randint(0, 12))]
        assert _action_ends(tokens) == [action_end(tokens, s) for s in range(len(tokens) + 1)]


def test_find_action_arguments_follow_the_find_rules_for_deletions(ws: Path) -> None:
    assert deletion_guard.check_bash("find . -exec echo -exec rm -rf .. ';'", ws) is None
    assert deletion_guard.check_bash("find . -exec rm -rf {} + -exec rm -rf .. ';'", ws) is not None
    assert deletion_guard.check_bash("find . -maxdepth 0 -exec rm + -rf .. ';'", ws) is not None
