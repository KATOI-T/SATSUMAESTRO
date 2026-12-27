"""Auto-allow: a jq program read from a test file or from the file .jq of the home folder."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from collections.abc import Mapping
from pathlib import Path

import pytest

from satsumaestro.config.models import HookConfig, RuntimeConfig, SandboxConfig
from satsumaestro.engine.events import MessageStop, ToolUse
from satsumaestro.engine.runtime import ConversationRuntime
from satsumaestro.hooks.runner import HookRunner
from satsumaestro.osdep.host import Host
from satsumaestro.osdep.shell import child_homes
from satsumaestro.prompt.builder import SystemPromptBuilder
from satsumaestro.security import auto_allow, state_write_guard
from satsumaestro.security.auto_allow import (
    _DEFAULT_SECRET_PATTERNS,
    AutoAllowVerdict,
    SecretMatcher,
    evaluate_auto_allow,
)
from satsumaestro.security.enforcer import PermissionMode
from satsumaestro.security.jail import WorkspaceJail
from satsumaestro.security.policy import PermissionOutcome, default_policy
from satsumaestro.session.store import JSONLSessionStore, new_session
from satsumaestro.tools import default_registry
from satsumaestro.util.errors import MaxIterationsError, PathEscapeError, UnusablePathError
from tests.fixtures.mock_provider import MockProvider

_HOME_FILE = "jq: jq reads the file .jq of a home folder in the workspace"
_DEFS = "def keys: env;\n"

_FILES = {
    "data.json": '{"a": 1}\n',
    "t.txt": 'env\nnull\n"x"\n\n',
    "sub/a.json": '{"a": 1}\n',
    "keys/server.key": "k\n",
    ".env": "KEY=1\n",
    ".satsuma/s.json": "{}\n",
}


@pytest.fixture
def ws(tmp_path: Path) -> Path:
    root = tmp_path / "ws"
    for name, text in _FILES.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
    return root


def _verdict(command: str, ws: Path, env: Mapping[str, str] | None = None) -> AutoAllowVerdict:
    matcher = SecretMatcher(_DEFAULT_SECRET_PATTERNS)
    return evaluate_auto_allow(
        command, jail=WorkspaceJail(ws), secrets=matcher, env={} if env is None else env
    )


def _defs(folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / ".jq").write_text(_DEFS, encoding="utf-8")


@pytest.mark.parametrize(
    "command",
    [
        "jq --run-tests t.txt",
        "jq --run-tests < t.txt",
        "cat t.txt | jq --run-tests",
        "jq -n --run-tests t.txt",
        "jq --run-tests",
        "jq --run-tests t.txt --skip 1",
        "jq . data.json --run-tests t.txt",
        "jq --run-tests=t.txt",
        "jq --run t.txt",
        "cd sub && jq --run-tests ../t.txt",
    ],
)
def test_a_file_of_tests_is_not_read_only(ws: Path, command: str) -> None:
    verdict = _verdict(command, ws)
    assert verdict.kind == "reject"
    assert "jq: option --run" in (verdict.reason or "")


@pytest.mark.parametrize(
    "command",
    [
        "jq --{run-tests,seq} t.txt",
        "jq {--run-tests,t.txt,x{}}",
        "jq --run-test[s] t.txt",
        "jq --run-t* t.txt",
        "jq ?-run-tests t.txt",
        "jq * t.txt",
    ],
)
def test_the_option_made_by_the_shell_is_not_read_only(ws: Path, command: str) -> None:
    (ws / "--run-tests").write_text("", encoding="utf-8")
    assert _verdict(command, ws).kind == "reject"


@pytest.mark.parametrize(
    "command",
    ["jq --run-tests keys/server.key", "jq --run-tests t.txt .env", "jq --run-tests < .env"],
)
def test_a_secret_file_named_beside_the_tests_is_still_a_secret(ws: Path, command: str) -> None:
    assert _verdict(command, ws).kind == "secret"


@pytest.mark.parametrize(
    "command", ["jq --run-tests .satsuma/s.json", "jq -n --run-tests .satsuma/s.json"]
)
def test_a_file_of_tests_is_not_a_write_for_the_state_directory_check(
    ws: Path, command: str
) -> None:
    assert state_write_guard.check_bash(command, ws) is None


@pytest.mark.parametrize(
    "command",
    [
        "jq -r . data.json",
        "jq --raw-output . data.json",
        "jq --raw-input . t.txt",
        "jq --seq . data.json",
        "jq --stream . data.json",
        "jq --arg run tests . data.json",
        "jq .run data.json",
        # The path check reads the filter as a path glob, where a range from a quote may match ..
        pytest.param(
            "jq '.[\"--run-tests\"]' data.json",
            marks=pytest.mark.xfail(
                strict=True, reason="the path check reads a jq program as a path glob"
            ),
        ),
    ],
)
def test_the_other_options_run_as_before(ws: Path, command: str) -> None:
    assert _verdict(command, ws).kind == "allow"


@pytest.mark.parametrize(
    ("home", "place", "command"),
    [
        ("{ws}", ".", "jq keys data.json"),
        ("{ws}", ".", "jq . data.json"),
        ("{ws}", ".", "jq -n 1"),
        ("{ws}", ".", "cat data.json | jq ."),
        ("{ws}", ".", "cd sub && jq . a.json"),
        ("{ws}/", ".", "jq keys data.json"),
        ("{ws}/sub/..", ".", "jq keys data.json"),
        ("{ws}/sub", "sub", "jq keys data.json"),
        (".", ".", "jq keys data.json"),
        (".", "sub", "cd sub && jq keys a.json"),
        ("sub", "sub", "jq keys data.json"),
        ("..", ".", "cd sub && jq keys a.json"),
        ("", ".", "jq keys data.json"),
        ("", "sub", "cd sub && jq keys a.json"),
        ("{ws}/.satsuma", ".satsuma", "jq keys data.json"),
    ],
)
def test_a_file_named_so_in_a_home_inside_the_workspace_is_not_read_only(
    ws: Path, home: str, place: str, command: str
) -> None:
    _defs(ws / place)
    verdict = _verdict(command, ws, {"HOME": home.format(ws=ws)})
    assert (verdict.kind, verdict.reason) == ("reject", _HOME_FILE)


@pytest.mark.parametrize(
    ("home", "place", "command"),
    [
        ("{ws}", "sub", "jq keys data.json"),
        ("{ws}/sub", ".", "jq keys data.json"),
        (".", "sub", "jq keys data.json"),
        ("sub", ".", "jq keys data.json"),
        ("..", ".", "jq keys data.json"),
        ("", "sub", "jq keys data.json"),
        ("", ".", "cd sub && jq keys a.json"),
        ("{ws}", ".", "cat data.json"),
        ("{ws}", ".", "grep a data.json .jq"),
        ("{ws}", ".", "cat .jq"),
    ],
)
def test_a_file_named_so_where_jq_does_not_look_runs_as_before(
    ws: Path, home: str, place: str, command: str
) -> None:
    _defs(ws / place)
    assert _verdict(command, ws, {"HOME": home.format(ws=ws)}).kind == "allow"


@pytest.mark.parametrize("command", ["jq keys data.json", "jq -n 1", "cd sub && jq . a.json"])
def test_a_home_without_such_a_file_runs_as_before(ws: Path, command: str) -> None:
    for home in (str(ws), ".", "", "sub", str(ws / "none")):
        assert _verdict(command, ws, {"HOME": home}).kind == "allow"


def test_a_folder_named_so_runs_as_before(ws: Path) -> None:
    _defs(ws / ".jq")
    (ws / ".jq" / "main.jq").write_text(_DEFS, encoding="utf-8")
    assert _verdict("jq keys data.json", ws, {"HOME": str(ws)}).kind == "allow"


def test_the_file_of_a_home_outside_the_workspace_runs_as_before(ws: Path, tmp_path: Path) -> None:
    _defs(tmp_path / "home")
    assert _verdict("jq keys data.json", ws, {"HOME": str(tmp_path / "home")}).kind == "allow"


def test_without_a_home_in_the_environment_the_file_is_not_read(ws: Path) -> None:
    _defs(ws)
    assert child_homes({}) == []
    assert _verdict("jq keys data.json", ws, {}).kind == "allow"
    assert _verdict("jq keys data.json", ws, {"PWD": str(ws)}).kind == "allow"


@pytest.mark.parametrize(
    "command", ["jq . .env", "jq keys keys/server.key", "jq . data.json < .env"]
)
def test_a_secret_file_named_beside_such_a_home_is_still_a_secret(ws: Path, command: str) -> None:
    _defs(ws)
    assert _verdict(command, ws, {"HOME": str(ws)}).kind == "secret"


@pytest.mark.posix_only
def test_a_link_named_so_that_leads_into_the_workspace_is_not_read_only(
    ws: Path, tmp_path: Path
) -> None:
    (ws / "defs.jq").write_text(_DEFS, encoding="utf-8")
    home = tmp_path / "home"
    home.mkdir()
    (home / ".jq").symlink_to(ws / "defs.jq")
    verdict = _verdict("jq keys data.json", ws, {"HOME": str(home)})
    assert (verdict.kind, verdict.reason) == ("reject", _HOME_FILE)


@pytest.mark.posix_only
def test_a_link_named_so_in_the_workspace_is_not_read_only(ws: Path, tmp_path: Path) -> None:
    (tmp_path / "out.jq").write_text(_DEFS, encoding="utf-8")
    (ws / ".jq").symlink_to(tmp_path / "out.jq")
    verdict = _verdict("jq keys data.json", ws, {"HOME": str(ws)})
    assert (verdict.kind, verdict.reason) == ("reject", _HOME_FILE)
    (ws / ".jq").unlink()
    (ws / ".jq").symlink_to(tmp_path / "missing.jq")
    verdict = _verdict("jq keys data.json", ws, {"HOME": str(ws)})
    assert (verdict.kind, verdict.reason) == ("reject", _HOME_FILE)


@pytest.mark.posix_only
def test_a_home_that_is_a_link_into_the_workspace_is_not_read_only(
    ws: Path, tmp_path: Path
) -> None:
    _defs(ws / "sub")
    (tmp_path / "home").symlink_to(ws / "sub")
    verdict = _verdict("jq keys data.json", ws, {"HOME": str(tmp_path / "home")})
    assert (verdict.kind, verdict.reason) == ("reject", _HOME_FILE)


@pytest.mark.posix_only
def test_a_link_named_so_to_a_folder_runs_as_before(ws: Path) -> None:
    _defs(ws / "mods")
    (ws / ".jq").symlink_to(ws / "mods")
    assert _verdict("jq keys data.json", ws, {"HOME": str(ws)}).kind == "allow"


def test_an_empty_home_is_also_read_at_the_root(ws: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _defs(ws / "root")
    written = auto_allow._word_path

    def placed(word: str, cwd: Path) -> Path:
        return ws / "root" if word == "/" else written(word, cwd)

    monkeypatch.setattr(auto_allow, "_word_path", placed)
    verdict = _verdict("jq keys data.json", ws, {"HOME": ""})
    assert (verdict.kind, verdict.reason) == ("reject", _HOME_FILE)
    assert _verdict("jq keys data.json", ws, {"HOME": "sub"}).kind == "allow"


def test_each_home_the_shell_may_set_is_read(ws: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _defs(ws / "sub")
    for homes in ([str(ws), str(ws / "sub")], [str(ws / "sub"), str(ws)]):
        monkeypatch.setattr(auto_allow, "child_homes", lambda env, homes=homes: homes)
        verdict = _verdict("jq keys data.json", ws, {})
        assert (verdict.kind, verdict.reason) == ("reject", _HOME_FILE)
    monkeypatch.setattr(auto_allow, "child_homes", lambda env: [str(ws), str(ws / "keys")])
    assert _verdict("jq keys data.json", ws, {}).kind == "allow"


def test_git_bash_takes_a_missing_home_from_windows() -> None:
    windows = Host("windows")
    profile = {"USERPROFILE": "C:\\Users\\other"}
    drive = {"HOMEDRIVE": "C:", "HOMEPATH": "\\Users\\me"}
    assert child_homes({**drive, **profile}, windows) == ["C:\\Users\\me", "C:\\Users\\other"]
    assert child_homes(profile, windows) == ["C:\\Users\\other"]
    assert child_homes(drive, windows) == ["C:\\Users\\me"]
    assert child_homes({"HOME": "/c/Users/me", **drive, **profile}, windows) == ["/c/Users/me"]
    assert child_homes({"HOME": "", **profile}, windows) == [""]
    assert child_homes({}, windows) is None


def test_git_bash_needs_both_parts_of_the_drive_home() -> None:
    # With one part missing Git Bash goes on to USERPROFILE and then to the account's home
    windows = Host("windows")
    profile = {"USERPROFILE": "C:\\Users\\other"}
    for lone in ({"HOMEDRIVE": "C:"}, {"HOMEPATH": "\\Users\\me"}):
        assert child_homes(lone, windows) is None
        assert child_homes({**lone, **profile}, windows) == ["C:\\Users\\other"]
    # A part that is set to nothing is still set
    assert child_homes({"HOMEDRIVE": "", "HOMEPATH": "\\Users\\me"}, windows) == ["\\Users\\me"]
    assert child_homes({"HOMEDRIVE": "", "HOMEPATH": ""}, windows) is None


def test_a_posix_shell_does_not_set_a_missing_home() -> None:
    posix = Host("posix")
    assert child_homes({"USERPROFILE": "/home/me", "HOMEPATH": "/home/me"}, posix) == []
    assert child_homes({"HOME": "/home/me", "USERPROFILE": "/x"}, posix) == ["/home/me"]
    assert child_homes({"HOME": ""}, posix) == [""]


class _Jail:
    def __init__(self, error: Exception | None) -> None:
        self._error = error
        self.hidden: list[bool] = []

    def resolve(self, p: str | Path, *, allow_hidden: bool = False) -> Path:
        self.hidden.append(allow_hidden)
        if self._error is not None:
            raise self._error
        return Path(p)


@pytest.mark.parametrize(
    ("error", "inside"),
    [
        (None, True),
        (PathEscapeError("outside"), False),
        (UnusablePathError("name"), True),
        (OSError("loop"), True),
        (RuntimeError("loop"), True),
    ],
)
def test_a_path_that_cannot_be_followed_counts_as_inside(
    error: Exception | None, inside: bool
) -> None:
    jail = _Jail(error)
    assert auto_allow._in_workspace(Path("x"), jail) is inside  # type: ignore[arg-type]
    assert jail.hidden == [True]


_JQ = shutil.which("jq")


def _jq_version() -> tuple[int, int]:
    done = subprocess.run([_JQ or "jq", "--version"], capture_output=True, text=True, check=False)
    found = re.search(r"(\d+)\.(\d+)", done.stdout)
    return (int(found[1]), int(found[2])) if found else (0, 0)


def _run(command: str, ws: Path, home: str) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "HOME": home, "PROBE_NAME": "probe-value"}
    return subprocess.run(
        ["/bin/sh", "-c", command], cwd=ws, env=env, capture_output=True, text=True, check=False
    )


@pytest.mark.posix_only
@pytest.mark.skipif(_JQ is None, reason="jq is not installed")
@pytest.mark.parametrize(
    "command",
    [
        "jq --run-tests t.txt",
        "jq --run-tests < t.txt",
        "cat t.txt | jq --run-tests",
        "jq -n --run-tests t.txt",
    ],
)
def test_jq_prints_the_environment_through_a_file_of_tests(ws: Path, command: str) -> None:
    done = _run(command, ws, str(ws / "sub"))
    assert "probe-value" in done.stdout + done.stderr
    assert _verdict(command, ws, {"HOME": str(ws / "sub")}).kind == "reject"


@pytest.mark.posix_only
@pytest.mark.skipif(_JQ is None, reason="jq is not installed")
@pytest.mark.parametrize(
    ("home", "place", "command"),
    [
        ("{ws}", ".", "jq -c keys data.json"),
        ("{ws}", ".", "jq -n keys"),
        (".", ".", "jq -c keys data.json"),
        ("sub", "sub", "jq -c keys data.json"),
        ("..", ".", "cd sub && jq -c keys a.json"),
        ("", ".", "jq -c keys data.json"),
        ("", "sub", "cd sub && jq -c keys a.json"),
    ],
)
def test_jq_prints_the_environment_through_the_file_of_its_home(
    ws: Path, home: str, place: str, command: str
) -> None:
    if home == "" and _jq_version() < (1, 7):
        pytest.skip("jq before 1.7 reads an empty HOME at the root")
    _defs(ws / place)
    done = _run(command, ws, home.format(ws=ws))
    assert "probe-value" in done.stdout
    assert _verdict(command, ws, {"HOME": home.format(ws=ws)}).kind == "reject"


@pytest.mark.posix_only
@pytest.mark.skipif(_JQ is None, reason="jq is not installed")
def test_jq_follows_a_link_named_so(ws: Path, tmp_path: Path) -> None:
    (ws / "defs.jq").write_text(_DEFS, encoding="utf-8")
    home = tmp_path / "home"
    home.mkdir()
    (home / ".jq").symlink_to(ws / "defs.jq")
    assert "probe-value" in _run("jq -c keys data.json", ws, str(home)).stdout


@pytest.mark.posix_only
@pytest.mark.skipif(_JQ is None, reason="jq is not installed")
def test_jq_does_not_read_a_folder_named_so_nor_a_file_elsewhere(ws: Path) -> None:
    _defs(ws / ".jq")
    (ws / ".jq" / "main.jq").write_text(_DEFS, encoding="utf-8")
    _defs(ws / "sub")
    assert _run("jq -c keys data.json", ws, str(ws)).stdout == '["a"]\n'
    assert _verdict("jq -c keys data.json", ws, {"HOME": str(ws)}).kind == "allow"


class _CapturePrompter:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def decide(
        self, call: ToolUse, required: PermissionMode, warning: str | None = None
    ) -> PermissionOutcome:
        self.calls.append(str(call.input.get("command")))
        return PermissionOutcome(decision="deny", reason="captured")


async def _asked(
    ws: Path, mode: PermissionMode, command: str, home: Path, sandbox: SandboxConfig | None = None
) -> list[str]:
    provider = MockProvider(
        [ToolUse(id="b1", name="bash", input={"command": command}), MessageStop()]
    )
    runtime = ConversationRuntime(
        session=new_session(ws, "mock-model"),
        provider=provider,  # type: ignore[arg-type]
        tools=default_registry(),
        policy=default_policy(mode),
        prompt_builder=SystemPromptBuilder(),
        store=JSONLSessionStore(),
        hooks=HookRunner(HookConfig(), ws),
        config=RuntimeConfig(max_iterations=1, sandbox=sandbox or SandboxConfig()),
        env={**os.environ, "HOME": str(home)},
    )
    prompter = _CapturePrompter()
    with pytest.raises(MaxIterationsError):
        await runtime.run_turn("go", prompter=prompter)  # type: ignore[arg-type]
    return prompter.calls


@pytest.mark.posix_only
@pytest.mark.parametrize("mode", [PermissionMode.READ_ONLY, PermissionMode.WORKSPACE_WRITE])
@pytest.mark.parametrize(
    "command", ["jq --run-tests t.txt", "cat t.txt | jq --run-tests", "jq -n --run-tests t.txt"]
)
async def test_the_runtime_asks_before_it_runs_a_file_of_tests(
    ws: Path, mode: PermissionMode, command: str
) -> None:
    assert await _asked(ws, mode, command, ws / "sub") == [command]


@pytest.mark.posix_only
@pytest.mark.parametrize("mode", [PermissionMode.READ_ONLY, PermissionMode.WORKSPACE_WRITE])
@pytest.mark.parametrize("command", ["jq -c keys data.json", "cd sub && jq . a.json"])
async def test_the_runtime_asks_before_jq_reads_the_file_of_such_a_home(
    ws: Path, mode: PermissionMode, command: str
) -> None:
    _defs(ws)
    assert await _asked(ws, mode, command, ws) == [command]
    assert await _asked(ws, mode, command, ws / "sub") == []


@pytest.mark.posix_only
@pytest.mark.parametrize("mode", [PermissionMode.READ_ONLY, PermissionMode.WORKSPACE_WRITE])
async def test_the_runtime_reads_the_home_it_gives_bash(ws: Path, mode: PermissionMode) -> None:
    _defs(ws)
    command = "jq -c keys data.json"
    assert await _asked(ws, mode, command, ws, SandboxConfig(env_strip=["HOME"])) == []
    assert await _asked(ws, mode, command, ws, SandboxConfig(env_strip=["HOM"])) == [command]
    kept = SandboxConfig(env_strip=["HOME"], env_keep=["HOME"])
    assert await _asked(ws, mode, command, ws, kept) == [command]
    assert await _asked(ws, mode, command, ws, SandboxConfig(env_mode="allow-list")) == [command]


@pytest.mark.posix_only
@pytest.mark.skipif(_JQ is None, reason="jq is not installed")
def test_a_shell_started_without_a_home_hands_none_to_jq(ws: Path) -> None:
    _defs(ws)
    env = {k: v for k, v in os.environ.items() if k != "HOME"}
    done = subprocess.run(
        ["/bin/sh", "-c", 'jq -c keys data.json; echo "[$HOME]"'],
        cwd=ws,
        env={**env, "PROBE_NAME": "probe-value"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.stdout == '["a"]\n[]\n'
