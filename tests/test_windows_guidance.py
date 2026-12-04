"""モデルへの案内（環境の節・bash ツールの説明）は、Windows のときだけ Git Bash を伝える。"""

from __future__ import annotations

import sys
from pathlib import Path

from satsumaestro.osdep.host import Host
from satsumaestro.prompt.builder import WINDOWS_SHELL_LINE, SystemPromptBuilder, env_lines
from satsumaestro.tools.builtins.bash import COMMAND_DESCRIPTION, Bash

WINDOWS = Host("windows", "AMD64")
POSIX = Host("posix", "arm64")


def test_posix_environment_is_unchanged(tmp_path: Path) -> None:
    lines = env_lines(tmp_path, "2026-12-05", POSIX).splitlines()
    assert lines[0] == "# Environment"
    assert lines[1] == f"- Working directory: {tmp_path}"
    assert lines[2].startswith("- Platform: ")
    assert lines[3] == "- Date: 2026-12-05"
    assert len(lines) == 4


def test_windows_environment_names_the_shell(tmp_path: Path) -> None:
    lines = env_lines(tmp_path, "2026-12-05", WINDOWS).splitlines()
    assert lines[1] == f"- Working directory: {tmp_path.as_posix()}"
    assert "\\" not in lines[1]
    assert lines[3] == WINDOWS_SHELL_LINE
    assert lines[4] == "- Date: 2026-12-05"
    assert "Git Bash" in WINDOWS_SHELL_LINE and "forward slashes" in WINDOWS_SHELL_LINE
    assert "C:\\Users\\me is /c/Users/me" in WINDOWS_SHELL_LINE


def test_the_builder_uses_the_environment_of_this_os(tmp_path: Path) -> None:
    lines = SystemPromptBuilder._env_lines(None, tmp_path).splitlines()  # type: ignore[arg-type]
    assert (WINDOWS_SHELL_LINE in lines) == (sys.platform == "win32")


def test_the_bash_tool_names_the_shell_it_runs() -> None:
    described = Bash.spec.input_schema["properties"]["command"]["description"]
    assert described == COMMAND_DESCRIPTION
    if sys.platform == "win32":
        assert described == "Shell command to run with Git Bash (bash) from the workspace root."
    else:
        assert described == "Shell command to run with /bin/sh from the workspace root."
