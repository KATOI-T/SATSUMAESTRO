"""The auto-allow check reads . and .. where the shell matches a glob with a leading dot to them."""

from __future__ import annotations

import subprocess
import time
from pathlib import Path

import pytest

from satsumaestro.config.models import HookConfig, PermissionConfig, RuntimeConfig
from satsumaestro.engine.events import MessageStop, ToolUse
from satsumaestro.engine.runtime import ConversationRuntime
from satsumaestro.hooks.runner import HookRunner
from satsumaestro.prompt.builder import SystemPromptBuilder
from satsumaestro.security.auto_allow import (
    AutoAllowVerdict,
    SecretMatcher,
    evaluate_auto_allow,
)
from satsumaestro.security.enforcer import PermissionMode
from satsumaestro.security.jail import WorkspaceJail
from satsumaestro.security.policy import PermissionOutcome, PermissionPolicy
from satsumaestro.security.policy_markdown import parse_policy_markdown
from satsumaestro.session.models import ToolResultBlock
from satsumaestro.session.store import JSONLSessionStore, new_session
from satsumaestro.tools import default_registry
from satsumaestro.util.errors import MaxIterationsError
from tests.fixtures.mock_provider import MockProvider

OUTSIDE = "OUTSIDE-12345"
MODES = [PermissionMode.READ_ONLY, PermissionMode.WORKSPACE_WRITE]


@pytest.fixture
def ws(tmp_path: Path) -> Path:
    (tmp_path / "o.txt").write_text(f"{OUTSIDE}\n", encoding="utf-8")
    (tmp_path / "notes.txt").write_text(f"{OUTSIDE} notes\n", encoding="utf-8")
    root = tmp_path / "ws"
    (root / "a").mkdir(parents=True)
    (root / "a" / "notes.txt").write_text("inner notes\n", encoding="utf-8")
    (root / "notes.txt").write_text("notes\n", encoding="utf-8")
    (root / "t.txt").write_text("t\n", encoding="utf-8")
    return root


def _verdict(ws: Path, command: str) -> AutoAllowVerdict:
    secrets = SecretMatcher.from_config(PermissionConfig())
    return evaluate_auto_allow(command, jail=WorkspaceJail(ws), secrets=secrets, env={})


def _reads(verdict: AutoAllowVerdict, ws: Path) -> set[str]:
    return {Path(path).relative_to(ws).as_posix() for _, path in verdict.reads}


@pytest.mark.parametrize(
    "command",
    [
        # sh and dash match each of these globs to .., and Python's glob to no name at all
        "cat .?/o.txt",
        "cat .*/o.txt",
        "cat .[.]/o.txt",
        "cat ..*/o.txt",
        "cat .[!x]/o.txt",
        "cat .[[:punct:]]/o.txt",
        "head .?/notes.txt",
        "ls .?",
        "grep -c x .?/notes.txt",
        "cd a && cat .?/.?/o.txt",
    ],
)
def test_a_dot_glob_that_reaches_the_parent_asks(ws: Path, command: str) -> None:
    verdict = _verdict(ws, command)
    assert verdict.kind == "reject"
    assert "outside workspace" in verdict.reason


@pytest.mark.parametrize(
    ("command", "reads"),
    [
        ("cat a/.?/notes.txt", {"notes.txt"}),
        ("cd a && cat .?/notes.txt", {"a", "notes.txt"}),
        ("cd a && cat .?/a/notes.txt", {"a", "a/notes.txt"}),
        ("cat a/.*/notes.txt", {"notes.txt", "a/notes.txt"}),
    ],
)
def test_a_dot_glob_that_stays_inside_reads_the_names_the_shell_gives(
    ws: Path, command: str, reads: set[str]
) -> None:
    verdict = _verdict(ws, command)
    assert verdict.kind == "allow", verdict.reason
    assert _reads(verdict, ws) == reads


@pytest.mark.parametrize(
    ("command", "reads"),
    [
        ("cat .*rc", {".*rc"}),
        ("cat .??/o.txt", {".??/o.txt"}),
        ("cat *.txt", {"notes.txt", "t.txt"}),
        ("ls a/*", {"a/notes.txt"}),
        ("cat ./././././././*.txt", {"notes.txt", "t.txt"}),
    ],
)
def test_a_glob_that_cannot_match_a_dot_name_runs_as_before(
    ws: Path, command: str, reads: set[str]
) -> None:
    verdict = _verdict(ws, command)
    assert verdict.kind == "allow", verdict.reason
    assert _reads(verdict, ws) == reads


def test_a_dot_glob_grep_does_not_open_runs_while_it_stays_one_word(ws: Path) -> None:
    # sh and dash hand grep the pattern .., which it opens nothing by
    verdict = _verdict(ws, "grep -v -e .? t.txt")
    assert verdict.kind == "allow", verdict.reason
    assert _reads(verdict, ws) == {"t.txt"}


def test_a_dot_glob_grep_does_not_open_asks_when_it_may_be_two_words(ws: Path) -> None:
    # With .. and .x for the glob, grep reads the name after the first as a file
    (ws / ".x").write_text("x\n", encoding="utf-8")
    assert _verdict(ws, "grep -v -e .? t.txt").kind == "reject"


def test_a_name_two_readings_of_a_bracket_give_is_one_word(ws: Path) -> None:
    # Read as [!x] and as a bracket with a quoted ], the glob fits the one file qw!x]z through ..
    (ws / "qw!x]z").write_text("", encoding="utf-8")
    verdict = _verdict(ws, "grep -c -e a/.?/q[!x]* t.txt")
    assert verdict.kind == "allow", verdict.reason
    assert _reads(verdict, ws) == {"t.txt"}


def test_many_dot_globs_ask(ws: Path) -> None:
    command = "cat " + ".*/" * 40 + "o.txt"
    started = time.monotonic()
    verdict = _verdict(ws, command)
    assert time.monotonic() - started < 2
    assert verdict.kind == "reject"
    assert "glob the shell may match to . or .." in verdict.reason


def test_many_dot_globs_still_name_a_secret_file(ws: Path) -> None:
    verdict = _verdict(ws, "cat " + ".?/" * 7 + "server.key")
    assert verdict.kind == "secret"


class _Capture:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def decide(
        self, call: ToolUse, required: PermissionMode, warning: str | None = None
    ) -> PermissionOutcome:
        self.calls.append(str(call.input.get("command")))
        return PermissionOutcome(decision="deny", reason="captured")


def _policy(mode: PermissionMode) -> PermissionPolicy:
    return parse_policy_markdown(f"---\nmode: {mode.value}\n---\n").policy


async def _run(ws: Path, mode: PermissionMode, command: str, prompter: _Capture) -> ToolResultBlock:
    provider = MockProvider(
        [ToolUse(id="b1", name="bash", input={"command": command}), MessageStop()]
    )
    rt = ConversationRuntime(
        session=new_session(ws, "mock-model"),
        provider=provider,
        tools=default_registry(),
        policy=_policy(mode),
        prompt_builder=SystemPromptBuilder(),
        store=JSONLSessionStore(),
        hooks=HookRunner(HookConfig(), ws),
        config=RuntimeConfig(max_iterations=1),
    )
    with pytest.raises(MaxIterationsError):
        await rt.run_turn("go", prompter=prompter)
    block = rt.session.messages[2].blocks[0]
    assert isinstance(block, ToolResultBlock)
    return block


def _sh_matches_the_parent(ws: Path) -> bool:
    """Whether /bin/sh matches .? to .. (bash leaves . and .. out of a glob from 5.2 on)."""
    done = subprocess.run(
        ["/bin/sh", "-c", "echo a/.?"], cwd=ws, capture_output=True, text=True, check=False
    )
    return done.stdout.split() == ["a/.."]


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("command", ["cat .?/o.txt", "head .?/notes.txt", "cat .[.]/o.txt"])
async def test_a_dot_glob_that_reaches_the_parent_shows_a_card(
    ws: Path, mode: PermissionMode, command: str
) -> None:
    prompter = _Capture()
    block = await _run(ws, mode, command, prompter)
    assert prompter.calls == [command]
    assert OUTSIDE not in block.output


@pytest.mark.parametrize("mode", MODES)
async def test_a_dot_glob_that_stays_inside_runs_without_a_card(
    ws: Path, mode: PermissionMode
) -> None:
    prompter = _Capture()
    block = await _run(ws, mode, "cat a/.?/notes.txt", prompter)
    assert prompter.calls == []
    assert OUTSIDE not in block.output


@pytest.mark.posix_only
@pytest.mark.parametrize("mode", MODES)
async def test_a_dot_glob_that_stays_inside_prints_the_file_the_shell_names(
    ws: Path, mode: PermissionMode
) -> None:
    if not _sh_matches_the_parent(ws):
        pytest.skip("this /bin/sh does not match .? to ..")
    block = await _run(ws, mode, "cat a/.?/notes.txt", _Capture())
    # The file the check read, and not the message of a cat that found no file of that name
    assert not block.is_error
    assert block.output == "notes\n"
