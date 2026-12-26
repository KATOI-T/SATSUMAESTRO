"""Auto-allow: a glob word in a command whose rule counts the operands."""

from __future__ import annotations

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

_SEVERAL = "glob the shell may expand to several arguments"


@pytest.fixture
def ws(tmp_path: Path) -> Path:
    root = tmp_path / "ws"
    (root / "two").mkdir(parents=True)
    for name in ("notes.md", "a.txt", "b.txt", "two/a.txt"):
        (root / name).write_text("x\nx\n", encoding="utf-8")
    (root / "two" / "b.txt").write_text("keep\n", encoding="utf-8")
    (root / ".env").write_text("KEY=1\n", encoding="utf-8")
    return root


def _verdict(command: str, ws: Path) -> AutoAllowVerdict:
    matcher = SecretMatcher(_DEFAULT_SECRET_PATTERNS)
    return evaluate_auto_allow(command, jail=WorkspaceJail(ws), secrets=matcher)


@pytest.mark.parametrize(
    "command",
    [
        "uniq *",
        "uniq ?.txt",
        "uniq [ab].txt",
        "uniq a*",
        "uniq two/*",
        "uniq -c *.txt",
        "uniq -f 1 *",
        "uniq -f * a.txt",
        "cat a.txt | uniq *",
        "cd two && uniq *",
        "xxd *",
        "xxd -r *",
        "xxd a.tx?",
        "xxd -l * a.txt",
        "hostname -[s]",
    ],
)
def test_a_glob_in_a_command_that_counts_its_operands_is_not_read_only(
    ws: Path, command: str
) -> None:
    verdict = _verdict(command, ws)
    assert verdict.kind == "reject"
    assert _SEVERAL in (verdict.reason or "")


@pytest.mark.parametrize(
    "command",
    [
        "uniq a.txt",
        "uniq -c a.txt",
        "uniq -f 1 a.txt",
        "sort a.txt | uniq -c",
        "sort *.txt | uniq -c",
        "xxd a.txt",
        "xxd -l 16 a.txt",
        "hostname",
        "hostname -s",
    ],
)
def test_without_a_glob_such_a_command_runs_as_before(ws: Path, command: str) -> None:
    assert _verdict(command, ws).kind == "allow"


@pytest.mark.parametrize(
    "command",
    ["cat *.txt", "wc -l *", "sort *.txt", "head -n 1 [ab].txt", "ls two/*", "grep x ?.txt"],
)
def test_a_glob_in_a_command_that_only_reads_its_operands_runs_as_before(
    ws: Path, command: str
) -> None:
    assert _verdict(command, ws).kind == "allow"


@pytest.mark.parametrize(
    ("command", "reason"),
    [
        ("uniq a.txt b.txt", "2 positional arguments (max 1)"),
        ("uniq * b.txt", "2 positional arguments (max 1)"),
        ("xxd a.txt b.txt", "2 positional arguments (max 1)"),
        ("hostname *", "1 positional arguments (max 0)"),
    ],
)
def test_too_many_written_operands_are_refused_for_their_count(
    ws: Path, command: str, reason: str
) -> None:
    verdict = _verdict(command, ws)
    assert verdict.kind == "reject"
    assert reason in (verdict.reason or "")


@pytest.mark.parametrize("command", ["uniq .e*", "xxd .en?", "uniq .env *"])
def test_a_secret_file_named_by_such_a_glob_is_still_a_secret(ws: Path, command: str) -> None:
    assert _verdict(command, ws).kind == "secret"


@pytest.mark.posix_only
def test_the_shell_makes_two_operands_of_the_glob_and_uniq_writes_the_second(ws: Path) -> None:
    subprocess.run(["/bin/sh", "-c", "uniq *"], cwd=ws / "two", check=True)
    assert (ws / "two" / "b.txt").read_text(encoding="utf-8") == "x\n"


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
@pytest.mark.parametrize("command", ["uniq two/*", "cd two && uniq *"])
async def test_the_runtime_asks_before_it_runs_such_a_glob(
    ws: Path, mode: PermissionMode, command: str
) -> None:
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
    assert (ws / "two" / "b.txt").read_text(encoding="utf-8") == "keep\n"
