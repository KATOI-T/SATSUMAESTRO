"""The auto-allow check reads the options of grep and rg the way grep and rg read them."""

from __future__ import annotations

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

SECRET = "TOP-SECRET-12345"
# grep refuses option words with r or d in them, so the folder is keys and not secrets
RULE = "* when path glob:keys/**"
MODES = [PermissionMode.READ_ONLY, PermissionMode.WORKSPACE_WRITE]


@pytest.fixture
def ws(tmp_path: Path) -> Path:
    root = tmp_path / "ws"
    (root / "keys").mkdir(parents=True)
    (root / "keys" / "x.txt").write_text(f"{SECRET}\n", encoding="utf-8")
    (root / "keys" / "list").write_text(f"{SECRET}\n", encoding="utf-8")
    (root / ".env").write_text(f"KEY={SECRET}\n", encoding="utf-8")
    (root / "notes.txt").write_text(f"notes\n{SECRET}\n", encoding="utf-8")
    (tmp_path / "o.txt").write_text("outside\n", encoding="utf-8")
    return root


def _verdict(ws: Path, command: str) -> AutoAllowVerdict:
    secrets = SecretMatcher.from_config(PermissionConfig())
    return evaluate_auto_allow(command, jail=WorkspaceJail(ws), secrets=secrets, env={})


def _reads(ws: Path, command: str) -> set[str]:
    verdict = _verdict(ws, command)
    assert verdict.kind in ("allow", "secret"), verdict.reason
    return {Path(path).relative_to(ws).as_posix() for _, path in verdict.reads}


@pytest.mark.parametrize(
    "command",
    [
        "grep -e keys/x.txt notes.txt",
        "grep -ekeys/x.txt notes.txt",
        "grep --regexp=keys/x.txt notes.txt",
        "grep --regexp keys/x.txt notes.txt",
        "grep -ie keys/x.txt notes.txt",
        "grep -iekeys/x.txt notes.txt",
        "grep -e notes.txt -e keys/x.txt notes.txt",
        "egrep -e keys/x.txt notes.txt",
        "grep -A 1 keys/x.txt notes.txt",
        "grep -m1 keys/x.txt notes.txt",
        "grep --label X keys/x.txt notes.txt",
        "grep -e - -e keys/x.txt notes.txt",
        "grep -e-fkeys/x.txt notes.txt",
        "grep -e keys/x.txt < notes.txt",
        "rg -e keys/x.txt notes.txt notes.txt",
        "rg -ie keys/x.txt notes.txt notes.txt",
    ],
)
def test_a_search_pattern_is_not_a_read(ws: Path, command: str) -> None:
    reads = _reads(ws, command)
    assert "keys/x.txt" not in reads
    assert "notes.txt" in reads


@pytest.mark.parametrize(
    ("command", "kind", "reason"),
    [
        ("grep -e .env notes.txt", "secret", "secret file"),
        ("grep -e ../o.txt notes.txt", "reject", "outside workspace: ../o.txt"),
        ("grep --regexp=../o.txt notes.txt", "reject", "outside workspace: ../o.txt"),
        ("grep --label .env x notes.txt", "secret", "secret file"),
        ("grep --color=.env x notes.txt", "secret", "secret file"),
    ],
)
def test_a_search_pattern_is_still_checked_as_a_path(
    ws: Path, command: str, kind: str, reason: str
) -> None:
    verdict = _verdict(ws, command)
    assert (verdict.kind, verdict.reason) == (kind, reason)


@pytest.mark.parametrize(
    ("command", "path"),
    [
        ("grep -f keys/x.txt notes.txt", "keys/x.txt"),
        ("grep -fkeys/x.txt notes.txt", "keys/x.txt"),
        ("grep -ifkeys/x.txt notes.txt", "keys/x.txt"),
        ("grep -hf keys/x.txt notes.txt", "keys/x.txt"),
        ("grep -nifkeys/x.txt notes.txt", "keys/x.txt"),
        ("grep --file=keys/x.txt notes.txt", "keys/x.txt"),
        ("grep --file keys/x.txt notes.txt", "keys/x.txt"),
        ("grep --exclude-from=keys/x.txt x notes.txt", "keys/x.txt"),
        ("grep --exclude-from keys/x.txt x notes.txt", "keys/x.txt"),
        # rg refuses option words with a dot in them
        ("rg -ifkeys/list notes.txt notes.txt", "keys/list"),
        ("rg --ignore-file keys/x.txt x notes.txt", "keys/x.txt"),
    ],
)
def test_a_file_an_option_names_is_a_read(ws: Path, command: str, path: str) -> None:
    assert path in _reads(ws, command)


@pytest.mark.parametrize(
    "command",
    ["grep -if.env notes.txt", "grep -hf.env notes.txt", "rg -if.env x notes.txt"],
)
def test_a_secret_file_of_patterns_is_named(ws: Path, command: str) -> None:
    verdict = _verdict(ws, command)
    assert verdict.kind == "secret"
    assert ".env" in verdict.paths


@pytest.mark.parametrize("command", ["grep -if../o.txt notes.txt", "grep -hf../o.txt notes.txt"])
def test_a_file_of_patterns_outside_the_workspace_asks(ws: Path, command: str) -> None:
    verdict = _verdict(ws, command)
    assert (verdict.kind, verdict.reason) == ("reject", "outside workspace: ../o.txt")


@pytest.mark.parametrize(
    "command",
    [
        "grep -e x keys/x.txt",
        "grep -f notes.txt keys/x.txt",
        "grep -ie x keys/x.txt",
        "grep --regexp=x keys/x.txt",
        "grep --file notes.txt keys/x.txt",
        "grep - keys/x.txt",
        "rg --files keys/x.txt notes.txt",
        # Options after the operands: grep reads them as options, or with POSIXLY_CORRECT
        # as operands, so the words are files either way
        "grep keys/x.txt notes.txt -e x",
        "grep x notes.txt -e keys/x.txt",
        "grep x notes.txt -A keys/x.txt",
        # BSD grep reads the number of --context only from --context=N
        "grep --context 1 keys/x.txt notes.txt",
        # A shortened name may give the patterns or name a file
        "grep --lab X keys/x.txt notes.txt",
        "grep --exclude-f keys/x.txt x notes.txt",
        "grep -- -e keys/x.txt",
    ],
)
def test_a_word_grep_may_open_is_a_read(ws: Path, command: str) -> None:
    assert "keys/x.txt" in _reads(ws, command)


@pytest.mark.parametrize(
    "command",
    [
        "grep -A 1 x notes.txt",
        "grep -A1 x notes.txt",
        "grep --label=keys/x.txt x notes.txt",
        "grep --color=keys/x.txt x notes.txt",
    ],
)
def test_the_value_of_an_option_is_not_a_read(ws: Path, command: str) -> None:
    assert _reads(ws, command) <= {"notes.txt", "x"}


def _policy(mode: PermissionMode, section: str | None = None) -> PermissionPolicy:
    rules = f"\n## {section}\n- {RULE}\n" if section else ""
    return parse_policy_markdown(f"---\nmode: {mode.value}\n---\n{rules}").policy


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
    policy: PermissionPolicy,
    command: str,
    prompter: _Capture,
    config: RuntimeConfig | None = None,
) -> ToolResultBlock:
    provider = MockProvider(
        [ToolUse(id="b1", name="bash", input={"command": command}), MessageStop()]
    )
    rt = ConversationRuntime(
        session=new_session(ws, "mock-model"),
        provider=provider,
        tools=default_registry(),
        policy=policy,
        prompt_builder=SystemPromptBuilder(),
        store=JSONLSessionStore(),
        hooks=HookRunner(HookConfig(), ws),
        config=config or RuntimeConfig(max_iterations=1),
    )
    with pytest.raises(MaxIterationsError):
        await rt.run_turn("go", prompter=prompter)
    block = rt.session.messages[2].blocks[0]
    assert isinstance(block, ToolResultBlock)
    return block


@pytest.mark.parametrize("mode", MODES)
async def test_a_search_for_the_name_of_a_denied_path_runs(ws: Path, mode: PermissionMode) -> None:
    prompter = _Capture()
    block = await _run(ws, _policy(mode, "Deny"), "grep -e keys/x.txt notes.txt", prompter)
    assert prompter.calls == []
    assert "deny rule" not in block.output


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize(
    "command",
    ["grep -ifkeys/x.txt notes.txt", "grep --context 1 keys/x.txt notes.txt"],
)
async def test_a_deny_rule_denies_a_file_grep_opens_through_its_options(
    ws: Path, mode: PermissionMode, command: str
) -> None:
    prompter = _Capture()
    block = await _run(ws, _policy(mode, "Deny"), command, prompter)
    assert prompter.calls == []
    assert f"deny rule: {RULE}" in block.output
    assert SECRET not in block.output


@pytest.mark.parametrize("mode", MODES)
async def test_an_ask_rule_asks_before_grep_reads_patterns_from_the_path(
    ws: Path, mode: PermissionMode
) -> None:
    prompter = _Capture()
    command = "grep -ifkeys/x.txt notes.txt"
    block = await _run(ws, _policy(mode, "Ask"), command, prompter)
    assert prompter.calls == [command]
    assert f"ask rule: {RULE}" in (prompter.warnings[0] or "")
    assert SECRET not in block.output


@pytest.mark.parametrize("mode", MODES)
async def test_a_secret_file_of_patterns_asks(ws: Path, mode: PermissionMode) -> None:
    prompter = _Capture()
    command = "grep -if.env notes.txt"
    block = await _run(ws, _policy(mode), command, prompter)
    assert prompter.calls == [command]
    assert "secret file: .env" in (prompter.warnings[0] or "")
    assert SECRET not in block.output


async def test_secret_access_deny_denies_a_secret_file_of_patterns(ws: Path) -> None:
    prompter = _Capture()
    config = RuntimeConfig(max_iterations=1, permission=PermissionConfig(secret_access="deny"))
    policy = _policy(PermissionMode.WORKSPACE_WRITE)
    block = await _run(ws, policy, "grep -if.env notes.txt", prompter, config)
    assert prompter.calls == []
    assert "secret file access denied" in block.output
    assert SECRET not in block.output
