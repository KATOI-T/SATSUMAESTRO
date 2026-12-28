"""The auto-allow check reads every name a glob bracket may match in the shell."""

from __future__ import annotations

import glob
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
from satsumaestro.security import auto_allow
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
_SEVERAL = "glob that the shell makes several words"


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


_BOTH = {"lock/a.txt", "lock/b.txt"}


@pytest.mark.parametrize(
    ("command", "reads"),
    [
        # Python's glob reads [^a] as ^ or a; the shell reads it as any letter but a
        ("cat lock/[^a].txt", _BOTH),
        ("cat lock/[[:alpha:]].txt", _BOTH),
        # A quoted ! is a character of the bracket, so [\!a] matches lock/a.txt
        ("cat lock/[!a].txt", _BOTH),
        ('cat lock/[ab"]"].txt', _BOTH),
        # A quoted - is a character, so the bracket matches lock/a-b.txt, and [b"-"a] is not
        # an empty range but b, - and a
        ('cat lock/a[x"-"y]b.txt', {"lock/a-b.txt"}),
        ('cat lock/[b"-"a].txt', _BOTH),
        # A quoted [ is itself, and leaves a * after it a glob
        ('cat lock/"["*]', {"lock/[x]"}),
        ('cat lock/"["a-b]*', {*_BOTH, "lock/a-b.txt", "lock/[x]", "lock/[a-b]x"}),
    ],
)
def test_a_bracket_the_shell_reads_otherwise_is_read_as_every_name(
    ws: Path, command: str, reads: set[str]
) -> None:
    (ws / "lock" / "a-b.txt").write_text("a-b\n", encoding="utf-8")
    (ws / "lock" / "[x]").write_text("x\n", encoding="utf-8")
    (ws / "lock" / "[a-b]x").write_text("x\n", encoding="utf-8")
    verdict = _verdict(ws, command)
    assert verdict.kind == "allow", verdict.reason
    assert _reads(verdict, ws) == reads


@pytest.mark.parametrize(
    "command",
    [
        "grep -v -e lock/[[:alpha:]].txt notes.txt",
        "grep -v lock/[^a].txt notes.txt",
        "grep -v -e lock/[A-Z].txt notes.txt",
    ],
)
def test_a_pattern_whose_bracket_may_be_several_names_asks(ws: Path, command: str) -> None:
    verdict = _verdict(ws, command)
    assert verdict.kind == "reject"
    assert _SEVERAL in verdict.reason


@pytest.mark.parametrize(
    "command",
    [
        "cat ../[^a].txt",
        "cat ../[[:alpha:]].txt",
        "cat ../[A-Z].txt",
        'cat ../[ab"]"].txt',
    ],
)
def test_a_name_outside_that_only_the_shell_reading_gives_asks(ws: Path, command: str) -> None:
    (ws.parent / "b.txt").write_text(f"{SECRET}\n", encoding="utf-8")
    verdict = _verdict(ws, command)
    assert verdict.kind == "reject"
    assert "outside workspace: ../b.txt" in verdict.reason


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
    "command", ["cat lock/[A-Z].txt", "cat lock/[B-Z].txt", "cat lock/[0-Z].txt"]
)
def test_a_range_a_locale_may_order_otherwise_is_read_as_every_name(ws: Path, command: str) -> None:
    verdict = _verdict(ws, command)
    assert verdict.kind == "allow", verdict.reason
    assert _reads(verdict, ws) == _BOTH


@pytest.mark.posix_only
@pytest.mark.parametrize("locale", ["C", "en_US.UTF-8"])
@pytest.mark.parametrize("word", [".e[A-Z]v", ".e[R-_]v", "lock/[A-Z].txt", "lock/[0-Z].txt"])
def test_a_shell_expands_a_range_only_to_names_the_check_read(
    ws: Path, word: str, locale: str
) -> None:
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
        verdict = _verdict(ws, f"cat {word}")
        if verdict.kind == "allow":
            assert ".env" not in expanded, (name, locale)
            assert set(expanded) <= _reads(verdict, ws), (name, locale, expanded)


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


@pytest.mark.posix_only
def test_a_file_named_as_the_word_is_one_name(ws: Path) -> None:
    # The reading x?* finds the file x[^1]* as well, and the word is still one word
    (ws / "x[^1]*").write_text("x\n", encoding="utf-8")
    verdict = _verdict(ws, "grep -c -e 'x[^1]*' notes.txt")
    assert verdict.kind == "allow", verdict.reason
    assert _reads(verdict, ws) == {"notes.txt"}


def test_many_brackets_are_read_as_every_name_they_may_fit(ws: Path) -> None:
    # With each ] but the last quoted, the forty brackets are one, which a and b fit
    command = "cat lock/" + "[^x]" * 40 + ".txt"
    started = time.monotonic()
    verdict = _verdict(ws, command)
    assert time.monotonic() - started < 2
    assert verdict.kind == "allow", verdict.reason
    assert _reads(verdict, ws) == _BOTH


def test_brackets_that_do_not_close_stay_fast(ws: Path) -> None:
    command = "cat x" + "[a" * 16000
    started = time.monotonic()
    verdict = _verdict(ws, command)
    assert time.monotonic() - started < 2
    assert verdict.kind == "allow"


class _Counted(str):
    """A name that counts how often names are compared with it."""

    compared = 0

    def __eq__(self, other: object) -> bool:
        _Counted.compared += 1
        return str.__eq__(self, other)

    __hash__ = str.__hash__


@pytest.mark.parametrize(
    ("word", "name"),
    [
        # The names of the wider reading of a bracket, and those of a dot part read as ..
        ("src/[a-z]*", "src/f{:04d}.txt"),
        ("src/.?/src/f*", "src/../src/f{:04d}.txt"),
    ],
)
def test_the_names_of_another_reading_are_merged_in_one_pass(
    ws: Path, monkeypatch: pytest.MonkeyPatch, word: str, name: str
) -> None:
    count = 1500
    (ws / "src").mkdir()
    for i in range(count):
        (ws / "src" / f"f{i:04d}.txt").write_text("", encoding="utf-8")
    real = glob.glob

    def counted(pattern: str, *, root_dir: str | None = None) -> list[str]:
        return [_Counted(found) for found in real(pattern, root_dir=root_dir)]

    monkeypatch.setattr(glob, "glob", counted)
    monkeypatch.setattr(_Counted, "compared", 0)
    names, why, unopened = auto_allow._glob_targets(word, ws)
    assert (why, unopened) == (None, [])
    assert sorted(names) == [name.format(i) for i in range(count)]
    # A name is looked up among the names found so far, not compared with each of them
    assert _Counted.compared < 20 * count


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
        'cat lock/[ab"]"].txt',
        "cat lock/" + "[^x]" * 40 + ".txt",
    ],
)
async def test_a_deny_rule_denies_a_name_only_the_shell_reading_gives(
    ws: Path, mode: PermissionMode, command: str
) -> None:
    prompter = _Capture()
    block = await _run(ws, _policy(mode, "Deny"), command, prompter)
    assert prompter.calls == []
    assert f"deny rule: {RULE}" in block.output
    assert SECRET not in block.output


@pytest.mark.parametrize("mode", MODES)
async def test_an_ask_rule_asks_for_a_name_only_the_shell_reading_gives(
    ws: Path, mode: PermissionMode
) -> None:
    prompter = _Capture()
    block = await _run(ws, _policy(mode, "Ask"), "cat lock/[^a].txt", prompter)
    assert prompter.calls == ["cat lock/[^a].txt"]
    assert f"ask rule: {RULE}" in (prompter.warnings[0] or "")
    assert SECRET not in block.output


@pytest.mark.parametrize("mode", MODES)
async def test_without_a_rule_a_bracket_the_shell_reads_otherwise_runs(
    ws: Path, mode: PermissionMode
) -> None:
    prompter = _Capture()
    block = await _run(ws, _policy(mode), "cat lock/[^a].txt", prompter)
    assert prompter.calls == []
    assert SECRET in block.output


@pytest.mark.parametrize("mode", MODES)
async def test_a_pattern_whose_bracket_may_be_several_names_shows_a_card(
    ws: Path, mode: PermissionMode
) -> None:
    command = "grep -v -e lock/[[:alpha:]].txt notes.txt"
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
