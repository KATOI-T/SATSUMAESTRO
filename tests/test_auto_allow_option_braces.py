"""Auto-allow: an option word the shell may expand by braces into other options."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from satsumaestro.config.models import HookConfig, RuntimeConfig
from satsumaestro.engine.events import MessageStop, ToolUse
from satsumaestro.engine.runtime import ConversationRuntime
from satsumaestro.hooks.runner import HookRunner
from satsumaestro.prompt.builder import SystemPromptBuilder
from satsumaestro.security import state_write_guard
from satsumaestro.security.auto_allow import (
    _DEFAULT_SECRET_PATTERNS,
    AutoAllowVerdict,
    SecretMatcher,
    evaluate_auto_allow,
)
from satsumaestro.security.enforcer import PermissionMode
from satsumaestro.security.jail import WorkspaceJail
from satsumaestro.security.policy import PermissionOutcome, default_policy
from satsumaestro.session.store import JSONLSessionStore, new_session
from satsumaestro.tools import default_registry
from satsumaestro.util.errors import MaxIterationsError
from tests.fixtures.mock_provider import MockProvider

_REASON = "option the shell may expand by braces"

_FILES = {
    "a.txt": "b\na\n",
    "data.json": '[{"a": 1}]\n',
    "victim.txt": "v\n",
    "prog.jq": "env\n",
    "list": "a.txt\0",
    "sub/f.txt": "f\n",
    "keys/server.key": "k\n",
    ".env": "KEY=1\n",
    ".satsuma/s.json": "{}\n",
}


@pytest.fixture
def ws(tmp_path: Path) -> Path:
    root = tmp_path / "ws"
    for name, text in _FILES.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
    return root


def _verdict(command: str, ws: Path) -> AutoAllowVerdict:
    matcher = SecretMatcher(_DEFAULT_SECRET_PATTERNS)
    return evaluate_auto_allow(command, jail=WorkspaceJail(ws), secrets=matcher)


def _sh_words(text: str, ws: Path) -> list[str]:
    """``/bin/sh`` が ``text`` を展開した語の並び。"""
    done = subprocess.run(
        ["/bin/sh", "-c", f"printf '%s\\n' {text}"],
        cwd=ws,
        capture_output=True,
        text=True,
        check=False,
    )
    return done.stdout.split("\n")[:-1]


def _needs_braces(ws: Path) -> None:
    if _sh_words("{a,b}", ws) != ["a", "b"]:
        pytest.skip("/bin/sh does not expand braces")


@pytest.mark.parametrize(
    "command",
    [
        "sort --{output=out.txt,stable} a.txt",
        "sort --{stable,output=out.txt} a.txt",
        "sort --{output=out.txt,x{} a.txt",
        "cat a.txt | sort --{output=out.txt,stable}",
        "cd sub && sort --{output=out.txt,stable} f.txt",
        "find . -name victim.txt -{delete,print}",
        "find . -maxdepth 0 -{true,exec} touch made.txt \\;",
        "tree --{noreport,output=out.txt}",
        "jq -n --{from-file,seq} prog.jq",
        "wc --{files0-from=list,lines} a.txt",
        "du --{files0-from=list,all}",
        "grep --{recursive,regexp=a{2}} .",
        "diff --{from-file=a.txt,text} data.json",
        "git log --{output=x,oneline}",
        "git diff --{output=x,stat}",
        "date --{set=2020,utc}",
        "hostname --{file=a.txt,short}",
    ],
)
def test_an_option_a_rule_refuses_is_not_hidden_by_braces(ws: Path, command: str) -> None:
    verdict = _verdict(command, ws)
    assert verdict.kind == "reject"
    assert _REASON in (verdict.reason or "")


def test_rg_refuses_an_option_with_braces_as_one_it_does_not_take(ws: Path) -> None:
    verdict = _verdict("rg --{files,pre=cat} KEY a.txt", ws)
    assert verdict.kind == "reject"
    assert "rg does not take the option" in (verdict.reason or "")


@pytest.mark.parametrize(
    "command",
    [
        "head -{n,c} 1 a.txt",
        "cat -{n,b} a.txt",
        "ls -{l,a}",
        "uniq -{c,d} a.txt",
        "stat -{f,x} a.txt",
        "head -{1..3} a.txt",
        "ls --{a..c}",
        "head -{1..5..2} a.txt",
    ],
)
def test_an_option_word_with_braces_is_not_read_only_for_any_checked_command(
    ws: Path, command: str
) -> None:
    verdict = _verdict(command, ws)
    assert verdict.kind == "reject"
    assert _REASON in (verdict.reason or "")


@pytest.mark.parametrize(
    "command",
    [
        "cat -{n,b} .env",
        "head -{n,c} 1 .env",
        "sort --{output=out.txt,stable} keys/server.key",
    ],
)
def test_a_secret_file_named_beside_such_a_word_is_still_a_secret(ws: Path, command: str) -> None:
    assert _verdict(command, ws).kind == "secret"


@pytest.mark.parametrize(
    "command",
    [
        "sort -r a.txt",
        "head -n 1 a.txt",
        "ls -la",
        "find . -name '*.txt' -print",
        "grep -n KEY a.txt",
        "git log --oneline -1",
        "git log -1 --format={%h}",
        "git log -1 --format='%h {%s}'",
        "git log -1 --format='{%h}..{%s}'",
        "git log -1 --format={%h,%s",
        "git log -1 --format=%h,%s}",
        "git log -1 --format={%h.%s}",
        "git log -1 --format={%h..%s",
        "grep --regexp=a{2} a.txt",
        "grep --regexp='a{2}{3}' a.txt",
        "ls --ignore={x}",
    ],
)
def test_an_option_the_shell_leaves_as_written_runs_as_before(ws: Path, command: str) -> None:
    assert _verdict(command, ws).kind == "allow"


@pytest.mark.parametrize("command", ["echo -{n,e} hi", "echo {a,b}", "basename -{a,s} x"])
def test_a_command_whose_words_are_not_checked_runs_as_before(ws: Path, command: str) -> None:
    assert _verdict(command, ws).kind == "allow"


@pytest.mark.parametrize("command", ["date '+{%Y,%m}'", "date '+{%H..%M}'"])
def test_a_word_that_is_neither_an_option_nor_a_path_runs_as_before(ws: Path, command: str) -> None:
    assert _verdict(command, ws).kind == "allow"


@pytest.mark.parametrize(
    "command",
    [
        "cat -{n,b} .satsuma/s.json",
        "head -{n,c} 1 .satsuma/s.json",
        "wc --{lines,bytes} .satsuma/s.json",
        "jq --{seq,tab} . .satsuma/s.json",
    ],
)
def test_such_a_word_is_not_a_write_for_the_state_directory_check(ws: Path, command: str) -> None:
    assert state_write_guard.check_bash(command, ws) is None


@pytest.mark.posix_only
@pytest.mark.parametrize(
    ("word", "words"),
    [
        ("--{output=out.txt,stable}", ["--output=out.txt", "--stable"]),
        ("-{delete,print}", ["-delete", "-print"]),
        ("--{recursive,regexp=a{2}}", ["--recursive", "--regexp=a{2}"]),
        ("--{output=out.txt,x'{'}", ["--output=out.txt", "--x{"]),
        ("-{1..3}", ["-1", "-2", "-3"]),
    ],
)
def test_sh_makes_other_options_of_such_a_word(ws: Path, word: str, words: list[str]) -> None:
    _needs_braces(ws)
    assert _sh_words(word, ws) == words
    assert _verdict(f"ls {word}", ws).kind == "reject"


@pytest.mark.posix_only
@pytest.mark.parametrize(
    "word",
    [
        "--format={%h}",
        "--format={%h}..{%s}",
        "--format={%h,%s",
        "--format=%h,%s}",
        "--format={%h.%s}",
        "--format={%h..%s",
        "--regexp=a{2}",
        "--regexp=a{2}{3}",
        "--ignore={x}",
    ],
)
def test_sh_leaves_an_option_without_a_comma_or_a_sequence_as_written(ws: Path, word: str) -> None:
    _needs_braces(ws)
    assert _sh_words(word, ws) == [word]
    assert _verdict(f"ls {word}", ws).kind == "allow"


@pytest.mark.posix_only
def test_sh_writes_a_file_through_such_a_word(ws: Path) -> None:
    _needs_braces(ws)
    command = "sort --{output=out.txt,stable} a.txt"
    subprocess.run(["/bin/sh", "-c", command], cwd=ws, capture_output=True, check=False)
    assert (ws / "out.txt").read_text(encoding="utf-8") == "a\nb\n"
    assert _verdict(command, ws).kind == "reject"


@pytest.mark.posix_only
def test_sh_deletes_a_file_through_such_a_word(ws: Path) -> None:
    _needs_braces(ws)
    command = "find . -name victim.txt -{delete,print}"
    subprocess.run(["/bin/sh", "-c", command], cwd=ws, capture_output=True, check=False)
    assert not (ws / "victim.txt").exists()
    assert _verdict(command, ws).kind == "reject"


class _CapturePrompter:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def decide(
        self, call: ToolUse, required: PermissionMode, warning: str | None = None
    ) -> PermissionOutcome:
        self.calls.append(str(call.input.get("command")))
        return PermissionOutcome(decision="deny", reason="captured")


async def _asked(ws: Path, mode: PermissionMode, command: str) -> list[str]:
    """``command`` を bash のツールで 1 回だけ動かし、確認に出たコマンドの並びを返す。"""
    provider = MockProvider(
        [ToolUse(id="b1", name="bash", input={"command": command}), MessageStop()]
    )
    runtime = ConversationRuntime(
        session=new_session(ws, "mock-model"),
        provider=provider,  # type: ignore[arg-type]
        tools=default_registry(),
        policy=default_policy(mode),
        prompt_builder=SystemPromptBuilder(),
        store=JSONLSessionStore(),
        hooks=HookRunner(HookConfig(), ws),
        config=RuntimeConfig(max_iterations=1),
    )
    prompter = _CapturePrompter()
    with pytest.raises(MaxIterationsError):
        await runtime.run_turn("go", prompter=prompter)  # type: ignore[arg-type]
    return prompter.calls


@pytest.mark.posix_only
@pytest.mark.parametrize("mode", [PermissionMode.READ_ONLY, PermissionMode.WORKSPACE_WRITE])
@pytest.mark.parametrize(
    "command",
    [
        "sort --{output=out.txt,stable} a.txt",
        "cd sub && sort --{output=out.txt,stable} f.txt",
        "jq -n --{from-file,seq} prog.jq",
    ],
)
async def test_the_runtime_asks_before_it_runs_such_a_word(
    ws: Path, mode: PermissionMode, command: str
) -> None:
    assert await _asked(ws, mode, command) == [command]
    assert not list(ws.rglob("out.txt"))


@pytest.mark.posix_only
async def test_the_runtime_asks_before_a_find_that_may_delete(ws: Path) -> None:
    command = "find . -name victim.txt -{delete,print}"
    assert await _asked(ws, PermissionMode.WORKSPACE_WRITE, command) == [command]
    assert (ws / "victim.txt").exists()
