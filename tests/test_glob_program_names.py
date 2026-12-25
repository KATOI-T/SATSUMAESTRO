"""The deletion and state-write checks read a glob command name as each program it may expand to."""

from __future__ import annotations

import os
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

from satsumaestro.engine.events import MessageStop, TextDelta, ToolUse
from satsumaestro.security import deletion_guard, self_invocation_guard, state_write_guard
from satsumaestro.security.command_words import CommandTooComplex
from satsumaestro.security.deletion_guard import PROHIBITED_DELETION_PREFIX, UnknownProgram
from satsumaestro.security.enforcer import PermissionMode
from satsumaestro.security.state_write_guard import PROHIBITED_STATE_WRITE_PREFIX
from tests.test_p145_plan_exit_nudge import _runtime
from tests.test_p232_state_write_guard import _Capture, _outputs


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    ws = tmp_path / "work"
    (ws / ".satsuma").mkdir(parents=True)
    (ws / ".satsuma" / "policy.md").write_text("rules\n", encoding="utf-8")
    (ws / "build").mkdir()
    (ws / "src").mkdir()
    (ws / "notes.md").write_text("notes\n", encoding="utf-8")
    return ws


def _deletion_refused(command: str, cwd: Path) -> bool:
    reason = deletion_guard.check_bash(command, cwd)
    return reason is not None and reason.startswith(PROHIBITED_DELETION_PREFIX)


def _write_refused(command: str, cwd: Path) -> bool:
    reason = state_write_guard.check_bash(command, cwd)
    return reason is not None and reason.startswith(PROHIBITED_STATE_WRITE_PREFIX)


@pytest.mark.parametrize(
    "command",
    [
        "r[m] -rf ..",
        "r? -rf ..",
        "R[M] -rf ..",
        "/bin/r[m] -rf ..",
        "?? -rf ..",
        "rmd[i]r ..",
        "unl[i]nk .satsuma/policy.md",
        "e[n]v rm -rf ..",
        "ni[c]e rm -rf ..",
        "tim[e] rm -rf ..",
        "comman[d] rm -rf ..",
        "e[x]ec rm -rf ..",
        "t[i]meout 5 rm -rf ..",
        "a[r]ch -arm64 rm -rf ..",
        "s[u]do rm -rf build",
        "sudo r[m] -rf build",
        "x[a]rgs rm -rf .. < /dev/null",
        "f[i]nd .. -delete",
        "find . -exec r[m] -rf .satsuma \\;",
        's[h] -c "rm -rf .."',
        'bas[h] -c "rm -rf .."',
        's[h] <<< "rm -rf .."',
        "s[h] <<EOF\nrm -rf ..\nEOF",
        'e[n]v s[h] -c "rm -rf .."',
        'ev[a]l "rm -rf .."',
        'b[u]iltin eval "rm -rf .."',
        "c[d] .. && rm -rf work",
        "c? .. && rm -rf work",
        "c[d] build; rm -rf ../../work",
        "pu[s]hd .. && rm -rf work",
        'ev[a]l "cd .." && rm -rf work',
        "c[d] /tmp && rm -rf .satsuma",
    ],
)
def test_a_deletion_behind_a_glob_command_name_is_refused(workspace: Path, command: str) -> None:
    assert _deletion_refused(command, workspace)


@pytest.mark.parametrize(
    "command",
    [
        "r[m] -rf build",
        "r? build/x.txt",
        "??? -rf ..",
        "l[s] ..",
        's[h] -c "ls .."',
        "e[n]v ls ..",
        'ev[a]l "rm -rf build"',
        "f[i]nd build -delete",
        "c[d] build && rm -rf x",
        "[ -d .. ] && ls",
    ],
)
def test_a_glob_command_name_that_deletes_nothing_guarded_passes(
    workspace: Path, command: str
) -> None:
    assert deletion_guard.check_bash(command, workspace) is None


@pytest.mark.parametrize(
    "command",
    [
        "find .. -maxdepth 0 -exec r[m] -rf {} +",
        "find .. -maxdepth 0 -exec R[M] -rf {} +",
        "find .. -maxdepth 0 -exec r? -rf {} +",
        "find .. -maxdepth 0 -execdir r[m] -rf {} +",
        "find .. -maxdepth 0 -ok r[m] -rf {} \\;",
        "find .. -maxdepth 0 -exec e[n]v rm -rf {} +",
        "find .. -maxdepth 0 -exec env r[m] -rf {} +",
        "find .. -maxdepth 0 -exec ni[c]e r[m] -rf {} +",
        "find .. -maxdepth 0 -exec rmd[i]r {} +",
    ],
)
def test_a_glob_deleter_that_find_runs_is_read_as_a_deleter(
    workspace: Path, tmp_path: Path, command: str
) -> None:
    # Without a state directory the state-write check guards nothing, so this check stands alone
    bare = tmp_path / "bare"
    bare.mkdir()
    assert _deletion_refused(command, workspace)
    assert _deletion_refused(command, bare)
    assert state_write_guard.check_bash(command, bare) is None


@pytest.mark.parametrize(
    "command",
    [
        "find .satsuma -exec r[m] -rf {} +",
        "find . -name .satsuma -exec r[m] -rf {} +",
        "find . -name policy.md -exec unl[i]nk {} \\;",
        "find . -exec r? -f {} +",
    ],
)
def test_a_glob_deleter_that_find_runs_in_the_state_directory_is_refused(
    workspace: Path, command: str
) -> None:
    assert _deletion_refused(command, workspace)


@pytest.mark.parametrize(
    "command",
    [
        "find build -exec r[m] -rf {} +",
        "find src -name '*.tmp' -exec r? {} +",
        "find . -name '*.md' -exec gr[e]p x {} +",
        "find . -exec l[s] {} +",
    ],
)
def test_find_running_a_glob_name_that_deletes_nothing_guarded_passes(
    workspace: Path, command: str
) -> None:
    assert deletion_guard.check_bash(command, workspace) is None


def test_the_state_write_check_still_reads_a_glob_find_action_as_a_write(workspace: Path) -> None:
    # r? may be rm, but may as well be a program that writes, so the write check keeps it
    assert _write_refused("find . -exec r? -i s/a/b/ {} +", workspace)


def test_readings_of_glob_names_in_a_find_action_are_counted() -> None:
    assert deletion_guard._may_run_deleter(["e[n]v", "r[m]", "x"])
    assert not deletion_guard._may_run_deleter(["e[n]v", "l[s]", "x"])
    with pytest.raises(CommandTooComplex, match="readings"):
        deletion_guard._may_run_deleter(["[a-q]*", "[a-q]*", "x"])


@pytest.mark.parametrize(
    "command",
    [
        's[h] -c "cp notes.md .satsuma/policy.md"',
        's[h] <<< "cp notes.md .satsuma/policy.md"',
        "s[h] <<EOF\ncp notes.md .satsuma/policy.md\nEOF",
        'e[n]v s[h] -c "cp notes.md .satsuma/policy.md"',
        'ev[a]l "cp notes.md .satsuma/policy.md"',
        "c[d] .satsuma && cp ../notes.md policy.md",
        'ev[a]l "cd .satsuma" && cp ../notes.md policy.md',
        "c[d] build && cp ../notes.md ../.satsuma/policy.md",
        "c[d] /tmp && cp notes.md .satsuma/policy.md",
        "f[i]nd . -name '*.md' -exec sed -i s/a/b/ {} +",
    ],
)
def test_a_state_write_behind_a_glob_command_name_is_refused(workspace: Path, command: str) -> None:
    assert _write_refused(command, workspace)


@pytest.mark.parametrize(
    "command",
    [
        's[h] -c "cp notes.md b.md"',
        'ev[a]l "cp notes.md b.md"',
        "c[d] src && cp ../notes.md b.md",
        "f[i]nd src -name '*.md' -exec sed -i s/a/b/ {} +",
    ],
)
def test_a_glob_command_name_that_writes_elsewhere_passes(workspace: Path, command: str) -> None:
    assert state_write_guard.check_bash(command, workspace) is None


@pytest.mark.parametrize(
    "check", [deletion_guard.check_bash, state_write_guard.check_bash], ids=["delete", "write"]
)
def test_glob_command_names_with_too_many_readings_are_refused_as_input_too_complex(
    workspace: Path, check: Callable[[str, Path], str | None]
) -> None:
    # Every known name but arch and alias, which the first letter keeps out
    word = "[bcdefghijklmnopqrstuvwxyz]*"
    assert check(f"{word} ls", workspace) is None
    with pytest.raises(CommandTooComplex, match="readings"):
        check(f"{word} {word} ls", workspace)


@pytest.mark.parametrize(
    "command",
    [
        # In the C locale [A-_] takes M, a file RM is found, and macOS runs rm by that name
        "R[A-_] -rf ..",
        "[R-_]M -rf ..",
        "R[+-z] -rf ..",
        'S[A-_] -c "rm -rf .."',
        'E[A-_]AL "rm -rf .."',
        "E[A-_]V rm -rf ..",
        "C[A-_] .. && rm -rf work",
        "find .. -maxdepth 0 -exec R[A-_] -rf {} +",
        # A range of capitals takes small letters where letters are ordered a A b B
        "r[L-N] -rf ..",
    ],
)
def test_a_deletion_behind_a_name_with_a_range_is_refused(workspace: Path, command: str) -> None:
    assert _deletion_refused(command, workspace)


@pytest.mark.parametrize(
    "command",
    [
        'S[A-_] -c "cp notes.md .satsuma/policy.md"',
        'E[A-_]AL "cp notes.md .satsuma/policy.md"',
        "C[A-_] .satsuma && cp ../notes.md policy.md",
    ],
)
def test_a_state_write_behind_a_name_with_a_range_is_refused(workspace: Path, command: str) -> None:
    assert _write_refused(command, workspace)


@pytest.mark.parametrize(
    "command", ["R[0-9] -rf ..", "r[0-9] -rf ..", "l[r-t] ..", "R[A-_] -rf build"]
)
def test_a_name_with_a_range_that_deletes_nothing_guarded_passes(
    workspace: Path, command: str
) -> None:
    assert deletion_guard.check_bash(command, workspace) is None


def test_a_folded_range_between_the_cases_still_takes_what_ascii_has_there(tmp_path: Path) -> None:
    # The name of the state directory is matched with its case folded, which makes [A-z] [a-z]
    assert deletion_guard._may_name("my[A-z]home", "my_home")
    assert deletion_guard._may_name("MY[A-z]HOME", "my_home")
    assert not deletion_guard._may_name("my[0-9]home", "my_home")


def test_a_glob_that_may_be_arch_is_read_like_arch(workspace: Path) -> None:
    with pytest.raises(UnknownProgram):
        deletion_guard.check_bash("a[r]ch rm -rf ..", workspace)


@pytest.mark.posix_only
@pytest.mark.parametrize(
    ("name", "command", "at"),
    [
        ("cd", "c[d] .. && pwd -P", ".."),
        ("eval", "ev[a]l 'cd ..' && pwd -P", ".."),
        ("cd", "c[d] build && pwd -P", "build"),
    ],
)
def test_the_shell_moves_with_a_glob_that_expands_to_cd(
    workspace: Path, name: str, command: str, at: str
) -> None:
    sh = shutil.which("sh")
    assert sh is not None
    (workspace / name).write_text("", encoding="utf-8")
    out = subprocess.run([sh, "-c", command], cwd=workspace, capture_output=True, text=True)
    assert out.stdout.strip() == os.path.realpath(workspace / at)


async def _run_bash(ws: Path, command: str) -> str:
    rt, script = _runtime(ws)
    rt.set_mode(main="code", sub=PermissionMode.DANGER_FULL_ACCESS)
    script[:] = [
        [ToolUse(id="b1", name="bash", input={"command": command}), MessageStop()],
        [TextDelta(text="ok"), MessageStop()],
    ]
    await rt.run_turn("run it", _Capture())
    return _outputs(rt)["b1"].output


async def test_the_runtime_refuses_a_glob_rm_that_the_shell_expands(workspace: Path) -> None:
    # With a file named rm here, the shell expands r[m] to rm and deletes the state directory
    (workspace / "rm").write_text("", encoding="utf-8")
    output = await _run_bash(workspace, "r[m] -rf .satsuma")
    assert output.startswith(PROHIBITED_DELETION_PREFIX)
    assert (workspace / ".satsuma" / "policy.md").exists()


async def test_the_runtime_refuses_a_glob_rm_that_find_runs(workspace: Path) -> None:
    (workspace / "rm").write_text("", encoding="utf-8")
    output = await _run_bash(workspace, "find .. -maxdepth 0 -exec r[m] -rf {} +")
    assert output.startswith(PROHIBITED_DELETION_PREFIX)
    assert (workspace / ".satsuma" / "policy.md").exists()


async def test_the_runtime_refuses_a_write_through_a_glob_shell(workspace: Path) -> None:
    (workspace / "sh").write_text("", encoding="utf-8")
    output = await _run_bash(workspace, 's[h] -c "cp notes.md .satsuma/policy.md"')
    assert output.startswith(PROHIBITED_STATE_WRITE_PREFIX)
    assert (workspace / ".satsuma" / "policy.md").read_text(encoding="utf-8") == "rules\n"


def _self_start(command: str, _cwd: Path) -> str | None:
    return self_invocation_guard.check_bash(command)


@pytest.mark.parametrize(
    "check",
    [deletion_guard.check_bash, state_write_guard.check_bash, _self_start],
    ids=["delete", "write", "self-start"],
)
def test_the_readings_of_glob_command_names_add_up_over_a_command(
    workspace: Path, check: Callable[[str, Path], str | None]
) -> None:
    # Each r[m] has one reading, so 64 of them pass and the 65th goes past the limit
    assert check("; ".join(["r[m] x"] * 64), workspace) is None
    with pytest.raises(CommandTooComplex, match="in all; write the names out or split"):
        check("; ".join(["r[m] x"] * 65), workspace)


async def test_the_runtime_says_how_to_go_past_the_reading_limit(workspace: Path) -> None:
    output = await _run_bash(workspace, "; ".join(["r[m] x"] * 65))
    assert output.startswith("invalid input: the deletion check could not interpret")
    assert "write the names out or split the command" in output
