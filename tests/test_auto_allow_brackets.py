"""The auto-allow check reads every name a glob bracket may match in the shell."""

from __future__ import annotations

import os
import shutil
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
from tests.test_shell_glob import _has_locale

SECRET = "TOP-SECRET-12345"
RULE = "* when path glob:lock/b.txt"
MODES = [PermissionMode.READ_ONLY, PermissionMode.WORKSPACE_WRITE]
_UNSURE = "bracket the shell may match otherwise"


@pytest.fixture
def ws(tmp_path: Path) -> Path:
    root = tmp_path / "ws"
    (root / "lock").mkdir(parents=True)
    (root / "lock" / "a.txt").write_text("lock a\n", encoding="utf-8")
    (root / "lock" / "b.txt").write_text(f"{SECRET}\n", encoding="utf-8")
    (root / ".env").write_text(f"KEY={SECRET}\n", encoding="utf-8")
    (root / "notes.txt").write_text("notes 1.2\n", encoding="utf-8")
    return root


def _verdict(ws: Path, command: str) -> AutoAllowVerdict:
    secrets = SecretMatcher.from_config(PermissionConfig())
    return evaluate_auto_allow(command, jail=WorkspaceJail(ws), secrets=secrets, env={})


def _reads(verdict: AutoAllowVerdict, ws: Path) -> set[str]:
    return {Path(path).relative_to(ws).as_posix() for _, path in verdict.reads}


@pytest.mark.parametrize(
    "command",
    [
        # The shell reads each of these as .env, and Python's glob as no name at all
        "cat .e[[:alpha:]]v",
        "cat .e[[=n=]]v",
        "cat .e[[.n.]]v",
        "cat .[^x]nv",
        # A quoted ] is one more character of the bracket, and a quoted ! is not a negation
        'cat .en[v"]"]',
        "cat .en[v\\]]",
        "cat .[\\!e]nv",
        "grep -v -e .e[[:alpha:]]v notes.txt",
    ],
)
def test_a_bracket_the_shell_reads_otherwise_names_the_secret_file(ws: Path, command: str) -> None:
    verdict = _verdict(ws, command)
    assert verdict.kind == "secret"
    assert ".env" in verdict.paths


@pytest.mark.parametrize(
    "command",
    [
        "cat lock/[^a].txt",
        "cat lock/[[:alpha:]].txt",
        # A quoted ! is a character of the bracket, so [\!a] matches lock/a.txt
        "cat lock/[!a].txt",
        'cat lock/[ab"]"].txt',
        # A quoted - is a character, so the bracket matches lock/a-b.txt, and [b"-"a] is not
        # an empty range but b, - and a
        'cat lock/a[x"-"y]b.txt',
        'cat lock/[b"-"a].txt',
        # A quoted [ is itself, and leaves a * after it a glob
        'cat lock/"["*]',
        'cat lock/"["a-b]*',
        "grep -v -e lock/[[:alpha:]].txt notes.txt",
        "grep -v lock/[^a].txt notes.txt",
    ],
)
def test_a_bracket_the_shell_reads_otherwise_asks(ws: Path, command: str) -> None:
    (ws / "lock" / "a-b.txt").write_text("a-b\n", encoding="utf-8")
    (ws / "lock" / "[x]").write_text("x\n", encoding="utf-8")
    (ws / "lock" / "[a-b]x").write_text("x\n", encoding="utf-8")
    verdict = _verdict(ws, command)
    assert verdict.kind == "reject"
    assert _UNSURE in verdict.reason


@pytest.mark.parametrize(
    "command",
    [
        # Where the locale orders a A b B, sh takes the letters b to z into [A-Z]
        "cat .e[A-Z]v",
        "head -n 1 .e[A-Z]v",
        "grep -v -e .e[A-Z]v notes.txt",
        # No telling where a locale orders an end that is no letter or digit
        "cat .e[R-_]v",
    ],
)
def test_a_range_a_locale_may_order_otherwise_names_the_secret_file(ws: Path, command: str) -> None:
    verdict = _verdict(ws, command)
    assert verdict.kind == "secret"
    assert ".env" in verdict.paths


@pytest.mark.parametrize(
    "command",
    [
        "cat lock/[A-Z].txt",
        "cat lock/[B-Z].txt",
        "cat lock/[0-Z].txt",
        "grep -v -e lock/[A-Z].txt notes.txt",
    ],
)
def test_a_range_a_locale_may_order_otherwise_asks(ws: Path, command: str) -> None:
    verdict = _verdict(ws, command)
    assert verdict.kind == "reject"
    assert _UNSURE in verdict.reason


@pytest.mark.posix_only
@pytest.mark.parametrize("locale", ["C", "en_US.UTF-8"])
@pytest.mark.parametrize("word", [".e[A-Z]v", ".e[R-_]v", "lock/[A-Z].txt", "lock/[0-Z].txt"])
def test_no_shell_expands_a_range_the_check_lets_run(ws: Path, word: str, locale: str) -> None:
    if not _has_locale(locale):
        pytest.skip(f"no locale {locale} on this machine")
    for name in ("sh", "bash", "dash", "zsh"):
        shell = shutil.which(name)
        if shell is None:
            continue
        done = subprocess.run(
            [shell, "-c", f"printf '%s\\n' {word}"],
            cwd=ws,
            env={**os.environ, "LC_ALL": locale},
            capture_output=True,
            text=True,
            check=False,
        )
        expanded = [line for line in done.stdout.splitlines() if line and line != word]
        if expanded:
            assert _verdict(ws, f"cat {word}").kind != "allow", (name, locale, expanded)


@pytest.mark.parametrize(
    ("command", "reads"),
    [
        ("cat lock/[ab].txt", {"lock/a.txt", "lock/b.txt"}),
        ("cat lock/[a-b].txt", {"lock/a.txt", "lock/b.txt"}),
        # Every name the range may take in some locale is one Python's glob takes as well
        ("cat lock/[a-z].txt", {"lock/a.txt", "lock/b.txt"}),
        ("grep -c '[0-9]' notes.txt", {"notes.txt"}),
        ("grep -cE '^[A-Za-z]+ [0-9]' notes.txt", {"notes.txt"}),
        ("cat lock/[]-b].txt", {"lock/a.txt", "lock/b.txt"}),
        # A pattern that no name in the folder can match stays one word
        ("grep -c '[[:space:]]' notes.txt", {"notes.txt"}),
        ("grep -c '^[^#]' notes.txt", {"notes.txt"}),
        ("grep -nE '[0-9]+[.][0-9]+' notes.txt", {"notes.txt"}),
        ("grep -n '[[]' notes.txt", {"notes.txt"}),
        ("tr -d '[:space:]' < notes.txt", {"notes.txt"}),
    ],
)
def test_a_bracket_the_shell_reads_the_same_way_runs(
    ws: Path, command: str, reads: set[str]
) -> None:
    verdict = _verdict(ws, command)
    assert verdict.kind == "allow", verdict.reason
    assert _reads(verdict, ws) == reads


def test_a_bracket_left_open_stays_one_word(ws: Path) -> None:
    # No ] closes [!], so the shell keeps it as it is, as Python's glob does
    (ws / "a").write_text("a\n", encoding="utf-8")
    verdict = _verdict(ws, "grep -c '[!]' notes.txt")
    assert verdict.kind == "allow", verdict.reason
    assert _reads(verdict, ws) == {"notes.txt"}


def test_a_file_named_as_the_bracket_is_read_too(ws: Path) -> None:
    # Quoted, the word is the name of a file, which is what the shell opens
    (ws / "lock" / "[ab].txt").write_text("named\n", encoding="utf-8")
    verdict = _verdict(ws, "cat 'lock/[ab].txt'")
    assert verdict.kind == "allow", verdict.reason
    assert _reads(verdict, ws) == {"lock/a.txt", "lock/b.txt", "lock/[ab].txt"}


def test_many_brackets_widen_to_the_whole_name(ws: Path) -> None:
    command = "cat lock/" + "[^x]" * 40 + ".txt"
    started = time.monotonic()
    verdict = _verdict(ws, command)
    assert time.monotonic() - started < 2
    assert verdict.kind == "reject"
    assert _UNSURE in verdict.reason


def test_brackets_that_do_not_close_stay_fast(ws: Path) -> None:
    command = "cat x" + "[a" * 16000
    started = time.monotonic()
    verdict = _verdict(ws, command)
    assert time.monotonic() - started < 2
    assert verdict.kind == "allow"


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
@pytest.mark.parametrize(
    "command",
    [
        "cat lock/[^a].txt",
        "cat lock/[[:alpha:]].txt",
        "cat lock/[A-Z].txt",
        "grep -v -e lock/[[:alpha:]].txt notes.txt",
    ],
)
async def test_a_bracket_the_shell_reads_otherwise_does_not_pass_a_deny_rule(
    ws: Path, mode: PermissionMode, command: str
) -> None:
    prompter = _Capture()
    block = await _run(ws, _policy(mode, "Deny"), command, prompter)
    assert prompter.calls == [command]
    assert SECRET not in block.output


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize(
    "command", ["cat .e[[:alpha:]]v", "cat .[^x]nv", 'cat .en[v"]"]', "cat .e[A-Z]v"]
)
async def test_a_bracket_that_matches_a_secret_file_asks(
    ws: Path, mode: PermissionMode, command: str
) -> None:
    prompter = _Capture()
    block = await _run(ws, _policy(mode), command, prompter)
    assert prompter.calls == [command]
    assert "secret file: .env" in (prompter.warnings[0] or "")
    assert SECRET not in block.output


async def test_secret_access_deny_denies_a_bracket_that_matches_a_secret_file(ws: Path) -> None:
    prompter = _Capture()
    config = RuntimeConfig(max_iterations=1, permission=PermissionConfig(secret_access="deny"))
    policy = _policy(PermissionMode.WORKSPACE_WRITE)
    block = await _run(ws, policy, "cat .e[[:alpha:]]v", prompter, config)
    assert prompter.calls == []
    assert "secret file access denied" in block.output
    assert SECRET not in block.output
