"""Bash reads that run without asking follow the path Deny and Ask rules of policy.md."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from satsumaestro.config.models import HookConfig, PermissionConfig, RuntimeConfig
from satsumaestro.engine.events import MessageStop, ToolUse
from satsumaestro.engine.runtime import ConversationRuntime
from satsumaestro.hooks.runner import HookRunner
from satsumaestro.prompt.builder import SystemPromptBuilder
from satsumaestro.security.allowlist import PermissionResolver
from satsumaestro.security.enforcer import PermissionMode
from satsumaestro.security.policy import PermissionOutcome, PermissionPolicy
from satsumaestro.security.policy_markdown import parse_policy_markdown
from satsumaestro.session.models import ToolResultBlock
from satsumaestro.session.store import JSONLSessionStore, new_session
from satsumaestro.tools import default_registry
from satsumaestro.util.errors import MaxIterationsError
from tests.fixtures.mock_provider import MockProvider

SECRET = "TOP-SECRET-12345"
RULE = "* when path glob:secrets/**"
MODES = [PermissionMode.READ_ONLY, PermissionMode.WORKSPACE_WRITE]


@pytest.fixture
def ws(tmp_path: Path) -> Path:
    root = tmp_path / "ws"
    (root / "secrets").mkdir(parents=True)
    (root / "docs").mkdir()
    (root / "secrets" / "x.txt").write_text(f"{SECRET}\n", encoding="utf-8")
    (root / "secrets" / ".env").write_text(f"KEY={SECRET}\n", encoding="utf-8")
    (root / "notes.txt").write_text("notes\n", encoding="utf-8")
    (root / "docs" / "a.md").write_text("doc\n", encoding="utf-8")
    try:
        os.symlink(root / "secrets" / "x.txt", root / "alias.txt")
    except OSError:
        pass
    return root


def _policy(mode: PermissionMode, section: str, rule: str = RULE) -> PermissionPolicy:
    text = f"---\nmode: {mode.value}\n---\n\n## {section}\n- {rule}\n"
    return parse_policy_markdown(text).policy


class _Capture:
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.warnings: list[str | None] = []

    def decide(
        self, call: ToolUse, required: PermissionMode, warning: str | None = None
    ) -> PermissionOutcome:
        self.calls.append(str(call.input.get("command")))
        self.warnings.append(warning)
        return PermissionOutcome(decision="deny", reason="captured")


async def _run(
    ws: Path,
    policy: PermissionPolicy | PermissionResolver,
    command: str,
    prompter: _Capture,
    config: RuntimeConfig | None = None,
) -> ToolResultBlock:
    provider = MockProvider(
        [ToolUse(id="b1", name="bash", input={"command": command}), MessageStop()]
    )
    rt = ConversationRuntime(
        session=new_session(ws, "mock-model"),
        provider=provider,  # type: ignore[arg-type]
        tools=default_registry(),
        policy=policy,  # type: ignore[arg-type]
        prompt_builder=SystemPromptBuilder(),
        store=JSONLSessionStore(),
        hooks=HookRunner(HookConfig(), ws),
        config=config or RuntimeConfig(max_iterations=1),
    )
    with pytest.raises(MaxIterationsError):
        await rt.run_turn("go", prompter=prompter)  # type: ignore[arg-type]
    block = rt.session.messages[2].blocks[0]
    assert isinstance(block, ToolResultBlock)
    return block


READS_OF_THE_DENIED_PATH = [
    "cat ./secrets/x.txt",
    "cat secrets/x.txt",
    "head -n 1 secrets/x.txt",
    "cat secrets/*",
    "cat */x.txt",
    "wc -c < secrets/x.txt",
    "cd secrets && cat x.txt",
    "cd secrets && ls",
    "cd docs && cat ../secrets/x.txt",
    "ls secrets",
    "cat notes.txt; cat secrets/x.txt",
]


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("command", READS_OF_THE_DENIED_PATH)
async def test_a_deny_rule_denies_a_bash_read_of_the_path(
    ws: Path, mode: PermissionMode, command: str
) -> None:
    prompter = _Capture()
    block = await _run(ws, _policy(mode, "Deny"), command, prompter)
    assert prompter.calls == []
    assert block.is_error
    assert f"deny rule: {RULE}" in block.output
    assert SECRET not in block.output


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="symbolic links")
async def test_a_deny_rule_denies_a_read_through_a_link(ws: Path) -> None:
    if not (ws / "alias.txt").is_symlink():
        pytest.skip("cannot create a symbolic link here")
    prompter = _Capture()
    policy = _policy(PermissionMode.WORKSPACE_WRITE, "Deny")
    block = await _run(ws, policy, "cat alias.txt", prompter)
    assert prompter.calls == []
    assert f"deny rule: {RULE}" in block.output
    assert SECRET not in block.output


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("command", READS_OF_THE_DENIED_PATH)
async def test_an_ask_rule_asks_before_a_bash_read_of_the_path(
    ws: Path, mode: PermissionMode, command: str
) -> None:
    prompter = _Capture()
    block = await _run(ws, _policy(mode, "Ask"), command, prompter)
    assert prompter.calls == [command]
    assert f"ask rule: {RULE}" in (prompter.warnings[0] or "")
    assert SECRET not in block.output


async def test_the_deny_rule_comes_before_the_secret_file_card(ws: Path) -> None:
    prompter = _Capture()
    policy = _policy(PermissionMode.WORKSPACE_WRITE, "Deny")
    block = await _run(ws, policy, "cat secrets/.env", prompter)
    assert prompter.calls == []
    assert f"deny rule: {RULE}" in block.output
    assert SECRET not in block.output


async def test_the_card_names_both_the_secret_file_and_the_ask_rule(ws: Path) -> None:
    prompter = _Capture()
    await _run(ws, _policy(PermissionMode.WORKSPACE_WRITE, "Ask"), "cat secrets/.env", prompter)
    warning = prompter.warnings[0] or ""
    assert "secret file: secrets/.env" in warning
    assert f"ask rule: {RULE}" in warning


async def test_secret_access_deny_still_denies_a_secret_file_under_an_ask_rule(ws: Path) -> None:
    prompter = _Capture()
    config = RuntimeConfig(max_iterations=1, permission=PermissionConfig(secret_access="deny"))
    policy = _policy(PermissionMode.WORKSPACE_WRITE, "Ask")
    block = await _run(ws, policy, "cat secrets/.env", prompter, config)
    assert prompter.calls == []
    assert "secret file access denied" in block.output


async def test_a_deny_rule_comes_before_an_ask_rule_on_another_path(ws: Path) -> None:
    text = (
        "---\nmode: workspace-write\n---\n\n"
        "## Ask\n- * when path glob:notes.txt\n\n## Deny\n- * when path glob:secrets/**\n"
    )
    prompter = _Capture()
    policy = parse_policy_markdown(text).policy
    block = await _run(ws, policy, "cat notes.txt secrets/x.txt", prompter)
    assert prompter.calls == []
    assert f"deny rule: {RULE}" in block.output
    assert SECRET not in block.output


async def test_the_resolver_reads_the_rules_of_its_policy(ws: Path) -> None:
    prompter = _Capture()
    resolver = PermissionResolver(_policy(PermissionMode.WORKSPACE_WRITE, "Deny"))
    block = await _run(ws, resolver, "cat secrets/x.txt", prompter)
    assert prompter.calls == []
    assert f"deny rule: {RULE}" in block.output


async def test_a_rule_for_bash_applies_to_bash(ws: Path) -> None:
    prompter = _Capture()
    rule = "bash when path glob:secrets/**"
    policy = _policy(PermissionMode.WORKSPACE_WRITE, "Deny", rule)
    block = await _run(ws, policy, "cat secrets/x.txt", prompter)
    assert f"deny rule: {rule}" in block.output
    assert SECRET not in block.output


@pytest.mark.parametrize(
    "command",
    [
        "cat notes.txt",
        "cat docs/a.md",
        "ls",
        # The search pattern is not a file the command opens
        "grep secrets/x.txt notes.txt",
    ],
)
async def test_reads_of_other_paths_are_still_auto_allowed(ws: Path, command: str) -> None:
    prompter = _Capture()
    block = await _run(ws, _policy(PermissionMode.WORKSPACE_WRITE, "Deny"), command, prompter)
    assert prompter.calls == []
    assert "deny rule" not in block.output


async def test_a_rule_for_another_tool_does_not_apply_to_bash(ws: Path) -> None:
    prompter = _Capture()
    rule = "read_file when path glob:secrets/**"
    policy = _policy(PermissionMode.WORKSPACE_WRITE, "Deny", rule)
    block = await _run(ws, policy, "cat secrets/x.txt", prompter)
    assert prompter.calls == []
    assert SECRET in block.output


async def test_a_command_auto_allow_does_not_read_still_asks_as_before(ws: Path) -> None:
    prompter = _Capture()
    block = await _run(
        ws, _policy(PermissionMode.WORKSPACE_WRITE, "Deny"), "grep -r TOP secrets", prompter
    )
    assert prompter.calls == ["grep -r TOP secrets"]
    assert SECRET not in block.output
