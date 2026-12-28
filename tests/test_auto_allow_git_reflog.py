"""The auto-allow check takes git reflog as a read only where git reads the record."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from satsumaestro.config.models import PermissionConfig, RuntimeConfig
from satsumaestro.security import state_write_guard
from satsumaestro.security.enforcer import PermissionMode
from tests.test_auto_allow_git_places import _git, _no_rules, _verdict
from tests.test_auto_allow_policy_paths import MODES, _Capture, _run

REFUSAL = "git reflog with non-listing arguments"


@pytest.fixture(autouse=True)
def _no_user_git_config(monkeypatch: pytest.MonkeyPatch) -> None:
    """利用者の git の設定（全体・システム・環境変数）を混ぜない。"""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for name in ("GIT_CONFIG_COUNT", "GIT_DIR", "GIT_WORK_TREE"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def ws(tmp_path: Path) -> Path:
    """コミットが 2 つあり、reflog に 2 行あるリポジトリの作業場所。"""
    root = tmp_path / "ws"
    (root / "sub").mkdir(parents=True)
    (root / "notes.txt").write_text("one\n", encoding="utf-8")
    _git("init", "-q", cwd=root)
    _git("add", "-A", cwd=root)
    _git("commit", "-qm", "one", cwd=root)
    (root / "notes.txt").write_text("two\n", encoding="utf-8")
    _git("commit", "-qam", "two", cwd=root)
    return root


def _record(ws: Path) -> list[str]:
    """``ws`` の HEAD の reflog の行。"""
    ran = subprocess.run(["git", "reflog"], cwd=ws, capture_output=True, text=True, check=True)
    return ran.stdout.splitlines()


def _has(subcommand: str, ws: Path) -> bool:
    """この機械の git の reflog に ``subcommand`` があるか。"""
    ran = subprocess.run(["git", "reflog", "-h"], cwd=ws, capture_output=True, text=True)
    return f"git reflog {subcommand}" in ran.stdout + ran.stderr


WRITES = [
    "git reflog expire --expire=now --all",
    "git reflog delete HEAD@{0}",
    "git reflog drop --all",
    "git reflog drop HEAD",
    "git reflog drop",
    "git reflog write refs/heads/main HEAD~1 HEAD note",
    "git --no-pager reflog drop --all",
    "git -C sub reflog drop --all",
    "cd sub && git reflog drop --all",
]


@pytest.mark.parametrize("command", WRITES)
def test_a_subcommand_that_changes_the_record_asks(ws: Path, command: str) -> None:
    verdict = _verdict(ws, command)
    assert (verdict.kind, verdict.reason) == ("reject", REFUSAL)


@pytest.mark.parametrize(
    "command",
    [
        "git reflog -n 1 drop",
        "git reflog show drop",
        "git reflog --date=iso write",
        "git reflog show -n 1 expire",
        "git reflog HEAD delete",
    ],
)
def test_the_name_of_such_a_subcommand_asks_at_any_place(ws: Path, command: str) -> None:
    assert _verdict(ws, command).kind == "reject"


@pytest.mark.parametrize(
    "command",
    [
        # git takes the first word for a subcommand when it has one of that name
        "git reflog main",
        "git reflog stash",
        "git reflog prune --all",
        "git reflog gc",
        "git reflog rewrite-all",
        "git reflog v2",
        # A later word does not make it a reading: git looks at the first
        "git reflog stash list",
        "git reflog gc show HEAD",
    ],
)
def test_a_first_word_that_may_be_a_subcommand_git_has_asks(ws: Path, command: str) -> None:
    verdict = _verdict(ws, command)
    assert (verdict.kind, verdict.reason) == ("reject", REFUSAL)


READS = [
    "git reflog",
    "git reflog show",
    "git reflog show HEAD",
    "git reflog show main",
    "git reflog show -n 2 main",
    "git reflog list",
    "git reflog exists refs/heads/main",
    "git reflog -n 5",
    "git reflog -n 5 main",
    "git reflog --date=iso",
    "git --no-pager reflog --date=iso main",
    "git reflog HEAD",
    "git reflog HEAD@{1}",
    "git reflog refs/heads/main",
    "git reflog origin/main",
    "git reflog v1.0",
    "git -C sub reflog show",
]


@pytest.mark.parametrize("command", READS)
def test_a_reflog_command_that_reads_the_record_runs(ws: Path, command: str) -> None:
    assert _verdict(ws, command).kind == "allow", _verdict(ws, command)


@pytest.mark.parametrize(
    "command",
    [
        "git reflog [e]* --expire=now --all",
        "git reflog e* --expire=now --all",
        "git reflog ?xpire --expire=now --all",
        "git reflog [d]* --all",
        "git reflog d??p",
        "git reflog [A-Z]rop --all",
        "git reflog *",
        "git reflog wr[i]te refs/heads/main HEAD~1 HEAD note",
        # Any name of the directory may be the first word, also one git has a subcommand for
        "git reflog H*",
        "git reflog [m]ain",
        "git reflog ma?n",
    ],
)
def test_a_glob_as_the_first_word_asks(ws: Path, command: str) -> None:
    verdict = _verdict(ws, command)
    assert (verdict.kind, verdict.reason) == ("reject", REFUSAL)


@pytest.mark.parametrize(
    "command",
    [
        "git reflog -n 1 [d]rop",
        "git reflog show e*",
        "git reflog show -n 1 *",
        "git reflog --date=iso dele?e",
    ],
)
def test_a_later_glob_that_may_be_such_a_name_asks(ws: Path, command: str) -> None:
    assert _verdict(ws, command).kind == "reject"


@pytest.mark.parametrize(
    "command",
    ["git reflog show m*", "git reflog show HEA?", "git reflog -n 2 [m]ain", "git reflog -[n] 2"],
)
def test_a_glob_that_cannot_be_such_a_name_past_the_first_word_runs(ws: Path, command: str) -> None:
    assert _verdict(ws, command).kind == "allow", _verdict(ws, command)


def test_the_check_does_not_need_the_name_in_the_directory(ws: Path) -> None:
    # The shell leaves the glob as written here, and a later command may still make the file
    assert not (ws / "expire").exists()
    assert _verdict(ws, "git reflog [e]* --expire=now --all").kind == "reject"


@pytest.mark.posix_only
def test_the_shell_makes_a_glob_the_subcommand(ws: Path) -> None:
    (ws / "expire").write_text("x\n", encoding="utf-8")
    assert len(_record(ws)) == 2
    subprocess.run(["/bin/sh", "-c", "git reflog [e]* --expire=now --all"], cwd=ws, check=True)
    assert _record(ws) == []


def test_git_drops_the_record(ws: Path) -> None:
    if not _has("drop", ws):
        pytest.skip("this git has no reflog drop")
    subprocess.run(["git", "reflog", "drop", "--all"], cwd=ws, check=True)
    assert _record(ws) == []


@pytest.mark.parametrize(
    "words",
    [
        ["HEAD"],
        ["-n", "1", "HEAD"],
        ["show", "HEAD"],
        ["exists", "HEAD"],
        ["DROP", "--all"],
        ["Expire", "--expire=now", "--all"],
        ["refs/heads/drop"],
    ],
)
def test_git_reads_the_record_for_the_words_the_check_lets_through(
    ws: Path, words: list[str]
) -> None:
    command = "git reflog " + " ".join(words)
    assert _verdict(ws, command).kind == "allow", _verdict(ws, command)
    subprocess.run(["git", "reflog", *words], cwd=ws, capture_output=True)
    assert len(_record(ws)) == 2


@pytest.mark.parametrize("mode", MODES)
async def test_dropping_the_record_shows_the_card(ws: Path, mode: PermissionMode) -> None:
    command = "git reflog drop --all"
    prompter = _Capture()
    await _run(ws, _no_rules(mode), command, prompter)
    assert prompter.calls == [command]
    assert len(_record(ws)) == 2


@pytest.mark.posix_only
@pytest.mark.parametrize("mode", MODES)
async def test_a_glob_the_shell_makes_a_subcommand_shows_the_card(
    ws: Path, mode: PermissionMode
) -> None:
    (ws / "expire").write_text("x\n", encoding="utf-8")
    command = "git reflog [e]* --expire=now --all"
    prompter = _Capture()
    await _run(ws, _no_rules(mode), command, prompter)
    assert prompter.calls == [command]
    assert len(_record(ws)) == 2


@pytest.mark.parametrize("mode", MODES)
async def test_reading_the_record_runs_without_the_card(ws: Path, mode: PermissionMode) -> None:
    prompter = _Capture()
    block = await _run(ws, _no_rules(mode), "git --no-pager reflog -n 2", prompter)
    assert prompter.calls == []
    assert "commit: two" in block.output


@pytest.fixture
def keyed(ws: Path) -> Path:
    """鍵のファイルと .env と状態ディレクトリも置いた作業場所。"""
    (ws / "keys").mkdir()
    (ws / "keys" / "server.key").write_text("key\n", encoding="utf-8")
    (ws / ".env").write_text("TOKEN=1\n", encoding="utf-8")
    (ws / ".satsuma").mkdir()
    (ws / ".satsuma" / "policy.md").write_text("---\n---\n", encoding="utf-8")
    return ws


@pytest.mark.parametrize(
    "command",
    [
        "git reflog main -p -- keys/server.key",
        "git reflog keys/s* -p",
        "git reflog -p -- keys/server.key drop",
        "git reflog drop keys/server.key",
        "git reflog [d]* keys/server.key",
        "git reflog .e*",
        "git -C keys reflog main -p -- server.key",
    ],
)
def test_a_secret_file_among_the_words_of_a_command_that_asks_still_counts(
    keyed: Path, command: str
) -> None:
    assert _verdict(keyed, command).kind == "secret"


@pytest.mark.parametrize(
    "command",
    [
        "git reflog main -p -- notes.txt",
        "git reflog n* -p",
        "git reflog -p -- notes.txt drop",
        "git reflog drop notes.txt",
    ],
)
def test_the_same_commands_ask_without_a_secret_file(keyed: Path, command: str) -> None:
    verdict = _verdict(keyed, command)
    assert (verdict.kind, verdict.reason) == ("reject", REFUSAL)


def test_a_word_outside_the_workspace_does_not_replace_the_reason(keyed: Path) -> None:
    verdict = _verdict(keyed, "git reflog main -p -- ../other.txt")
    assert (verdict.kind, verdict.reason) == ("reject", REFUSAL)


@pytest.mark.parametrize(
    "command",
    ["git reflog main -p -- .env", "git reflog .e*", "git reflog drop .env"],
)
def test_the_settings_file_confirmation_takes_these_for_reads(keyed: Path, command: str) -> None:
    assert state_write_guard.config_file_bash(command, keyed) is None


@pytest.mark.parametrize(
    "command",
    ["git reflog main -- .satsuma/policy.md", "git reflog drop .satsuma/policy.md"],
)
def test_the_state_write_check_takes_these_for_reads(keyed: Path, command: str) -> None:
    assert state_write_guard.check_bash(command, keyed) is None


@pytest.mark.parametrize("name", ["expire", "delete"])
def test_the_state_write_check_still_refuses_expire_and_delete(keyed: Path, name: str) -> None:
    assert state_write_guard.check_bash(f"git reflog {name} .satsuma/policy.md", keyed) is not None
    assert state_write_guard.config_file_bash(f"git reflog {name} .env", keyed) is not None


def test_the_first_word_of_another_subcommand_is_read_as_before(ws: Path) -> None:
    assert _verdict(ws, "git tag v1 -l").kind == "allow"


@pytest.mark.parametrize("mode", MODES)
async def test_secret_access_deny_refuses_a_secret_file_in_a_command_that_asks(
    keyed: Path, mode: PermissionMode
) -> None:
    prompter = _Capture()
    config = RuntimeConfig(max_iterations=1, permission=PermissionConfig(secret_access="deny"))
    command = "git reflog main -p -- keys/server.key"
    block = await _run(keyed, _no_rules(mode), command, prompter, config)
    assert prompter.calls == []
    assert "secret file access denied" in block.output
