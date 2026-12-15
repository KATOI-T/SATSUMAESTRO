from __future__ import annotations

import os
import shlex
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from satsumaestro.__about__ import __version__
from satsumaestro.cli import app as cli
from satsumaestro.config.models import RuntimeConfig
from satsumaestro.orchestration.worker_supervisor import worker_environment
from satsumaestro.osdep.process import process_alive
from satsumaestro.security.command_words import CommandTooComplex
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


def _started(monkeypatch: pytest.MonkeyPatch, value: str) -> list[dict[str, str]]:
    """印が ``value`` の環境で ``main`` を呼び、コマンドが動く時点の環境を返す。"""
    seen: list[dict[str, str]] = []

    def run(args: list[str]) -> None:
        seen.extend([dict(os.environ), child_environment(), worker_environment()])

    monkeypatch.setenv(AGENT_PID_VAR, value)
    monkeypatch.setattr(cli.startup, "prepare_streams", lambda: None)
    monkeypatch.setattr(cli, "app", run)
    monkeypatch.setattr(sys, "argv", ["satsumaestro", "--version"])
    cli.main()
    return seen


@pytest.mark.parametrize("value", ["dead", "", "abc", "0"])
def test_a_mark_that_names_no_live_process_is_dropped_at_start(
    value: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """終わった SATSUMAESTRO の印を、フック・LSP・worker へ渡さない（番号は使い回される）。"""
    seen = _started(monkeypatch, str(_dead_pid()) if value == "dead" else value)
    assert len(seen) == 3
    for env in seen:
        assert AGENT_PID_VAR not in env


def test_a_start_under_a_live_mark_runs_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[dict[str, str]] = []
    with pytest.raises(SystemExit) as stopped:
        seen = _started(monkeypatch, str(os.getpid()))
    assert stopped.value.code == 2
    assert seen == []


def test_every_command_starts_through_the_check() -> None:
    """入口の 3 つのコマンドは、どれも印を確かめる ``main`` から入る。"""
    manifest = Path(cli.__file__).parents[2].joinpath("pyproject.toml")
    project = tomllib.loads(manifest.read_text(encoding="utf-8"))
    scripts = project["project"]["scripts"]
    assert set(scripts) == {"satsumaestro", "satsuma", "stro"}
    assert set(scripts.values()) == {"satsumaestro.cli.app:main"}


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


@pytest.mark.posix_only
def test_a_process_that_cannot_be_signalled_is_alive(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(pid: int, signal: int) -> None:
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(os, "kill", refuse)
    assert process_alive(_dead_pid())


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
        "env -uSATSUMA_AGENT_PID make repl",
        "env -iuSATSUMA_AGENT_PID PATH=/usr/bin make repl",
        'env -u"SATSUMA_AGENT_PID" make repl',
        "unset $1SATSUMA_AGENT_PID; make repl",
        'unset "$@"SATSUMA_AGENT_PID',
        "unset ${x}SATSUMA_AGENT_PID",
        "unset SATSUMA_AGENT${x}_PID; make repl",
        "unset SATSUMA_AGENT$1_PID",
        "unset SATSUMA_AGENT$@_PID",
        "unset SATSUMA_AGENT$*_PID",
        "unset SATSUMA_AGENT$!_PID",
        "unset SATSUMA_AGENT$-_PID",
        "export SATSUMA_AGENT${x}_PID=0",
        "unset SATSUMA_AGENT${x:+y}_PID",
        "unset SATSUMA_AGENT${x:-${y}}_PID",
        "unset ${x:-SATSUMA_AGENT_PID}",
        "unset ${!SATSUMA_AGENT_PID@}; make repl",
        "unset ${!SATSUMA_AGENT_PID*}",
        'unset $"SATSUMA_AGENT_PID"',
        "unset SATSUMA_AGENT\\\n_PID",
        "ssh host 'cd w && make' ; env -uSATSUMA_AGENT_PID sh start.sh",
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
        "kill -0 $SATSUMA_AGENT_PID",
        'ps -p "$SATSUMA_AGENT_PID" -o pid=,command=',
        '[ -n "${SATSUMA_AGENT_PID:-}" ] && echo "inside, under ${SATSUMA_AGENT_PID}"',
        'echo "started by $SATSUMA_AGENT_PID at $(date)"',
    ],
)
def test_reading_the_mark_is_not_refused(command: str) -> None:
    assert check_bash(command) is None


@pytest.mark.parametrize(
    "command",
    [
        "unset MY_SATSUMA_AGENT_PID",
        "unset SATSUMA_AGENT_PID_OLD",
        "unset XSATSUMA_AGENT_PID",
        "unset SATSUMA_AGENT$?_PID SATSUMA_AGENT$#_PID SATSUMA_AGENT$$_PID",
        "env -uMY_SATSUMA_AGENT_PID make test",
        "echo $MY_SATSUMA_AGENT_PID ${MY_SATSUMA_AGENT_PID}",
        "unset SATSUMA_AGENT$x_PID",
        'echo "$HOME" "$1" "${x:-y}" SATSUMA AGENT PID',
        "export SATSUMA_LOG_FILE=off AGENT=$1 PID=${2:-0}",
    ],
)
def test_other_names_are_not_the_mark(command: str) -> None:
    """長い別の名前、別の変数を読む形（``$x_PID``）、空にならない展開を挟む形は、印の名前ではない。"""
    assert check_bash(command) is None


_ROWS = ",".join(f'{{"agent":"a{n}","id":{n}}}' for n in range(12))


@pytest.mark.parametrize(
    "command",
    [
        "git commit -m 'run the agent over {1..2000} cases'",
        "cat > notes.txt <<'EOF'\nthe agent reads {1..2000}\nEOF",
        "echo 'satsuma {1..2000}'",
        "grep -rn 'agent{1..2000}' docs",
        f"curl -s -d '[{_ROWS}]' http://localhost:8080/agents",
        f"cat > agents.json <<'EOF'\n[{_ROWS}]\nEOF",
        'python3 -c \'print("agent", "{1..2000}")\'',
    ],
)
def test_text_in_a_word_is_not_refused_for_its_size(command: str) -> None:
    """語の中の文は台本とは限らないので、展開が上限を超えても断らない。"""
    assert check_bash(command) is None


@pytest.mark.parametrize(
    "command",
    [
        "parallel 'unset SATSUMA_AGENT_{PID,X}; make; echo {1..2000}'",
        "tee run.sh <<'EOF'\nunset SATSUMA_AGENT_{PID,X}\necho {1..2000}\nEOF",
        "bash -c 'unset SATSUMA_AGENT_{PID,X}; echo {1..2000}'",
        "parallel 'unset $'\\''SATSUMA_AGENT_\\x50ID'\\''; echo {1..2000}'",
        "parallel 'echo {1..2000}; unset SATSUMA_AGENT_PID'",
        "unset SATSUMA_AGENT_{PID,X}; echo {1..2000}",
        "cat > list.txt <<'EOF'\nunset SATSUMA_AGENT_{PID,X}\n{1..2000}\nEOF",
        "parallel 'unset\tSATSUMA_AGENT_{PID,X}\t{1..2000}'",
    ],
)
def test_the_mark_is_found_beside_text_too_large_to_read(command: str) -> None:
    """読み切れない文でも、空白で区切った部分ごとに印の名前を探す。"""
    reason = check_bash(command)
    assert reason is not None
    assert AGENT_PID_VAR in reason


@pytest.mark.parametrize(
    "command",
    [
        "echo agent {1..2000}",
        "sh -c 'echo agent {1..2000}'",
        "ssh host 'echo agent {1..2000}'",
    ],
)
def test_a_script_too_large_to_read_is_still_refused(command: str) -> None:
    """シェルが動かす文は、展開が上限を超えれば読めない入力のまま。"""
    with pytest.raises(CommandTooComplex):
        check_bash(command)
