"""Commands of several lines are judged line by line by the state-directory guard."""

from __future__ import annotations

from pathlib import Path

import pytest

from satsumaestro.engine.events import MessageStop, TextDelta, ToolUse
from satsumaestro.security.state_write_guard import (
    PROHIBITED_STATE_WRITE_PREFIX,
    check_bash,
    config_file_bash,
)
from tests.test_p145_plan_exit_nudge import _runtime
from tests.test_p232_state_write_guard import _Capture, _outputs


@pytest.fixture
def ws(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.delenv("SATSUMA_CONFIG_HOME", raising=False)
    (tmp_path / ".satsuma").mkdir()
    (tmp_path / ".satsuma" / "policy.md").write_text("mode: workspace-write\n")
    return tmp_path


@pytest.mark.parametrize(
    "command",
    [
        "echo hi\ncp a .satsuma/policy.md",
        "ls\nsed -i '' s/a/b/ .satsuma/policy.md",
        "cat x\ntouch .satsuma/policy.md",
        "cat x\n\ntouch .satsuma/policy.md\n",
        "ls &&\ncp a .satsuma/policy.md",
        "ls &&\n\ncp a .satsuma/policy.md",
        "ls ||\n \t\n\ntouch .satsuma/policy.md",
        "ls |\n\ntee .satsuma/policy.md",
        "ls &&\r\ncp a .satsuma/policy.md",
        "ls && cat x\ncp a .satsuma/policy.md",
        "ls | wc -l \r\ncp a .satsuma/policy.md",
        "echo 'a\nb'\ncp a .satsuma/policy.md",
    ],
)
def test_a_write_on_a_later_line_is_refused(ws: Path, command: str) -> None:
    reason = check_bash(command, ws)
    assert reason is not None and reason.startswith(PROHIBITED_STATE_WRITE_PREFIX), command


@pytest.mark.parametrize(
    "command",
    [
        "cat .satsuma/policy.md\nls",
        "ls .satsuma\n\ngrep -rn mode .satsuma\n",
        "ls &&\ncat .satsuma/policy.md",
        "ls .satsuma |\nwc -l",
        "\ncat .satsuma/policy.md",
        "ls &&\n\ncat .satsuma/policy.md",
        "ls ||\n\n\ncat .satsuma/policy.md",
        "ls &&\n \t\ncat .satsuma/policy.md",
        "cat .satsuma/policy.md |\n\nhead -3 |\n\nwc -l",
        "ls &&\r\ncat .satsuma/policy.md",
        "ls &&\r\n\r\ncat .satsuma/policy.md",
    ],
)
def test_reads_on_several_lines_are_left_alone(ws: Path, command: str) -> None:
    assert check_bash(command, ws) is None, command


def test_a_settings_file_write_on_a_later_line_is_found(ws: Path) -> None:
    assert config_file_bash("echo hi\ncp a .env", ws) == ws / ".env"
    assert config_file_bash("cat .env\nls", ws) is None


def test_a_blank_line_after_an_operator_does_not_end_the_command(ws: Path) -> None:
    assert config_file_bash("ls &&\n\ncat .env", ws) is None
    assert config_file_bash("cat .env |\n\nwc -l", ws) is None
    assert config_file_bash("ls &&\n\ncp a .env", ws) == ws / ".env"


async def test_a_later_line_is_refused_before_the_card_in_full_access(tmp_path: Path) -> None:
    rt, script = _runtime(tmp_path)
    (tmp_path / ".satsuma" / "policy.md").write_text("mode: workspace-write\n")
    (tmp_path / "notes.md").write_text("mode: allow\n")
    rt.set_mode(main="code", sub="danger-full-access")
    command = "ls\ncp notes.md .satsuma/policy.md"
    script[:] = [
        [ToolUse(id="b1", name="bash", input={"command": command}), MessageStop()],
        [TextDelta(text="ok"), MessageStop()],
    ]
    user = _Capture()
    summary = await rt.run_turn("copy it", user)  # type: ignore[arg-type]
    assert user.asked == []
    assert _outputs(rt)["b1"].output.startswith(PROHIBITED_STATE_WRITE_PREFIX)
    assert summary.state_write_blocks == 1
    assert (tmp_path / ".satsuma" / "policy.md").read_text() == "mode: workspace-write\n"
