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


_NO_FILES = "rg: rg requires explicit file arguments (directory search is recursive)"


@pytest.mark.parametrize(
    ("command", "reason"),
    [
        # With -e or -f every operand is a path, so . is searched
        ("rg -e x . notes.txt", "rg: rg target is not a regular file: ."),
        ("rg --regexp=x . notes.txt", "rg: rg target is not a regular file: ."),
        ("rg --regexp x . notes.txt", "rg: rg target is not a regular file: ."),
        ("rg -i -e x . notes.txt", "rg: rg target is not a regular file: ."),
        ("rg -f notes.txt . notes.txt", "rg: rg target is not a regular file: ."),
        ("rg -e x keys notes.txt", "rg: rg target is not a regular file: keys"),
        ("rg -e x -- . notes.txt", "rg: rg target is not a regular file: ."),
        ("rg --files keys", "rg: rg target is not a regular file: keys"),
        ("rg x notes.txt -", "rg: rg target is not a regular file: -"),
        # rg keeps the last of its modes, so after -l or --json the first operand is the pattern
        ("rg --files -l notes.txt", _NO_FILES),
        ("rg --files -nc notes.txt", _NO_FILES),
        ("rg --files --json notes.txt", _NO_FILES),
        ("rg --files --files-without-match notes.txt", _NO_FILES),
        ("rg --files --json --no-json notes.txt", _NO_FILES),
        ("rg -e x", _NO_FILES),
        ("rg -ie x", _NO_FILES),
        ("rg -f notes.txt", _NO_FILES),
        # The word after an option that takes a value is the value, so notes.txt is the pattern
        ("rg -d 9 notes.txt", _NO_FILES),
        ("rg -id 9 notes.txt", _NO_FILES),
        ("rg --max-depth 9 notes.txt", _NO_FILES),
        ("rg --maxdepth 9 notes.txt", _NO_FILES),
        ("rg --engine auto notes.txt", _NO_FILES),
        ("rg --type-clear x notes.txt", _NO_FILES),
        ("rg --dfa-size-limit 1M notes.txt", _NO_FILES),
        ("rg --regex-size-limit 1M notes.txt", _NO_FILES),
        ("rg --field-match-separator : notes.txt", _NO_FILES),
        ("rg --field-context-separator : notes.txt", _NO_FILES),
        ("rg --hyperlink-format x notes.txt", _NO_FILES),
        ("rg --generate man notes.txt", _NO_FILES),
        ("rg -j 1 notes.txt", _NO_FILES),
        # rg takes no shortened names and refuses names it does not know
        ("rg --max-dep 9 x notes.txt", "rg: rg does not take the option --max-dep"),
        ("rg --colour=never x notes.txt", "rg: rg does not take the option --colour=never"),
        ("rg -k x notes.txt", "rg: rg does not take the option -k"),
        ("rg -i5 x notes.txt", "rg: rg does not take the option -i5"),
    ],
)
def test_rg_that_may_search_a_folder_asks(ws: Path, command: str, reason: str) -> None:
    verdict = _verdict(ws, command)
    assert (verdict.kind, verdict.reason) == ("reject", reason)


@pytest.mark.parametrize(
    "command",
    [
        "rg x notes.txt",
        "rg -e x notes.txt",
        "rg -ie x notes.txt",
        "rg -e=x notes.txt",
        # rg reads -f= as an empty file name, fails on it and searches nothing
        "rg -f= notes.txt",
        "rg -d 9 x notes.txt",
        "rg -d9 x notes.txt",
        "rg --max-depth=9 x notes.txt",
        "rg --no-heading -n x notes.txt",
        "rg --files notes.txt",
        "rg -l --files notes.txt",
        "rg --json --files notes.txt",
        # --no-json leaves only the JSON mode
        "rg --files --no-json notes.txt",
        "rg - notes.txt",
        "rg -- -x notes.txt",
    ],
)
def test_rg_that_names_its_files_runs(ws: Path, command: str) -> None:
    assert _reads(ws, command) == {"notes.txt"}


@pytest.mark.parametrize(
    "command",
    ["rg -f=keys/list notes.txt", "rg -if=keys/list notes.txt", "rg -f keys/list notes.txt"],
)
def test_rg_reads_the_file_after_an_equals_sign(ws: Path, command: str) -> None:
    assert _reads(ws, command) == {"keys/list", "notes.txt"}


def test_grep_keeps_the_equals_sign_in_the_file_name(ws: Path) -> None:
    assert _reads(ws, "grep -f=keys/list notes.txt") == {"=keys/list", "notes.txt"}


def test_rg_names_a_secret_file_after_an_equals_sign(ws: Path) -> None:
    verdict = _verdict(ws, "rg -f=.env notes.txt")
    assert verdict.kind == "secret"
    assert ".env" in verdict.paths


_SEVERAL = "glob that the shell makes several words"


@pytest.mark.parametrize(
    "command",
    [
        # keys/* is keys/list keys/x.txt, and grep reads keys/x.txt as a file
        "grep -v -e keys/* notes.txt",
        "grep -ve keys/* notes.txt",
        "grep -v keys/* notes.txt",
        "egrep -v keys/* notes.txt",
        "grep -v -e keys/[lx]* notes.txt",
        "grep -v -e x --label keys/* notes.txt",
        "grep -v -e x --exclude keys/* notes.txt",
        "grep -v -e x notes.txt --label keys/*",
        "grep -v -f keys/* notes.txt",
        "rg -v keys/* notes.txt",
        "rg -v -e keys/* notes.txt",
        "rg -v -e x -r keys/* notes.txt",
        "rg -v x notes.txt -r keys/*",
        "rg -v -f keys/* notes.txt",
    ],
)
def test_a_glob_that_becomes_several_words_asks(ws: Path, command: str) -> None:
    verdict = _verdict(ws, command)
    assert verdict.kind == "reject"
    assert _SEVERAL in verdict.reason


@pytest.mark.parametrize(
    ("command", "reads"),
    [
        # A glob that matches one name becomes that name, which is still the pattern
        ("grep -v -e keys/l* notes.txt", {"notes.txt"}),
        ("grep -v keys/l* notes.txt", {"notes.txt"}),
        ("rg -v keys/l* notes.txt", {"notes.txt"}),
        ("rg -v -e x -r keys/l* notes.txt", {"notes.txt"}),
        ("grep -v -e zz* notes.txt", {"notes.txt"}),
        ("grep -v -f keys/l* notes.txt", {"keys/list", "notes.txt"}),
    ],
)
def test_a_glob_that_stays_one_word_runs(ws: Path, command: str, reads: set[str]) -> None:
    assert _verdict(ws, command).kind == "allow"
    assert _reads(ws, command) == reads


def test_a_secret_name_a_glob_matches_is_still_named(ws: Path) -> None:
    (ws / "keys" / "server.key").write_text(f"{SECRET}\n", encoding="utf-8")
    verdict = _verdict(ws, "grep -v -e keys/* notes.txt")
    assert verdict.kind == "secret"
    assert "keys/server.key" in verdict.paths
    # The names go to the path rules too, so a Deny rule still refuses the command
    assert {"keys/list", "keys/x.txt"} <= _reads(ws, "grep -v -e keys/* notes.txt")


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


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("command", ["rg -e TOP . notes.txt", "rg -d 9 TOP"])
async def test_rg_that_searches_the_workspace_asks(
    ws: Path, mode: PermissionMode, command: str
) -> None:
    prompter = _Capture()
    block = await _run(ws, _policy(mode), command, prompter)
    assert prompter.calls == [command]
    assert SECRET not in block.output


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize(
    "command",
    ["grep -v -e keys/* notes.txt", "grep -v keys/* notes.txt", "rg -v keys/* notes.txt"],
)
async def test_a_glob_in_the_pattern_does_not_pass_a_deny_rule(
    ws: Path, mode: PermissionMode, command: str
) -> None:
    prompter = _Capture()
    block = await _run(ws, _policy(mode, "Deny"), command, prompter)
    assert prompter.calls == [command]
    assert SECRET not in block.output


@pytest.mark.parametrize("mode", MODES)
async def test_a_deny_rule_refuses_a_glob_that_also_names_a_secret(
    ws: Path, mode: PermissionMode
) -> None:
    (ws / "keys" / "server.key").write_text(f"{SECRET}\n", encoding="utf-8")
    prompter = _Capture()
    block = await _run(ws, _policy(mode, "Deny"), "grep -v -e keys/* notes.txt", prompter)
    assert prompter.calls == []
    assert f"deny rule: {RULE}" in block.output
    assert SECRET not in block.output


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize(
    "command",
    ["rg -v box/* notes.txt", "rg -v -e box/* notes.txt", "rg -v -e x -r box/* notes.txt"],
)
async def test_rg_asks_before_a_glob_makes_a_folder_an_operand(
    ws: Path, mode: PermissionMode, command: str
) -> None:
    (ws / "box" / "sub").mkdir(parents=True)
    (ws / "box" / "a.txt").write_text("a\n", encoding="utf-8")
    (ws / "box" / "sub" / "server.key").write_text("BOX-KEY-1\n", encoding="utf-8")
    prompter = _Capture()
    block = await _run(ws, _policy(mode), command, prompter)
    assert prompter.calls == [command]
    assert "BOX-KEY-1" not in block.output
