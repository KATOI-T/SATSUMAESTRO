"""The auto-allow check reads the paths in a git command from where git reads them."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from satsumaestro.config.models import PermissionConfig
from satsumaestro.security.auto_allow import AutoAllowVerdict, SecretMatcher, evaluate_auto_allow
from satsumaestro.security.enforcer import PermissionMode
from satsumaestro.security.jail import WorkspaceJail
from satsumaestro.security.policy import PermissionPolicy
from satsumaestro.security.policy_markdown import parse_policy_markdown
from tests.test_auto_allow_policy_paths import MODES, _Capture, _policy, _run

SECRET = "GIT-SECRET-12345"
OUTSIDE = "OUTSIDE-67890"
FILE_RULE = "* when path glob:secrets/x.txt"
DIR_RULE = "* when path glob:secrets/**"
NESTED_RULE = "* when path glob:sub/secrets/**"


@pytest.fixture(autouse=True)
def _no_user_git_config(monkeypatch: pytest.MonkeyPatch) -> None:
    """利用者の git の設定（全体・システム・環境変数）を混ぜない。"""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for name in ("GIT_CONFIG_COUNT", "GIT_DIR", "GIT_WORK_TREE"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def ws(tmp_path: Path) -> Path:
    """作業場所 ``ws`` と、その隣（作業場所の外）のファイルを置く。"""
    root = tmp_path / "ws"
    for folder in ("a/b", "docs", "secrets", "sub/deep", "sub/secrets"):
        (root / folder).mkdir(parents=True)
    (root / "notes.txt").write_text("notes\n", encoding="utf-8")
    (root / "docs" / "a.md").write_text("doc\n", encoding="utf-8")
    (root / "secrets" / "x.txt").write_text(f"{SECRET}-1\n", encoding="utf-8")
    (root / "sub" / "secrets" / "x.txt").write_text(f"{SECRET}-1\n", encoding="utf-8")
    (root / "sub" / "deep" / "f.txt").write_text("deep\n", encoding="utf-8")
    (tmp_path / "notes.txt").write_text(f"{OUTSIDE}-notes\n", encoding="utf-8")
    (tmp_path / "other.txt").write_text(f"{OUTSIDE}-other\n", encoding="utf-8")
    return root


def _git(*args: str, cwd: Path) -> None:
    identity = ("-c", "user.name=t", "-c", "user.email=t@example.com")
    subprocess.run(["git", *identity, *args], cwd=cwd, check=True, capture_output=True)


def _repository(top: Path, *changed: Path) -> None:
    """``top`` をリポジトリにして今の中身をコミットし、``changed`` を書き換えて差分を作る。"""
    _git("init", "-q", cwd=top)
    _git("add", "-A", cwd=top)
    _git("commit", "-qm", "one", cwd=top)
    for path in changed:
        path.write_text(f"{SECRET}-2\n", encoding="utf-8")


def _no_rules(mode: PermissionMode) -> PermissionPolicy:
    return parse_policy_markdown(f"---\nmode: {mode.value}\n---\n").policy


def _verdict(ws: Path, command: str) -> AutoAllowVerdict:
    secrets = SecretMatcher.from_config(PermissionConfig())
    return evaluate_auto_allow(command, jail=WorkspaceJail(ws), secrets=secrets)


def _opened(ws: Path, command: str) -> set[str]:
    """自動許可が ``command`` の開く先として控えたパス（作業場所からの相対）。"""
    verdict = _verdict(ws, command)
    assert verdict.kind == "allow", verdict.reason
    return {Path(resolved).relative_to(ws.resolve()).as_posix() for _, resolved in verdict.reads}


READS_FROM_THE_DIRECTORY_OF_C = [
    "git -C secrets diff -- x.txt",
    "git --no-pager -C secrets diff x.txt",
    "git -C secrets show HEAD:./x.txt",
    "cd docs && git -C .. -C secrets diff -- x.txt",
]


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("command", READS_FROM_THE_DIRECTORY_OF_C)
async def test_a_deny_rule_denies_a_path_git_reads_from_the_directory_of_c(
    ws: Path, mode: PermissionMode, command: str
) -> None:
    _repository(ws, ws / "secrets" / "x.txt")
    prompter = _Capture()
    block = await _run(ws, _policy(mode, "Deny", FILE_RULE), command, prompter)
    assert prompter.calls == []
    assert block.is_error
    assert f"deny rule: {FILE_RULE}" in block.output
    assert SECRET not in block.output


async def test_an_ask_rule_asks_before_a_path_git_reads_from_the_directory_of_c(ws: Path) -> None:
    _repository(ws, ws / "secrets" / "x.txt")
    prompter = _Capture()
    command = "git -C secrets diff -- x.txt"
    policy = _policy(PermissionMode.WORKSPACE_WRITE, "Ask", FILE_RULE)
    block = await _run(ws, policy, command, prompter)
    assert prompter.calls == [command]
    assert f"ask rule: {FILE_RULE}" in (prompter.warnings[0] or "")
    assert SECRET not in block.output


READS_IN_A_NESTED_REPOSITORY = [
    "cd sub/deep && git show HEAD:secrets/x.txt",
    "cd sub/deep && git show :secrets/x.txt",
    "cd sub/deep && git diff -- ':(top)secrets/x.txt'",
    "git -C sub/deep show HEAD:secrets/x.txt",
    "git -C sub show HEAD:secrets/x.txt",
    "git -C sub diff -- secrets/x.txt",
]


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("command", READS_IN_A_NESTED_REPOSITORY)
async def test_a_deny_rule_denies_a_path_read_from_the_top_of_a_nested_repository(
    ws: Path, mode: PermissionMode, command: str
) -> None:
    _repository(ws / "sub", ws / "sub" / "secrets" / "x.txt")
    prompter = _Capture()
    block = await _run(ws, _policy(mode, "Deny", NESTED_RULE), command, prompter)
    assert prompter.calls == []
    assert block.is_error
    assert f"deny rule: {NESTED_RULE}" in block.output
    assert SECRET not in block.output


READS_FROM_A_TOP_ABOVE_THE_WORKSPACE = [
    "git show HEAD:ws/secrets/x.txt",
    "git diff -- ':(top)ws/secrets/x.txt'",
    "cd docs && git show HEAD:ws/secrets/x.txt",
]


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("command", READS_FROM_A_TOP_ABOVE_THE_WORKSPACE)
async def test_a_deny_rule_denies_a_path_read_from_a_top_above_the_workspace(
    ws: Path, mode: PermissionMode, command: str
) -> None:
    _repository(ws.parent, ws / "secrets" / "x.txt")
    prompter = _Capture()
    block = await _run(ws, _policy(mode, "Deny", DIR_RULE), command, prompter)
    assert prompter.calls == []
    assert block.is_error
    assert f"deny rule: {DIR_RULE}" in block.output
    assert SECRET not in block.output


@pytest.mark.parametrize(
    "command",
    [
        "git show HEAD:ws/notes.txt",
        # A file of the repository that lies outside the workspace is read as before
        "git show HEAD:notes.txt",
        "git log --oneline -- docs/a.md",
    ],
)
async def test_other_paths_of_a_repository_above_the_workspace_still_run(
    ws: Path, command: str
) -> None:
    _repository(ws.parent)
    prompter = _Capture()
    policy = _policy(PermissionMode.WORKSPACE_WRITE, "Deny", DIR_RULE)
    block = await _run(ws, policy, command, prompter)
    assert prompter.calls == []
    assert not block.is_error


def test_a_path_is_read_from_the_place_git_reads_it_from(ws: Path) -> None:
    _repository(ws)
    assert "secrets/x.txt" in _opened(ws, "git -C secrets diff -- x.txt")
    assert "sub/secrets/x.txt" in _opened(ws, "git -C sub -C secrets diff -- x.txt")
    # rev:path is read from the top of the repository, and from here when it starts with ./
    assert "notes.txt" in _opened(ws, "cd docs && git show HEAD:notes.txt")
    assert "notes.txt" in _opened(ws, "cd docs && git show :0:notes.txt")
    assert "notes.txt" not in _opened(ws, "cd docs && git show HEAD:./notes.txt")
    assert "notes.txt" in _opened(ws, "cd docs && git show HEAD:../notes.txt")
    # A pathspec is read from the top only with the top magic word
    assert "notes.txt" in _opened(ws, "cd docs && git diff -- ':(top)notes.txt'")
    assert "notes.txt" in _opened(ws, "cd docs && git diff -- ':(icase,top)notes.txt'")
    assert "notes.txt" not in _opened(ws, "cd docs && git diff -- ':(icase)notes.txt'")
    assert "notes.txt" not in _opened(ws, "cd docs && git diff -- notes.txt")


def test_the_top_is_the_nearest_repository(ws: Path) -> None:
    _repository(ws / "sub")
    _repository(ws)
    opened = _opened(ws, "cd sub/deep && git show HEAD:secrets/x.txt")
    assert "sub/secrets/x.txt" in opened
    assert "secrets/x.txt" not in opened


def test_without_a_repository_nothing_is_read_from_a_top(ws: Path) -> None:
    assert "notes.txt" not in _opened(ws, "cd docs && git show HEAD:notes.txt")


def test_a_path_git_reads_elsewhere_is_not_read_from_the_shell_place(ws: Path) -> None:
    _repository(ws)
    opened = _opened(ws, "cd docs && git show HEAD:notes.txt")
    assert "notes.txt" in opened
    assert "docs/notes.txt" not in opened
    opened = _opened(ws, "cd a && git -C .. log -- notes.txt")
    assert "notes.txt" in opened
    assert "a/notes.txt" not in opened
    opened = _opened(ws, "git -C a -C b log -- f.txt")
    assert {"a", "a/b", "a/b/f.txt"} <= opened
    assert "b" not in opened
    assert "f.txt" not in opened
    opened = _opened(ws, "cd docs && git diff -- ':(top)notes.txt'")
    assert "notes.txt" in opened
    assert "docs/notes.txt" not in opened


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize(
    ("command", "rule"),
    [
        ("cd docs && git show HEAD:secrets/x.txt", "* when path glob:docs/secrets/**"),
        ("cd a && git -C .. log -p -- notes.txt", "* when path glob:a/notes.txt"),
        ("cd a && git -C .. show HEAD:./notes.txt", "* when path glob:a/notes.txt"),
        ("cd docs && git diff -- ':(top)notes.txt'", "* when path glob:docs/notes.txt"),
    ],
)
async def test_a_deny_rule_for_a_path_git_does_not_read_lets_git_run(
    ws: Path, mode: PermissionMode, command: str, rule: str
) -> None:
    _repository(ws)
    prompter = _Capture()
    block = await _run(ws, _policy(mode, "Deny", rule), command, prompter)
    assert prompter.calls == []
    assert not block.is_error
    assert "deny rule" not in block.output


@pytest.fixture
def sibling(ws: Path) -> Path:
    """作業場所の隣のリポジトリ（コミットした中身と、その後の書き換え）。"""
    repo = ws.parent / "sibling"
    repo.mkdir()
    (repo / "s.txt").write_text(f"{OUTSIDE}-1\n", encoding="utf-8")
    _git("init", "-q", cwd=repo)
    _git("add", "-A", cwd=repo)
    _git("commit", "-qm", "one", cwd=repo)
    (repo / "s.txt").write_text(f"{OUTSIDE}-2\n", encoding="utf-8")
    return repo


LEAVES_THE_WORKSPACE_THROUGH_C = [
    "cd a && git -C .. -C .. status",
    "cd a && git -C .. -C .. diff --no-index notes.txt other.txt",
    "cd a && git -C .. -C .. -C sibling log -p",
    "cd a && git -C .. -C .. -C sibling show HEAD:s.txt",
    "cd a/b && git -C .. -C .. -C .. -C sibling diff",
]


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("command", LEAVES_THE_WORKSPACE_THROUGH_C)
async def test_git_that_leaves_the_workspace_through_c_asks(
    ws: Path, sibling: Path, mode: PermissionMode, command: str
) -> None:
    prompter = _Capture()
    block = await _run(ws, _no_rules(mode), command, prompter)
    assert prompter.calls == [command]
    assert OUTSIDE not in block.output


@pytest.mark.parametrize(
    "command",
    [
        "git -C a status",
        "git -C a -C b status",
        "cd a && git -C .. status",
        "cd a && git -C b -C .. status",
        "git -C doc* status",
    ],
)
async def test_git_that_stays_in_the_workspace_through_c_still_runs(ws: Path, command: str) -> None:
    _repository(ws)
    prompter = _Capture()
    block = await _run(ws, _no_rules(PermissionMode.WORKSPACE_WRITE), command, prompter)
    assert prompter.calls == []
    assert not block.is_error


def test_the_reason_names_the_c_that_cannot_be_followed(ws: Path) -> None:
    outside = _verdict(ws, "cd a && git -C .. -C .. status")
    assert (outside.kind, outside.reason) == ("reject", "outside workspace: ..")
    # The shell hands git every match, so the directory is not known
    several = _verdict(ws, "git -C s* status")
    assert (several.kind, several.reason) == ("reject", "git -C does not name one directory: s*")
