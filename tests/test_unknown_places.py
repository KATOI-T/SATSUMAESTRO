"""守りの検査が、コマンドから決められない場所（find -execdir の中・cd - の後など）を読む。"""

from __future__ import annotations

from pathlib import Path

import pytest

from satsumaestro.security import deletion_guard, state_write_guard


@pytest.fixture
def ws(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.delenv("CDPATH", raising=False)
    monkeypatch.setenv("SATSUMA_CONFIG_HOME", str(tmp_path / "config"))
    work = tmp_path / "work"
    (work / ".satsuma").mkdir(parents=True)
    (work / ".satsuma" / "policy.md").write_text("rules\n")
    (work / "src").mkdir()
    (work / "src" / "file").write_text("x\n")
    (work / "sub" / "x").mkdir(parents=True)
    return work


@pytest.mark.parametrize(
    "command",
    [
        "find src -type f -execdir sh -c 'rm -rf ../.satsuma' ';'",
        "find src -type f -okdir sh -c 'rm -rf ../.satsuma' ';'",
        "find src -type f -execdir sh -c 'cd ..; rm -rf .satsuma' ';'",
        "find src -type f -execdir nice sh -c 'rm -rf ../.satsuma' ';'",
        "find src -execdir rm -rf . ';'",
        "cd /tmp; find {ws}/src -execdir rm -rf .satsuma ';'",
        'cd "$X"; rm -rf ../.satsuma',
        'cd "$X"; rm -rf .SATSUMA',
        'cd "$X"; rm -rf .sats*',
        'cd "$X"; rm -rf work/.satsuma',
        'cd "$X"; find . -delete',
        'cd "$X"; find .. -delete',
        "cd /tmp; cd -; rm -rf .satsuma",
        "CDPATH={ws}/sub cd x; rm -rf ../../.satsuma",
        "pushd sub; rm -rf ../.satsuma",
        "pushd /tmp; popd; rm -rf .satsuma",
        "pushd /tmp; pushd; rm -rf .satsuma",
        "cd sub /tmp; rm -rf ../.satsuma",
    ],
)
def test_deletions_read_from_a_place_the_command_does_not_name_are_refused(
    ws: Path, command: str
) -> None:
    assert deletion_guard.check_bash(command.format(ws=ws), ws) is not None


@pytest.mark.parametrize(
    "command",
    [
        "find src -type f -execdir sh -c 'cd ..; echo x > .satsuma/policy.md' ';'",
        'cd "$X"; echo x > .satsuma/policy.md',
        'cd "$X"; cp a .satsuma/policy.md',
        "cd /tmp; cd -; echo x > .satsuma/policy.md",
        "pushd sub; echo x > ../.satsuma/policy.md",
        "pushd /tmp; popd; touch .satsuma/policy.md",
        'cd "$X"; find . -name policy.md -exec sed -i "" s/a/b/ {} +',
    ],
)
def test_writes_read_from_a_place_the_command_does_not_name_are_refused(
    ws: Path, command: str
) -> None:
    assert state_write_guard.check_bash(command, ws) is not None


@pytest.mark.parametrize(
    "command",
    [
        'cd "$X"; rm -rf build',
        'for d in src sub; do (cd "$d" && rm -rf build); done',
        'cd "$X" && find . -name "*.pyc" -delete',
        "pushd sub && make && popd && rm -rf build",
        "pushd -n /tmp; cd sub; rm -rf ../x",
        "cd - && echo x > out.txt",
        "find src -execdir rm -rf {} +",
    ],
)
def test_ordinary_commands_in_a_place_the_command_does_not_name_still_run(
    ws: Path, command: str
) -> None:
    assert deletion_guard.check_bash(command, ws) is None
    assert state_write_guard.check_bash(command, ws) is None


def test_exec_runs_the_command_where_find_was_started(ws: Path) -> None:
    command = "find src -type f -exec sh -c 'rm -rf ../.satsuma' ';'"
    assert deletion_guard.check_bash(command, ws) is None


def test_the_refusal_says_the_directory_is_not_named(ws: Path) -> None:
    reason = deletion_guard.check_bash('cd "$X"; rm -rf ../x', ws)
    assert reason is not None and "does not name" in reason


def test_cdpath_in_the_environment_leaves_a_bare_cd_target_unknown(
    ws: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert deletion_guard.check_bash("cd sub; rm -rf ../x", ws) is None
    monkeypatch.setenv("CDPATH", "/tmp")
    assert deletion_guard.check_bash("cd sub; rm -rf ../x", ws) is not None
    assert deletion_guard.check_bash("cd ./sub; rm -rf ../x", ws) is None
