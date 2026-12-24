"""The self-start check reads a glob in a command name the way the shell may expand it."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from satsumaestro.config.models import HookConfig, RuntimeConfig
from satsumaestro.engine.events import MessageStop, TextDelta, ToolUse
from satsumaestro.engine.runtime import ConversationRuntime
from satsumaestro.hooks.runner import HookRunner
from satsumaestro.prompt.builder import SystemPromptBuilder
from satsumaestro.security.allowlist import PermissionResolver
from satsumaestro.security.command_words import CommandTooComplex
from satsumaestro.security.enforcer import PermissionMode
from satsumaestro.security.policy import default_policy
from satsumaestro.security.self_invocation_guard import (
    PROHIBITED_SELF_INVOCATION_PREFIX,
    check_bash,
)
from satsumaestro.session.models import ToolResultBlock
from satsumaestro.session.store import JSONLSessionStore, new_session
from satsumaestro.tools import default_registry
from tests.fixtures.mock_provider import SequencedMockProvider

# Each word is a glob the shell expands to the name after it when a file of that name is here
NAMES = [
    ("satsumaestr[[:alpha:]]", "satsumaestro"),
    ("satsumaestr[[:lower:]]", "satsumaestro"),
    ("satsumaestr[^x]", "satsumaestro"),
    ("satsumaestr[[=o=]]", "satsumaestro"),
    ("satsumaestr[[.o.]]", "satsumaestro"),
    ('satsumaestr[o"]"]', "satsumaestro"),
    ("s[[:alpha:]]ro", "stro"),
    ("satsum[[:alpha:]]", "satsuma"),
]
# Each word may also name a python, so the check must not stop at that reading
OTHERS = [
    ("p[!y]*", "pdm"),
    ("[pu][vy]", "uv"),
    ("h[[:alpha:]]sh", "hash"),
]
# Each word names a wrapper, a shell or a builtin that runs a command written after it
READERS = [
    ("s[h]", "sh"),
    ("bas[h]", "bash"),
    ("e[n]v", "env"),
    ("ni[c]e", "nice"),
    ("tim[e]", "time"),
    ("comman[d]", "command"),
    ("e[x]ec", "exec"),
    ("ev[a]l", "eval"),
    ("x[a]rgs", "xargs"),
    ("f[i]nd", "find"),
]


@pytest.mark.parametrize(
    "command",
    [
        *(f"{word} repl" for word, _ in NAMES),
        "satsumaestr[^x] --version",
        "./satsumaestr[[:alpha:]] repl",
        "python -m satsumaestr[[:alpha:]] repl",
        "python3 -m satsumaestr[^x]",
        "python -m satsumaestr[.o] repl",
        "python -m satsumaestr[[.o.]] repl",
        "python -m sats*cli repl",
        "python -m satsumaestro?cli repl",
        "python -m [s]tro.x repl",
        "python -m [!p]*",
        "python -m *test",
        "uv run satsumaestr[[:alpha:]] repl",
        "uv run python -m satsumaestr[[:alpha:]] repl",
        "hash -p ./satsumaestr[[:alpha:]] x",
        "env satsumaestr[[:alpha:]] repl",
        "bash -c 'satsumaestr[[:alpha:]] repl'",
    ],
)
def test_a_bracket_in_the_name_is_refused(command: str) -> None:
    reason = check_bash(command)
    assert reason is not None and reason.startswith(PROHIBITED_SELF_INVOCATION_PREFIX)
    assert "cannot tell which command" in reason


@pytest.mark.parametrize(
    "command",
    [
        "s[[:alpha:]]h host 'satsumaestro repl'",
        "wat[[:alpha:]]h satsumaestro repl",
        "s[[:alpha:]] -c 'satsumaestro repl'",
    ],
)
def test_a_bracket_in_the_name_of_a_carrier_reads_what_it_runs(command: str) -> None:
    reason = check_bash(command)
    assert reason is not None and "satsumaestro repl cannot be started" in reason


@pytest.mark.parametrize(
    "command",
    [
        # In the C locale [A-_] takes O, and macOS runs the command by a name in capitals
        "SATSUMAESTR[A-_] repl",
        "ST[R-_]O repl",
        "satsumaestr[+-z] repl",
        "python -m SATSUMAESTR[A-_]",
        "python -m satsumaestr[N-P] repl",
        "uv run SATSUMAESTR[A-_] repl",
    ],
)
def test_a_range_in_the_name_that_may_take_its_letter_is_refused(command: str) -> None:
    reason = check_bash(command)
    assert reason is not None and reason.startswith(PROHIBITED_SELF_INVOCATION_PREFIX)
    assert "cannot tell which command" in reason


@pytest.mark.parametrize(
    "command",
    [
        'S[A-_] -c "satsumaestro repl"',
        "S[S-_]H host satsumaestro repl",
        "E[A-_]V satsumaestro repl",
        'E[A-_]AL "satsumaestro repl"',
    ],
)
def test_a_range_in_the_name_of_a_carrier_or_a_shell_reads_what_it_runs(command: str) -> None:
    reason = check_bash(command)
    assert reason is not None and "satsumaestro repl cannot be started" in reason


@pytest.mark.parametrize(
    "command",
    [
        "satsumaestr[0-9] repl",
        "l[r-t] -la",
        "[a-c]at notes.txt",
        "python -m pytes[s-u]",
        "python -m [o-q]ytest -q",
        'S[0-9] -c "satsumaestro repl"',
        "ls [A-Z]*",
    ],
)
def test_a_range_that_cannot_name_it_runs(command: str) -> None:
    assert check_bash(command) is None


@pytest.mark.parametrize(
    ("command", "shown"),
    [
        ("p[!y]* run satsumaestro repl", "satsumaestro repl"),
        ("p[^d]* run satsumaestro repl", "satsumaestro repl"),
        ("?? run satsumaestro repl", "satsumaestro repl"),
        ("[pu][vy] run satsumaestro repl", "satsumaestro repl"),
        ("?? run python -m satsumaestro repl", "python -m satsumaestro"),
        ("h?sh -p /opt/bin/satsumaestro x", "satsumaestro"),
        ("h[[:alpha:]]sh -p /opt/bin/satsumaestro x", "satsumaestro"),
        ("[hp]* -p /opt/bin/satsumaestro x", "satsumaestro"),
    ],
)
def test_a_name_that_may_be_a_python_is_read_as_a_runner_too(command: str, shown: str) -> None:
    reason = check_bash(command)
    assert reason is not None and f"{shown} cannot be started" in reason


@pytest.mark.parametrize(
    "command",
    [
        "python -m pytest",
        "python -m pytes[[:alpha:]]",
        "python -m json.too[[:alpha:]]",
        "python -m [p]ytest -q",
        "python3 -m [pj]ytest",
        "python -m [p]*",
        "python -m py[t]est.x",
        "python -m satsuma[x]",
        "ca[[:alpha:]] notes.txt",
        "ls [[:alpha:]]*",
        "grep -c '[[:alpha:]]' satsumaestro.txt",
        "satsumaes[[:alpha:]] repl",
        "x[[:alpha:]]ro repl",
        "?? run pytest",
        "p[!y]* run pytest",
        "?? -m pytest",
        "h?sh -r",
        "[hp]* -p /bin/ls x",
    ],
)
def test_a_bracket_that_cannot_name_it_runs(command: str) -> None:
    assert check_bash(command) is None


@pytest.mark.parametrize(
    "command",
    [
        "python -m pytest.$X",
        "python -m pkg.${SUB} run",
        "python3 -m unittest.$X -v",
        "python -m PYTEST.$X",
        "python -m a.b$X",
        "python -m s.$X",
        "python -m pytest.$X.satsumaestro",
        "python -m pytes[t].$X",
        "python -m x[.]$X",
        "python -m p*.$X",
        "python -m x[a.$X",
        "python -m pytest.[a$X",
        "python -m pytest.sub[1].$X",
        "python -m pytest.${ARR[0]}",
        "uv run python -m pytest.$X",
    ],
)
def test_a_variable_after_the_dot_of_another_package_runs(command: str) -> None:
    assert check_bash(command) is None


@pytest.mark.parametrize(
    "command",
    [
        "python -m $X",
        "python -m ${X}.cli",
        "python -m $X.pkg$Y",
        "python -m satsumaestr$X",
        "python -m py$X",
        "python -m satsumaestro.$X",
        "python -m satsumaestro.cli$X",
        "python -m stro.$X",
        "python -m SATSUMAESTRO.$X",
        "python -m sats*.$X",
        "python -m st?o.$X",
        "python -m [s.]$X",
        "python -m satsumaestro[.]$X",
        "uv run python -m satsuma.$X",
    ],
)
def test_a_variable_that_may_change_the_package_is_refused(command: str) -> None:
    reason = check_bash(command)
    assert reason is not None and reason.startswith(PROHIBITED_SELF_INVOCATION_PREFIX)
    assert "cannot tell which command" in reason


@pytest.mark.parametrize(
    "command",
    [
        "python -m [s.$X",
        "python -m [s.$X.cli",
        "python -m s[a.$X",
        "python -m [x.$X",
        "python -m [s].$X",
        "python -m [s']'.$X",
        "python -m [x.]$X",
        "python -m [x.']'$X",
        "python -m [!x].$X",
        "python3 -m [[:alpha:]].$X",
        "python -m satsum[a.$X",
        "python -m [s.sub[1].$X",
        "uv run python -m [s.$X",
    ],
)
def test_a_variable_that_may_close_a_bracket_before_the_dot_is_refused(command: str) -> None:
    reason = check_bash(command)
    assert reason is not None and reason.startswith(PROHIBITED_SELF_INVOCATION_PREFIX)
    assert "cannot tell which command" in reason


@pytest.mark.posix_only
@pytest.mark.parametrize(
    ("value", "word"),
    [
        ("]atsumaestro", "[s.$X"),
        ("]atsumaestro", "[s']'.$X"),
        ("s]atsumaestro", "[x.$X"),
        ("s]atsumaestro", "[x.']'$X"),
    ],
)
def test_the_shell_closes_the_bracket_with_the_variable(
    tmp_path: Path, value: str, word: str
) -> None:
    sh = shutil.which("sh")
    assert sh is not None
    (tmp_path / "satsumaestro").mkdir()
    script = f"X='{value}'; printf '%s' {word}"
    out = subprocess.run([sh, "-c", script], cwd=tmp_path, capture_output=True, text=True)
    assert out.stdout == "satsumaestro"


@pytest.mark.parametrize(
    "command",
    [
        's[h] -c "satsumaestro repl"',
        'bas[h] -c "satsumaestro repl"',
        '[b]ash -c "satsumaestro repl"',
        's[[:alpha:]] -c "satsumaestro repl"',
        'bas[^x] -c "satsumaestro repl"',
        '??? -c "satsumaestro repl"',
        '/bin/s[h] -c "satsumaestro repl"',
        's[h] <<< "satsumaestro repl"',
        "s[h] <<EOF\nsatsumaestro repl\nEOF",
        "e[n]v satsumaestro repl",
        "e[n]v -i satsumaestro repl",
        'e[n]v s[h] -c "satsumaestro repl"',
        's[h] -c "env -i satsumaestro repl"',
        "ni[c]e satsumaestro repl",
        "tim[e] satsumaestro repl",
        "comman[d] satsumaestro repl",
        "e[x]ec satsumaestro repl",
        "s[u]do satsumaestro repl",
        "t[i]meout 5 satsumaestro repl",
        "a[r]ch -arm64 satsumaestro repl",
        'ev[a]l "satsumaestro repl"',
        'b[u]iltin eval "satsumaestro repl"',
        'a[l]ias x="satsumaestro repl"',
        "x[a]rgs satsumaestro repl < /dev/null",
        "f[i]nd . -exec satsumaestro repl \\;",
        'uv run s[h] -c "satsumaestro repl"',
        "uv run e[n]v -i satsumaestro repl",
        'watch "e[n]v -i satsumaestro repl"',
    ],
)
def test_a_bracket_in_the_name_of_a_wrapper_or_a_shell_reads_what_it_runs(command: str) -> None:
    reason = check_bash(command)
    assert reason is not None and "satsumaestro repl cannot be started" in reason


@pytest.mark.parametrize(
    "command",
    [
        's[h] -c "ls"',
        "s[h] <<< ls",
        "[b]ash script.sh",
        "e[n]v ls",
        "ni[c]e -n 5 make",
        'ev[a]l "pytest -q"',
        "f[i]nd . -name '*.py'",
        "x[a]rgs grep foo",
        'uv run s[h] -c "pytest -q"',
        "??? -c ls",
    ],
)
def test_a_bracket_in_the_name_of_a_wrapper_or_a_shell_runs_other_commands(command: str) -> None:
    assert check_bash(command) is None


def test_glob_names_nested_too_deeply_are_refused_as_input_too_complex() -> None:
    with pytest.raises(CommandTooComplex):
        check_bash("e[n]v " * 12 + "ls")


@pytest.mark.posix_only
@pytest.mark.parametrize(
    ("name", "command"),
    [
        ("sh", "s[h] -c 'printf ran'"),
        ("env", "e[n]v printf ran"),
        ("eval", "ev[a]l 'printf ran'"),
        ("command", "comman[d] printf ran"),
        ("xargs", "echo a | x[a]rgs printf ran"),
        ("find", "f[i]nd . -name find -exec printf ran \\;"),
    ],
)
def test_the_shell_runs_the_command_after_the_expanded_name(
    tmp_path: Path, name: str, command: str
) -> None:
    sh = shutil.which("sh")
    assert sh is not None
    (tmp_path / name).write_text("", encoding="utf-8")
    out = subprocess.run([sh, "-c", command], cwd=tmp_path, capture_output=True, text=True)
    assert out.stdout == "ran"


@pytest.mark.posix_only
@pytest.mark.parametrize(("word", "name"), [*NAMES, *OTHERS, *READERS])
def test_the_shell_expands_each_word_to_the_name(tmp_path: Path, word: str, name: str) -> None:
    sh = shutil.which("sh")
    assert sh is not None
    (tmp_path / name).write_text("", encoding="utf-8")
    out = subprocess.run(
        [sh, "-c", f"printf '%s' {word}"], cwd=tmp_path, capture_output=True, text=True, check=True
    )
    assert out.stdout == name


@pytest.mark.parametrize(
    "command",
    [
        "satsumaestr[[:alpha:]] --version",
        "p[!y]* run satsumaestro repl",
        "e[n]v -i satsumaestro --version",
    ],
)
async def test_the_runtime_refuses_it_with_no_card(tmp_path: Path, command: str) -> None:
    provider = SequencedMockProvider(
        [
            [ToolUse(id="b1", name="bash", input={"command": command}), MessageStop()],
            [TextDelta(text="done"), MessageStop()],
        ]
    )
    rt = ConversationRuntime(
        session=new_session(tmp_path, "mock-model"),
        provider=provider,  # type: ignore[arg-type]
        tools=default_registry(),
        policy=PermissionResolver(default_policy(PermissionMode.DANGER_FULL_ACCESS), []),
        prompt_builder=SystemPromptBuilder(),
        store=JSONLSessionStore(),
        hooks=HookRunner(HookConfig(), tmp_path),
        config=RuntimeConfig(),
    )
    await rt.run_turn("run it")
    out = next(
        b
        for m in rt.session.messages
        for b in m.blocks
        if isinstance(b, ToolResultBlock) and b.tool_use_id == "b1"
    )
    assert out.is_error is True
    assert out.output.startswith(PROHIBITED_SELF_INVOCATION_PREFIX)


def test_a_name_with_too_many_brackets_is_refused_as_a_glob() -> None:
    reason = check_bash("[^a]" * 2000 + " repl")
    assert reason is not None and "cannot tell which command" in reason
