"""自動許可: 別のコマンドを動かす語と、開くファイルの名前をファイルから読むオプション。"""

from __future__ import annotations

from pathlib import Path

import pytest

from satsumaestro.config.models import HookConfig, PermissionConfig, RuntimeConfig
from satsumaestro.engine.events import MessageStop, ToolUse
from satsumaestro.engine.runtime import ConversationRuntime
from satsumaestro.hooks.runner import HookRunner
from satsumaestro.prompt.builder import SystemPromptBuilder
from satsumaestro.security import state_write_guard
from satsumaestro.security.auto_allow import (
    _DEFAULT_SECRET_PATTERNS,
    SecretMatcher,
    evaluate_auto_allow,
)
from satsumaestro.security.enforcer import PermissionMode
from satsumaestro.security.jail import WorkspaceJail
from satsumaestro.security.policy import PermissionOutcome, default_policy
from satsumaestro.session.models import ToolResultBlock
from satsumaestro.session.store import JSONLSessionStore, new_session
from satsumaestro.tools import default_registry
from satsumaestro.util.errors import MaxIterationsError
from tests.fixtures.mock_provider import MockProvider


@pytest.fixture
def ws(tmp_path: Path) -> Path:
    root = tmp_path / "ws"
    (root / "sub").mkdir(parents=True)
    (root / "f").write_text("b\na\n", encoding="utf-8")
    (root / ".env").write_text("KEY=1\n", encoding="utf-8")
    (root / "server.key").write_text("KEY=1\n", encoding="utf-8")
    (root / "list0").write_bytes(b".env\0")
    (root / "sums").write_text("0  .env\n", encoding="utf-8")
    return root


def _verdict(command: str, ws: Path) -> str:
    matcher = SecretMatcher(_DEFAULT_SECRET_PATTERNS)
    return evaluate_auto_allow(command, jail=WorkspaceJail(ws), secrets=matcher).kind


@pytest.mark.parametrize(
    "command",
    [
        "arch -arm64 touch x",
        "arch -x86_64 rm -rf sub",
        "arch -arch arm64 sh -c 'touch x'",
        "arch -c ls",
        "arch -e A=1 ls",
        "arch -arm64 cat .env",
        "arch -h",
        "ls && arch -arm64 touch x",
    ],
)
def test_arch_with_arguments_is_not_read_only(ws: Path, command: str) -> None:
    assert _verdict(command, ws) == "reject"


def test_arch_alone_is_still_read_only(ws: Path) -> None:
    assert _verdict("arch", ws) == "allow"
    assert _verdict("uname -m && arch", ws) == "allow"


@pytest.mark.parametrize(
    "command",
    [
        "sort --files0-from=list0",
        "sort --files0-from list0",
        "sort --files0 list0",
        "sort -r --files0-from=list0",
        "wc --files0-from=list0",
        "du --files0-from=list0",
        "find -files0-from list0",
        "find . -files0-from list0 -name x",
        "file -f list0",
        "file -bf list0",
        "file --files-from list0",
        "file --files-from=list0",
        "shasum -c sums",
        "shasum -a 256 --check sums",
        "sha256sum --check=sums",
        "sha1sum -c sums",
        "md5sum -c sums",
    ],
)
def test_names_read_from_a_file_are_not_read_only(ws: Path, command: str) -> None:
    assert _verdict(command, ws) == "reject"


@pytest.mark.parametrize(
    "command",
    [
        "sort --files0-from=.env",
        "sort --files0-from .env",
        "wc --files0-from=.env",
        "du --files0-from=.env",
        "find . -files0-from .env",
        "file -f .env",
        "file --files-from=.env",
        "md5sum -c .env",
        "shasum --check .env",
        "sort -o out .env",
        "grep -r KEY .env",
        "uniq f .env",
        "cat .env; sort --files0-from=list0",
        "sort --files0-from=list0 && cat .env",
    ],
)
def test_a_refused_command_that_names_a_secret_file_is_secret(ws: Path, command: str) -> None:
    assert _verdict(command, ws) == "secret"


@pytest.mark.parametrize(
    "command",
    [
        "sort f",
        "sort -t, -k2 f",
        "sort --field-separator=, f",
        "wc -l f",
        "du -sh sub",
        "find . -name f",
        "file f",
        "file -b f",
        "shasum -a 256 f",
        "sha256sum f",
        "md5sum f",
    ],
)
def test_the_usual_forms_stay_read_only(ws: Path, command: str) -> None:
    assert _verdict(command, ws) == "allow"


def test_the_state_guard_reads_the_command_arch_runs(ws: Path) -> None:
    assert state_write_guard.check_bash("arch -arm64 cp f .satsuma/policy.md", ws) is not None
    assert state_write_guard.check_bash("arch && cat .satsuma/policy.md", ws) is None


@pytest.mark.parametrize(
    "command",
    [
        "arch -arm64 cat {}",
        "arch -arm64 cat f; cat {}",
        "arch -arm64 ls; cat {}",
        "arch -arm64 ls && cat {}",
        "arch -x86_64 -arch arm64 -d X wc -l {}",
        "arch -arm64 arch -x86_64 cat {}",
        "arch -arm64 sort --files0-from={}",
        "arch -arm64 git status; cat {}",
        "arch -d X; cat {}",
        "arch -arm64 -d -e cat {}",
        "arch -arm64 -d=-e cat {}",
        "arch -arm64 cat -e {}",
        "arch -arm64 -e X=1; cat {}",
    ],
)
def test_the_state_guard_reads_a_read_that_arch_runs_as_a_read(ws: Path, command: str) -> None:
    assert state_write_guard.check_bash(command.format(".satsuma/policy.md"), ws) is None
    assert state_write_guard.config_file_bash(command.format(".env"), ws) is None


_GIT_HOOK = (
    "-e GIT_CONFIG_COUNT=1 -e GIT_CONFIG_KEY_0=core.fsmonitor -e 'GIT_CONFIG_VALUE_0=touch made'"
)


@pytest.mark.parametrize(
    "command",
    [
        "arch -arm64 -e X=1 cat {}",
        "arch -arm64 -e=X=1 cat {}",
        "arch -arm64 --e X=1 cat {}",
        "arch -arm64 --e=X=1 cat {}",
        "arch -e X=1 -arm64 cat {}",
        "arch -arm64 -d Y -e X=1 cat {}",
        "arch -arm64 arch -x86_64 -e X=1 cat {}",
        "arch -arm64 cat f; arch -arm64 -e X=1 cat {}",
        f"arch -arm64 {_GIT_HOOK} git status {{}}",
    ],
)
def test_the_state_guard_does_not_read_arch_that_sets_a_variable_as_a_read(
    ws: Path, command: str
) -> None:
    assert state_write_guard.check_bash(command.format(".satsuma/policy.md"), ws) is not None
    assert state_write_guard.config_file_bash(command.format(".env"), ws) == ws / ".env"


@pytest.mark.parametrize(
    "command",
    [
        "arch -arm64 cp f {}",
        "arch -arm64 tee {}",
        "arch -arm64 sort -o {} f",
        "arch -arm64 arch -x86_64 cp f {}",
        "arch -arm64 -- cp f {}",
        "arch -arm64 /bin/cp f {}",
        "arch -arm64 cat f; cp f {}",
        "arch -arm64 git log --output={}",
    ],
)
def test_the_state_guard_still_reads_a_write_that_arch_runs_as_a_write(
    ws: Path, command: str
) -> None:
    assert state_write_guard.check_bash(command.format(".satsuma/out"), ws) is not None
    assert state_write_guard.config_file_bash(command.format(".env"), ws) == ws / ".env"


@pytest.mark.parametrize(
    "command",
    [
        "sort --files0-from={}",
        "sort --files0-from {}",
        "wc --files0-from={}",
        "du --files0-from={}",
        "find . -files0-from {}",
        "file -f {}",
        "file --files-from={}",
        "md5sum -c {}",
        "shasum --check {}",
        "date --reference={}",
        "date -ur1; cat {}",
    ],
)
def test_the_state_guard_reads_a_list_option_as_a_read(ws: Path, command: str) -> None:
    assert state_write_guard.check_bash(command.format(".satsuma/list0"), ws) is None
    assert state_write_guard.config_file_bash(command.format(".env"), ws) is None


@pytest.mark.parametrize(
    "command",
    [
        "sort -o {} f",
        "sort --output={} f",
        "sort --files0-from=list0 -o {}",
        "sort -T {} f",
        "file -C -m {}",
        "file -f list0 -C -m {}",
        "arch -arm64 sort --files0-from=list0 -o {}",
    ],
)
def test_the_state_guard_still_reads_a_write_option_as_a_write(ws: Path, command: str) -> None:
    assert state_write_guard.check_bash(command.format(".satsuma/out"), ws) is not None
    assert state_write_guard.config_file_bash(command.format(".env"), ws) == ws / ".env"


def test_the_state_guard_still_stops_a_find_that_deletes_after_a_list_option(ws: Path) -> None:
    (ws / ".satsuma").mkdir()
    assert state_write_guard.check_bash("find .satsuma -files0-from list0 -delete", ws) is not None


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
    ws: Path, mode: PermissionMode, command: str, prompter: _Capture, config: RuntimeConfig
) -> ToolResultBlock:
    provider = MockProvider(
        [ToolUse(id="b1", name="bash", input={"command": command}), MessageStop()]
    )
    rt = ConversationRuntime(
        session=new_session(ws, "mock-model"),
        provider=provider,  # type: ignore[arg-type]
        tools=default_registry(),
        policy=default_policy(mode),
        prompt_builder=SystemPromptBuilder(),
        store=JSONLSessionStore(),
        hooks=HookRunner(HookConfig(), ws),
        config=config,
    )
    with pytest.raises(MaxIterationsError):
        await rt.run_turn("go", prompter=prompter)  # type: ignore[arg-type]
    block = rt.session.messages[2].blocks[0]
    assert isinstance(block, ToolResultBlock)
    return block


@pytest.mark.parametrize(
    ("mode", "command", "made", "asks"),
    [
        # read-only mode stops the write inside arch before any card, as it stops a plain touch
        (PermissionMode.READ_ONLY, "arch -arm64 touch made.txt", "made.txt", False),
        (PermissionMode.WORKSPACE_WRITE, "arch -arm64 touch made.txt", "made.txt", True),
        (PermissionMode.READ_ONLY, "sort --files0-from=list0", "", True),
        (PermissionMode.WORKSPACE_WRITE, "sort --files0-from=list0", "", True),
    ],
)
async def test_the_runtime_does_not_run_it_unasked(
    ws: Path, mode: PermissionMode, command: str, made: str, asks: bool
) -> None:
    prompter = _Capture()
    block = await _run(ws, mode, command, prompter, RuntimeConfig(max_iterations=1))
    assert prompter.calls == ([command] if asks else [])
    assert asks or "read-only mode" in block.output
    assert "KEY=1" not in block.output
    assert not made or not (ws / made).exists()


_LISTS_A_SECRET = [
    "sort --files0-from=server.key",
    "md5sum -c server.key",
    "sort --files0-from=.env",
    "wc --files0-from=.env",
    "find . -files0-from .env",
    "file -f .env",
    "shasum --check .env",
]


@pytest.mark.parametrize("mode", [PermissionMode.READ_ONLY, PermissionMode.WORKSPACE_WRITE])
@pytest.mark.parametrize("command", _LISTS_A_SECRET)
async def test_secret_access_deny_denies_a_refused_command_that_names_a_secret_file(
    ws: Path, mode: PermissionMode, command: str
) -> None:
    config = RuntimeConfig(max_iterations=1, permission=PermissionConfig(secret_access="deny"))
    prompter = _Capture()
    block = await _run(ws, mode, command, prompter, config)
    assert prompter.calls == []
    assert "secret file access denied" in block.output
    assert "KEY=1" not in block.output


_ARCH_NEXT_TO_A_SECRET = ["arch -arm64 cat f; cat .env", "arch -arm64 ls; cat .env"]


@pytest.mark.parametrize("command", _ARCH_NEXT_TO_A_SECRET)
async def test_secret_access_deny_denies_a_secret_read_next_to_arch(ws: Path, command: str) -> None:
    config = RuntimeConfig(max_iterations=1, permission=PermissionConfig(secret_access="deny"))
    prompter = _Capture()
    block = await _run(ws, PermissionMode.WORKSPACE_WRITE, command, prompter, config)
    assert prompter.calls == []
    assert "secret file access denied" in block.output
    assert "KEY=1" not in block.output


@pytest.mark.parametrize("command", _ARCH_NEXT_TO_A_SECRET)
async def test_the_card_of_a_secret_read_next_to_arch_says_so(ws: Path, command: str) -> None:
    prompter = _Capture()
    await _run(
        ws, PermissionMode.WORKSPACE_WRITE, command, prompter, RuntimeConfig(max_iterations=1)
    )
    assert prompter.warnings == ["secret file: .env"]


async def test_arch_that_sets_a_variable_does_not_reach_the_state_directory(ws: Path) -> None:
    command = f"arch -arm64 {_GIT_HOOK} git status .satsuma"
    prompter = _Capture()
    block = await _run(
        ws, PermissionMode.WORKSPACE_WRITE, command, prompter, RuntimeConfig(max_iterations=1)
    )
    assert prompter.calls == []
    assert "write prohibited" in block.output


@pytest.mark.parametrize("command", ["arch -arm64 -e X=1 cat f; cat .env", "X=1 cat f; cat .env"])
async def test_a_variable_set_next_to_env_asks_as_a_settings_write(ws: Path, command: str) -> None:
    config = RuntimeConfig(max_iterations=1, permission=PermissionConfig(secret_access="deny"))
    prompter = _Capture()
    await _run(ws, PermissionMode.WORKSPACE_WRITE, command, prompter, config)
    assert prompter.warnings == ["agent settings file: .env"]


@pytest.mark.parametrize("command", _LISTS_A_SECRET)
async def test_the_card_of_a_refused_command_that_names_a_secret_file_says_so(
    ws: Path, command: str
) -> None:
    prompter = _Capture()
    await _run(
        ws, PermissionMode.WORKSPACE_WRITE, command, prompter, RuntimeConfig(max_iterations=1)
    )
    secret = ".env" if ".env" in command else "server.key"
    assert prompter.warnings == [f"secret file: {secret}"]


async def test_a_write_option_that_names_env_still_asks_as_a_settings_write(ws: Path) -> None:
    config = RuntimeConfig(max_iterations=1, permission=PermissionConfig(secret_access="deny"))
    prompter = _Capture()
    await _run(ws, PermissionMode.WORKSPACE_WRITE, "sort -o .env f", prompter, config)
    assert prompter.warnings == ["agent settings file: .env"]
