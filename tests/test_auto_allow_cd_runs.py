"""The auto-allow check does not rely on a cd that the shell may not run."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from satsumaestro.config.models import PermissionConfig, RuntimeConfig
from satsumaestro.security.auto_allow import AutoAllowVerdict, SecretMatcher, evaluate_auto_allow
from satsumaestro.security.enforcer import PermissionMode
from satsumaestro.security.jail import WorkspaceJail
from satsumaestro.security.policy import PermissionPolicy
from satsumaestro.security.policy_markdown import parse_policy_markdown
from tests.test_auto_allow_policy_paths import MODES, _Capture, _policy, _run

OUTSIDE = "OUTSIDE-24680"
INNER = "INNER-FILE-13579"
RULE = "* when path glob:a/x.txt"
SHELLS = [sh for sh in ("bash", "sh", "dash", "zsh") if shutil.which(sh)]

# The redirection fails, so the shell does not run the cd and stays in the workspace root
REDIRECTED = [
    "cd a/b < missing; cd ..; cat notes.txt",
    "< missing cd a/b; cd ..; cat notes.txt",
    "cd a/b >&9; cd ..; cat notes.txt",
    "cd a/b 2>&9; cd ..; cat notes.txt",
]
# The first command fails, so the cd after && is skipped and the rest runs in the workspace root
SKIPPED = [
    "ls nope && cd a/b; cd ..; cat notes.txt",
    "cat nope | cat && ls nope && cd a/b; cd ..; cat notes.txt",
    "ls nope || ls nope && cd a/b; cd ..; cat notes.txt",
]
# The cd to b does not run, so the shell reads a/x.txt where the check would look for a/b/x.txt
STAYS_IN_A = [
    "cd a && ls nope && cd b; cat x.txt",
    "cd a && ls nope && cd b && pwd; cat x.txt",
    "cd a && ls nope && cd b && cat x.txt || cat x.txt",
    "cd a && ls nope && cd b && pwd | cat; cat x.txt",
    "cd a; cd b < missing; cat x.txt",
]


@pytest.fixture
def ws(tmp_path: Path) -> Path:
    """作業場所 ``ws`` と、その隣（作業場所の外）の ``notes.txt`` を置く。"""
    root = tmp_path / "ws"
    for folder in ("a/b", "docs"):
        (root / folder).mkdir(parents=True)
    (root / "notes.txt").write_text("notes\n", encoding="utf-8")
    (root / "x.txt").write_text("top\n", encoding="utf-8")
    (root / "docs" / "x.txt").write_text("doc\n", encoding="utf-8")
    (root / "docs" / ".env").write_text("KEY=1\n", encoding="utf-8")
    (root / "a" / "x.txt").write_text(f"{INNER}\n", encoding="utf-8")
    (root / "a" / "b" / "x.txt").write_text("b\n", encoding="utf-8")
    (tmp_path / "notes.txt").write_text(f"{OUTSIDE}\n", encoding="utf-8")
    return root


def _verdict(ws: Path, command: str) -> AutoAllowVerdict:
    secrets = SecretMatcher.from_config(PermissionConfig())
    return evaluate_auto_allow(command, jail=WorkspaceJail(ws), secrets=secrets, env={})


def _no_rules(mode: PermissionMode) -> PermissionPolicy:
    return parse_policy_markdown(f"---\nmode: {mode.value}\n---\n").policy


def _shell_output(shell: str, command: str, ws: Path) -> str:
    done = subprocess.run([shell, "-c", command], cwd=ws, capture_output=True, text=True)
    return done.stdout


@pytest.mark.posix_only
@pytest.mark.parametrize("shell", SHELLS)
@pytest.mark.parametrize("command", [*REDIRECTED, *SKIPPED])
def test_the_shell_reads_outside_when_the_cd_does_not_run(
    ws: Path, shell: str, command: str
) -> None:
    assert OUTSIDE in _shell_output(shell, command, ws)


@pytest.mark.posix_only
@pytest.mark.parametrize("shell", SHELLS)
@pytest.mark.parametrize("command", STAYS_IN_A)
def test_the_shell_reads_from_the_place_before_the_cd_that_does_not_run(
    ws: Path, shell: str, command: str
) -> None:
    assert INNER in _shell_output(shell, command, ws)


@pytest.mark.parametrize(
    "command",
    [
        *REDIRECTED,
        "cd docs < notes.txt && cat x.txt",
        "cd docs > /dev/null && cat x.txt",
        "cd docs 2>/dev/null; cat x.txt",
        "cd docs 2>&1 && cat x.txt",
        "ls && cd docs < notes.txt",
    ],
)
def test_a_cd_with_a_redirection_asks(ws: Path, command: str) -> None:
    v = _verdict(ws, command)
    assert (v.kind, v.reason) == ("reject", "cd: cd with a redirection")


@pytest.mark.parametrize(
    "command",
    [
        *SKIPPED,
        *STAYS_IN_A[:4],
        "ls && cd docs; cat x.txt",
        "ls && cd docs && pwd; cat x.txt",
        "ls && cd docs && cat x.txt || cat x.txt",
        "ls && cd docs && pwd | cat; cat x.txt",
        "cat x.txt && cd docs && cat x.txt; cat x.txt",
        "ls && cd docs && cd ..; cat x.txt",
        "ls && cd docs && ls; pwd; cat x.txt",
        "cd docs && ls && cd ..; cat x.txt",
    ],
)
def test_a_cd_that_may_be_skipped_asks_when_later_commands_run_anyway(
    ws: Path, command: str
) -> None:
    v = _verdict(ws, command)
    assert v.kind == "reject" and v.reason.startswith("cd: cd after && may not run: "), v


def test_the_reason_names_the_cd_that_may_be_skipped(ws: Path) -> None:
    v = _verdict(ws, "cd a && ls && cd b && ls; cat x.txt")
    assert v.reason == "cd: cd after && may not run: b"
    v = _verdict(ws, "ls && cd a && cd b; cat x.txt")
    assert v.reason == "cd: cd after && may not run: a"


@pytest.mark.parametrize(
    ("command", "opened"),
    [
        ("cd docs && cat x.txt", "docs/x.txt"),
        ("cd docs; cat x.txt", "docs/x.txt"),
        ("ls && cd docs && cat x.txt", "docs/x.txt"),
        ("ls && cd docs && ls && cat x.txt", "docs/x.txt"),
        ("ls && cd docs && cat x.txt | head -n 1", "docs/x.txt"),
        ("ls | cat && cd docs && cat x.txt", "docs/x.txt"),
        ("ls || pwd && cd docs && cat x.txt", "docs/x.txt"),
        ("ls && cd docs && cat x.txt;", "docs/x.txt"),
        ("cd docs && ls; cat x.txt", "docs/x.txt"),
        ("cd docs && ls || cat x.txt", "docs/x.txt"),
        ("cd a && cd b; cat ../x.txt", "a/x.txt"),
        ("ls; cd docs; cat x.txt", "docs/x.txt"),
        ("ls && pwd; cd docs; cat x.txt", "docs/x.txt"),
        ("ls nope 2>&1 && pwd; cd docs && cat x.txt; cat x.txt", "docs/x.txt"),
        ("cat < x.txt; cd docs; cat x.txt", "docs/x.txt"),
        ("ls > /dev/null; cd docs && cat x.txt 2>&1", "docs/x.txt"),
    ],
)
def test_a_cd_the_later_commands_can_rely_on_still_runs_without_asking(
    ws: Path, command: str, opened: str
) -> None:
    v = _verdict(ws, command)
    assert v.kind == "allow", v
    assert str(ws.resolve() / opened) in {resolved for _, resolved in v.reads}


@pytest.mark.parametrize(
    "command",
    [
        "cd docs > /dev/null && cat .env",
        "cd docs < x.txt; cat .env",
        "ls && cd docs; cat .env",
        "ls && cd docs && pwd || cat .env",
    ],
)
def test_a_secret_file_after_such_a_cd_is_still_named(ws: Path, command: str) -> None:
    v = _verdict(ws, command)
    assert (v.kind, v.paths) == ("secret", ("docs/.env",))


@pytest.mark.parametrize("command", ["cd docs > /dev/null && cat .env", "ls && cd docs; cat .env"])
async def test_secret_access_deny_still_denies_after_such_a_cd(ws: Path, command: str) -> None:
    prompter = _Capture()
    config = RuntimeConfig(max_iterations=1, permission=PermissionConfig(secret_access="deny"))
    policy = _no_rules(PermissionMode.WORKSPACE_WRITE)
    block = await _run(ws, policy, command, prompter, config)
    assert prompter.calls == []
    assert block.is_error and "secret file access denied" in block.output


def test_a_cd_at_the_end_of_a_list_runs_without_asking(ws: Path) -> None:
    assert _verdict(ws, "ls && cd docs").kind == "allow"
    assert _verdict(ws, "ls && cd docs;").kind == "allow"


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("command", [*REDIRECTED, *SKIPPED])
async def test_a_read_after_a_cd_that_may_not_run_asks(
    ws: Path, mode: PermissionMode, command: str
) -> None:
    prompter = _Capture()
    block = await _run(ws, _no_rules(mode), command, prompter)
    assert prompter.calls == [command]
    assert block.is_error and OUTSIDE not in block.output


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("command", STAYS_IN_A)
async def test_a_file_under_a_deny_rule_is_not_read_past_a_cd_that_does_not_run(
    ws: Path, mode: PermissionMode, command: str
) -> None:
    # The rule matches neither the word as written nor the file the check would look for
    prompter = _Capture()
    block = await _run(ws, _policy(mode, "Deny", RULE), command, prompter)
    assert prompter.calls == [command]
    assert block.is_error and INNER not in block.output


@pytest.mark.parametrize("mode", MODES)
async def test_a_read_after_a_cd_that_runs_is_still_auto_allowed(
    ws: Path, mode: PermissionMode
) -> None:
    prompter = _Capture()
    block = await _run(ws, _no_rules(mode), "ls && cd docs && cat x.txt", prompter)
    assert prompter.calls == []
    assert not block.is_error and "doc" in block.output
