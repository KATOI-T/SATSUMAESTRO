"""Auto-allow: a glob word that the shell may expand to an option."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from satsumaestro.config.models import HookConfig, RuntimeConfig
from satsumaestro.engine.events import MessageStop, ToolUse
from satsumaestro.engine.runtime import ConversationRuntime
from satsumaestro.hooks.runner import HookRunner
from satsumaestro.prompt.builder import SystemPromptBuilder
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

_OPTION = "glob the shell may expand to an option"


@pytest.fixture
def ws(tmp_path: Path) -> Path:
    root = tmp_path / "ws"
    (root / "sub").mkdir(parents=True)
    for name in ("notes.md", "a.txt", "b.txt", "sub/c.txt"):
        (root / name).write_text("b\na\n", encoding="utf-8")
    (root / ".env").write_text("KEY=1\n", encoding="utf-8")
    return root


def _verdict(command: str, ws: Path) -> AutoAllowVerdict:
    matcher = SecretMatcher(_DEFAULT_SECRET_PATTERNS)
    return evaluate_auto_allow(command, jail=WorkspaceJail(ws), secrets=matcher)


@pytest.mark.parametrize(
    ("name", "command"),
    [
        ("-delete", "find . -name notes.md -[d]elete"),
        ("-delete", "find . -name notes.md -d*"),
        ("-delete", "find . -name notes.md ?delete"),
        ("-delete", "find . -name notes.md [-]delete"),
        ("-delete", "find . -name notes.md *"),
        ("-delete", "ls && find . -[d]elete"),
        ("-exec", "find . -maxdepth 0 -[e]xec touch made.txt \\;"),
        ("-exec", "find . -maxdepth 0 -e* sh -c 'touch made.txt' \\;"),
        ("-o", "sort *"),
        ("-o", "sort ?o a.txt b.txt"),
        ("-n", "cat *"),
        ("-p", "git log -[p]"),
        ("--output=x", "git log --o*"),
    ],
)
def test_a_glob_that_may_become_an_option_is_not_read_only(
    ws: Path, name: str, command: str
) -> None:
    (ws / name).write_text("", encoding="utf-8")
    verdict = _verdict(command, ws)
    assert verdict.kind == "reject"
    assert _OPTION in verdict.reason


@pytest.mark.parametrize(
    "command",
    ["ls *.md", "wc -l *.txt", "head -n 1 [ab].txt", "grep a *.md", "find . -name *.md"],
)
def test_any_name_that_begins_with_a_dash_makes_such_a_glob_ask(ws: Path, command: str) -> None:
    """読み方はシェルごとに違うので、- で始まる名前があれば、合うかどうかは見ずに確認に回す。"""
    (ws / "-x").write_text("", encoding="utf-8")
    assert _verdict(command, ws).kind == "reject"


@pytest.mark.parametrize(
    "command",
    [
        "ls *.md",
        "cat *.txt",
        "sort *",
        "find . -name *.md",
        "find . -name notes.md -[d]elete",
        "grep -ea* notes.md",
        "git log -Sarr[0]",
    ],
)
def test_without_a_name_that_begins_with_a_dash_the_glob_runs_as_before(
    ws: Path, command: str
) -> None:
    assert _verdict(command, ws).kind == "allow"


@pytest.mark.parametrize(
    "command",
    [
        "cat ./*",
        "ls sub/*",
        "cat a*",
        "cat notes.md",
        "find . -name notes.md",
        "ls -la",
        "sort a.txt b.txt",
    ],
)
def test_a_word_that_cannot_become_an_option_runs_beside_such_a_name(
    ws: Path, command: str
) -> None:
    (ws / "-x").write_text("", encoding="utf-8")
    assert _verdict(command, ws).kind == "allow"


def test_the_names_are_read_in_the_folder_the_command_runs_in(ws: Path) -> None:
    (ws / "sub" / "-n").write_text("", encoding="utf-8")
    assert _verdict("cd sub && cat *", ws).kind == "reject"
    assert _verdict("cat *", ws).kind == "allow"


def test_a_name_in_the_folder_before_a_cd_does_not_count(ws: Path) -> None:
    (ws / "-n").write_text("", encoding="utf-8")
    assert _verdict("cd sub && cat *", ws).kind == "allow"
    assert _verdict("cat * && cd sub", ws).kind == "reject"


def test_a_secret_file_is_still_named_beside_such_a_glob(ws: Path) -> None:
    (ws / "-n").write_text("", encoding="utf-8")
    assert _verdict("cat .env *", ws).kind == "secret"


def test_a_folder_that_cannot_be_listed_counts_as_holding_such_a_name(
    ws: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def closed(path: object) -> object:
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(os, "scandir", closed)
    assert _verdict("cat *", ws).kind == "reject"
    assert _verdict("cat a.txt", ws).kind == "allow"


@pytest.mark.posix_only
@pytest.mark.parametrize(
    ("name", "word"),
    [("-delete", "-[d]elete"), ("-delete", "-d*"), ("-delete", "?delete"), ("-o", "*")],
)
def test_the_shell_expands_such_a_glob_to_the_option(ws: Path, name: str, word: str) -> None:
    (ws / name).write_text("", encoding="utf-8")
    script = f'printf "%s\\n" {word}'
    out = subprocess.run(["/bin/sh", "-c", script], cwd=ws, capture_output=True, text=True)
    assert name in out.stdout.split()


class _CapturePrompter:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def decide(
        self, call: ToolUse, required: PermissionMode, warning: str | None = None
    ) -> PermissionOutcome:
        self.calls.append(str(call.input.get("command")))
        return PermissionOutcome(decision="deny", reason="captured")


@pytest.mark.posix_only
@pytest.mark.parametrize("mode", [PermissionMode.READ_ONLY, PermissionMode.WORKSPACE_WRITE])
@pytest.mark.parametrize(
    "command",
    [
        "find . -maxdepth 0 -[e]xec touch made.txt \\;",
        "find . -maxdepth 0 -e* sh -c 'touch made.txt' \\;",
    ],
)
async def test_the_runtime_asks_before_it_runs_such_a_glob(
    ws: Path, mode: PermissionMode, command: str
) -> None:
    (ws / "-exec").write_text("", encoding="utf-8")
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
    assert prompter.calls == [command]
    assert not (ws / "made.txt").exists()
