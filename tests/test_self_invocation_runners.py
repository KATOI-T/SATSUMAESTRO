"""The self-start check reads what a runner such as uv run starts as a command of its own."""

from __future__ import annotations

from pathlib import Path

import pytest

from satsumaestro.config.models import HookConfig, RuntimeConfig
from satsumaestro.engine.events import MessageStop, TextDelta, ToolUse
from satsumaestro.engine.runtime import ConversationRuntime
from satsumaestro.hooks.runner import HookRunner
from satsumaestro.prompt.builder import SystemPromptBuilder
from satsumaestro.security import command_words
from satsumaestro.security.allowlist import PermissionResolver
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


@pytest.mark.parametrize(
    ("command", "shown"),
    [
        ("uv run env satsumaestro repl", "satsumaestro repl"),
        ("uv run nice satsumaestro repl", "satsumaestro repl"),
        ('uv run sh -c "satsumaestro repl"', "satsumaestro repl"),
        ("uv run uv run satsumaestro repl", "satsumaestro repl"),
        ("uv run uvx satsumaestro repl", "satsumaestro repl"),
        ("uvx uvx satsumaestro repl", "satsumaestro repl"),
        ("pipx run uv run satsumaestro repl", "satsumaestro repl"),
        ("uv run --with rich env satsumaestro repl", "satsumaestro repl"),
        ("u? run env satsumaestro repl", "satsumaestro repl"),
        ("uv run ssh host satsumaestro repl", "satsumaestro repl"),
        ('uv run bash <<< "satsumaestro repl"', "satsumaestro repl"),
        ("uv run sh <<EOF\nsatsumaestro repl\nEOF", "satsumaestro repl"),
        ("uv run env python -m satsumaestro repl", "python -m satsumaestro"),
        ("poetry run env stro", "stro"),
        ("uv run satsumaestro repl", "satsumaestro repl"),
        ("uv run python -m satsumaestro repl", "python -m satsumaestro"),
    ],
)
def test_what_a_runner_starts_is_read_as_a_command(command: str, shown: str) -> None:
    reason = check_bash(command)
    assert reason is not None and f"{shown} cannot be started" in reason


def test_a_glob_a_runner_starts_is_refused_as_a_glob() -> None:
    reason = check_bash("uv run env satsumaestr[[:alpha:]] repl")
    assert reason is not None and "cannot tell which command" in reason


@pytest.mark.parametrize(
    "command",
    [
        "uv run pytest -q",
        "uv run env pytest",
        "uv run nice -n 5 pytest",
        'uv run sh -c "pytest -q"',
        'uv run bash <<< "pytest -q"',
        "uv run python scripts/eval_ab_summary.py --help",
        "uv pip install satsumaestro",
        "uv tool install satsumaestro",
        "uvx ruff check .",
        "uv run",
    ],
)
def test_a_runner_that_starts_something_else_runs(command: str) -> None:
    assert check_bash(command) is None


def test_runners_nested_too_deeply_are_too_complex() -> None:
    with pytest.raises(command_words.CommandTooComplex):
        check_bash("uv run " * 20 + "pytest")


async def test_the_runtime_refuses_it_with_no_card(tmp_path: Path) -> None:
    # With no file named uv here the glob finds no program, so nothing starts if the check misses
    command = "u[v] run env satsumaestro repl"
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
    assert "satsumaestro repl cannot be started from inside itself" in out.output
