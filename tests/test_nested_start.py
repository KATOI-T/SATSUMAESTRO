from __future__ import annotations

import os
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from satsumaestro.__about__ import __version__
from satsumaestro.config.models import RuntimeConfig
from satsumaestro.orchestration.worker_supervisor import worker_environment
from satsumaestro.osdep.process import process_alive
from satsumaestro.security.jail import WorkspaceJail
from satsumaestro.security.sandbox import (
    AGENT_PID_VAR,
    Isolation,
    bash_environment,
    child_environment,
)
from satsumaestro.security.self_invocation_guard import (
    PROHIBITED_SELF_INVOCATION_PREFIX,
    check_bash,
    nested_start,
)
from satsumaestro.tools.base import ToolContext
from satsumaestro.tools.builtins.bash import Bash

on_windows = pytest.mark.skipif(os.name != "nt", reason="Windows の実機だけ")


def _dead_pid() -> int:
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    return proc.pid


def _cli(env_value: str | None) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if k != AGENT_PID_VAR}
    if env_value is not None:
        env[AGENT_PID_VAR] = env_value
    return subprocess.run(
        [sys.executable, "-m", "satsumaestro", "--version"],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )


@pytest.mark.parametrize("env_mode", ["strip", "allow-list"])
def test_bash_children_carry_the_pid_of_satsumaestro(env_mode: str) -> None:
    isolation = Isolation(env_mode=env_mode)  # type: ignore[arg-type]
    env = bash_environment({"PATH": os.environ["PATH"], AGENT_PID_VAR: "1"}, isolation=isolation)
    assert env[AGENT_PID_VAR] == str(os.getpid())


def test_other_children_do_not_carry_it() -> None:
    """フック・LSP・MCP は利用者が設定した物で、worker は SATSUMAESTRO 自身が起こす。"""
    assert AGENT_PID_VAR not in child_environment(base={"PATH": os.environ["PATH"]})
    assert AGENT_PID_VAR not in worker_environment()


def test_process_alive() -> None:
    assert process_alive(os.getpid())
    assert not process_alive(_dead_pid())
    assert not process_alive(0)
    assert not process_alive(-1)
    assert not process_alive(2**31)
    assert not process_alive(10**20)


@pytest.mark.posix_only
def test_a_process_of_another_user_is_alive() -> None:
    """シグナルを送れない（別の利用者の）プロセスも、ある物として数える。"""
    assert process_alive(1)


def test_nested_start_needs_a_live_pid() -> None:
    reason = nested_start({AGENT_PID_VAR: str(os.getpid())})
    assert reason is not None
    assert reason.startswith(PROHIBITED_SELF_INVOCATION_PREFIX)
    assert f"process {os.getpid()}" in reason
    odd = ("000", str(2**31), "9" * 20, "9" * 4301, "0" * 5000 + "1" * 11)
    for value in (str(_dead_pid()), "", "abc", "0", "-1", "１２", "²", f" {os.getpid()}", *odd):
        assert nested_start({AGENT_PID_VAR: value}) is None, value
    assert nested_start({}) is None


def test_nested_start_reads_leading_zeros() -> None:
    reason = nested_start({AGENT_PID_VAR: "0" * 5000 + str(os.getpid())})
    assert reason is not None
    assert f"process {os.getpid()})" in reason


def test_cli_stops_under_a_live_pid() -> None:
    done = _cli(str(os.getpid()))
    assert done.returncode == 2
    assert done.stderr.startswith(PROHIBITED_SELF_INVOCATION_PREFIX)
    assert __version__ not in done.stdout


@pytest.mark.parametrize(
    "value", [None, "dead", "9" * 20, "9" * 4301], ids=["unset", "dead", "20-digits", "4301-digits"]
)
def test_cli_starts_without_a_live_pid(value: str | None) -> None:
    done = _cli(str(_dead_pid()) if value == "dead" else value)
    assert done.returncode == 0, done.stderr
    assert __version__ in done.stdout


@pytest.mark.posix_only
@pytest.mark.parametrize("form", ["pipe", "script", "python"])
async def test_indirect_start_from_the_bash_tool_stops(form: str, tmp_path: Path) -> None:
    """文を読む守りが読めない形でも、起こされた CLI が止まる。"""
    start = f"{shlex.quote(sys.executable)} -m satsumaestro --version"
    commands = {
        "pipe": f"printf '%s\\n' {shlex.quote(start)} | sh",
        "script": "sh start.sh",
        "python": (
            f"{shlex.quote(sys.executable)} -c "
            + shlex.quote("import os, sys; sys.exit(os.system(sys.argv[1]) >> 8)")
            + f" {shlex.quote(start)}"
        ),
    }
    (tmp_path / "start.sh").write_text(f"{start}\n", encoding="utf-8")
    command = commands[form]
    assert check_bash(command) is None
    ctx = ToolContext(workspace_root=tmp_path, jail=WorkspaceJail(tmp_path), config=RuntimeConfig())
    result = await Bash().run(Bash.Input(command=command), ctx)
    assert PROHIBITED_SELF_INVOCATION_PREFIX in result.output
    assert __version__ not in result.output


@on_windows
def test_process_alive_on_windows() -> None:
    assert process_alive(os.getpid())
    assert not process_alive(_dead_pid())
    assert not process_alive(2**32 + os.getpid())


@pytest.mark.parametrize(
    "command",
    [
        "unset SATSUMA_AGENT_PID; make repl",
        "unset satsuma_agent_pid",
        "env -u SATSUMA_AGENT_PID make repl",
        "env --unset=SATSUMA_AGENT_PID make repl",
        "SATSUMA_AGENT_PID= make repl",
        "export -n SATSUMA_AGENT_PID",
        "bash -c 'unset \"SATSUMA_AGENT_\"PID; make'",
        "bash <<< 'unset SATSUMA_AGENT_PID'",
        "unset $'SATSUMA_AGENT_\\x50ID'",
        "unset SATSUMA_AGENT_{PID,X}",
        "unset {SATSUMA_AGENT_PID,x}",
        "unset SATSUMA_{AGENT,X}_PID",
    ],
)
def test_commands_that_name_the_mark_are_refused(command: str) -> None:
    reason = check_bash(command)
    assert reason is not None
    assert reason.startswith(PROHIBITED_SELF_INVOCATION_PREFIX)
    assert AGENT_PID_VAR in reason


@pytest.mark.parametrize(
    "command",
    [
        "echo $SATSUMA_AGENT_PID",
        "printf '%s' \"${SATSUMA_AGENT_PID}\"",
        "echo ${#SATSUMA_AGENT_PID} ${!SATSUMA_AGENT_PID}",
        "env | grep SATSUMA_AGENT",
        "grep -rn AGENT_PID_VAR satsumaestro",
    ],
)
def test_reading_the_mark_is_not_refused(command: str) -> None:
    assert check_bash(command) is None
