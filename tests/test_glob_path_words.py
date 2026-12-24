"""The deletion and state-write checks read a glob in a path the way the shell may expand it."""

from __future__ import annotations

import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

from satsumaestro.engine.events import MessageStop, TextDelta, ToolUse
from satsumaestro.osdep.shell_glob import MAX_GLOBS, path_globs
from satsumaestro.security import command_words, deletion_guard, state_write_guard
from satsumaestro.security.command_words import CommandTooComplex
from satsumaestro.security.deletion_guard import PROHIBITED_DELETION_PREFIX, _shell_matches
from satsumaestro.security.enforcer import PermissionMode
from satsumaestro.security.state_write_guard import PROHIBITED_STATE_WRITE_PREFIX
from tests.test_glob_program_names import _run_bash
from tests.test_p145_plan_exit_nudge import _runtime
from tests.test_p232_state_write_guard import _Capture, _outputs


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    ws = tmp_path / "work"
    (ws / ".satsuma").mkdir(parents=True)
    (ws / ".satsuma" / "policy.md").write_text("rules\n", encoding="utf-8")
    (ws / "build" / ".cache").mkdir(parents=True)
    (ws / "src").mkdir()
    (ws / "notes.md").write_text("notes\n", encoding="utf-8")
    (ws / ".env").write_text("KEY=1\n", encoding="utf-8")
    return ws


def _deletion_refused(command: str, cwd: Path) -> bool:
    reason = deletion_guard.check_bash(command, cwd)
    return reason is not None and reason.startswith(PROHIBITED_DELETION_PREFIX)


def _write_refused(command: str, cwd: Path) -> bool:
    reason = state_write_guard.check_bash(command, cwd)
    return reason is not None and reason.startswith(PROHIBITED_STATE_WRITE_PREFIX)


@pytest.mark.parametrize(
    ("word", "dots"),
    [
        (".?", {".."}),
        (".*", {".", ".."}),
        (".[.]", {".."}),
        ("..*", {".."}),
        (".?/work", {"../work"}),
        ("a/.*/b", {"a/./b", "a/../b"}),
        # The ! may have been quoted, and then [!.] matches a dot
        (".[!.]*", {".."}),
    ],
)
def test_a_part_that_starts_with_a_dot_is_also_read_as_dot_and_dot_dot(
    word: str, dots: set[str]
) -> None:
    globs = path_globs(word)
    assert globs is not None
    assert dots <= set(globs)


@pytest.mark.parametrize("word", [".??*", "..?", "*", "?.", "a*/b", ".satsum?"])
def test_a_glob_that_cannot_match_dot_or_dot_dot_is_read_as_before(word: str) -> None:
    assert path_globs(word) == [word]


def test_too_many_readings_of_a_path_are_none() -> None:
    assert path_globs("/".join([".*"] * 4)) is None
    assert len(path_globs("/".join([".*"] * 3)) or []) <= MAX_GLOBS


def test_a_long_path_of_dot_globs_is_none_at_once() -> None:
    assert path_globs("/".join([".*"] * 40)) is None


def test_widened_brackets_and_dot_parts_count_together() -> None:
    # The three brackets widen to 12 globs and the two dot parts to 9 forms of each
    assert len(path_globs("a/[^a][^a][^a]") or []) == 12
    assert len(path_globs(".*/.*/a") or []) == 9
    assert path_globs(".*/.*/[^a][^a][^a]") is None


def test_past_the_limit_the_brackets_of_a_part_stand_for_any_rest_of_it() -> None:
    assert path_globs("a" + "[^b]" * 40 + "/x[^y]") == ["a*/x*"]


def _shells() -> list[str]:
    return [found for name in ("sh", "bash", "dash") if (found := shutil.which(name))]


def _guard_word(written: str) -> str:
    tokens = command_words.tokenize(f"x {written}")
    assert tokens is not None
    return tokens[1].text


# Words as written in a command run in build: the shell removes the quotes before it expands
PATH_WORDS = [
    ".?",
    ".*",
    ".[.]",
    ".[!.]*",
    ".??*",
    ".?/.satsuma",
    ".*/.satsum[[:alpha:]]",
    "../.satsum[^x]",
    "../.satsum[[=a=]]",
    "../.satsum[[.a.]]",
    "'../.satsum'[[:lower:]]",
    ".c[[:alpha:]]che",
    ".?/.satsuma/polic[[:alpha:]].md",
]


@pytest.mark.posix_only
@pytest.mark.parametrize("shell", _shells())
def test_every_path_the_shell_expands_is_read(workspace: Path, shell: str) -> None:
    here = workspace / "build"
    script = "; ".join(
        f"for f in {word}; do printf '%s\\t%s\\n' {i} \"$f\"; done"
        for i, word in enumerate(PATH_WORDS)
    )
    out = subprocess.run(
        [shell, "-c", script], cwd=here, capture_output=True, text=True, check=True
    ).stdout
    missed = []
    for line in out.splitlines():
        index, name = line.split("\t")
        word = _guard_word(PATH_WORDS[int(index)])
        # A glob that matches nothing stays as it is written
        if name != word and name not in _shell_matches(word, here):
            missed.append((PATH_WORDS[int(index)], name))
    assert missed == []


@pytest.mark.parametrize(
    "command",
    [
        "rm -rf .satsum[[:alpha:]]",
        "rm -rf .satsum[^x]",
        "rm -rf .satsum[[=a=]]",
        "rm -rf .satsum[[.a.]]",
        "rm -rf .satsu[[:alpha:]]a",
        "rm -rf '.satsum'[[:lower:]]",
        "rm -rf .satsum[[:alpha:]]/policy.md",
        "rm -rf .?/work",
        "rm -rf .*/work",
        "rm -rf .[.]/work",
        "rm -rf build/.?",
        "find .satsum[[:alpha:]] -delete",
        "find .?/work -delete",
        "find .[^x]atsuma -delete",
        'cd "$X" && rm -rf .satsum[[:alpha:]]',
        'cd "$X" && rm -rf .?/x',
        'cd "$X" && find .satsum[[:alpha:]] -delete',
        'cd "$X" && find .?/x -delete',
        # From build, only the unknown place may reach the state directory by its name
        'cd build && cd "$X" && rm -rf .satsum[[:alpha:]]',
        'cd build && cd "$X" && find .satsum[^x] -delete',
        "cd .? && rm -rf work",
        "cd .satsum[[:alpha:]] && rm -rf *",
        "cd build && rm -rf .?/.satsum[[:alpha:]]",
    ],
)
def test_a_deletion_through_a_path_glob_is_refused(workspace: Path, command: str) -> None:
    assert _deletion_refused(command, workspace)


@pytest.mark.parametrize(
    "command",
    [
        "rm -rf build/x[[:alpha:]]",
        "rm -rf build/.c[[:alpha:]]che",
        "rm -rf build/.??*",
        "cd build && rm -rf .??*",
        "rm -rf ..?/x",
        "rm -rf src/*",
    ],
)
def test_a_path_glob_that_deletes_nothing_guarded_passes(workspace: Path, command: str) -> None:
    assert deletion_guard.check_bash(command, workspace) is None


@pytest.mark.parametrize(
    "command", ["cd build && rm -rf .*", "cd build && rm -rf .[!.]*", "rm -rf build/.*"]
)
def test_a_glob_that_may_be_dot_dot_counts_the_directory_above(
    workspace: Path, command: str
) -> None:
    # sh and dash expand it to .. as well, which is the workspace from build
    reason = deletion_guard.check_bash(command, workspace)
    assert reason is not None and "directory above it" in reason


# Only a wider reading of these globs matches build, so the shell may fail to move and stay
UNSURE_MOVES = [
    "cd buil[!d]",
    "cd 'buil[!d]'",
    "cd buil[[:digit:]]",
    "cd bu[!i]ld",
    "cd src/../buil[!d]",
    "cd buil[!d] || true",
    "cd buil[^d]",
    "pushd buil[!d]",
    "cd .?",
]


@pytest.mark.parametrize("move", UNSURE_MOVES)
def test_a_move_that_only_a_wider_reading_follows_keeps_the_place(
    workspace: Path, move: str
) -> None:
    assert _deletion_refused(f"{move}; find . -delete", workspace)
    assert _deletion_refused(f"{move}; rm -rf .satsuma", workspace)
    assert _write_refused(f"{move}; cp notes.md .sat*/policy.md", workspace)


@pytest.mark.parametrize("move", ["cd buil[!d]", "pushd buil[[:digit:]]"])
def test_a_move_that_only_a_wider_reading_follows_is_judged_there_too(
    workspace: Path, move: str
) -> None:
    assert _deletion_refused(f"{move}; rm -rf ../.satsuma", workspace)
    assert _write_refused(f"{move}; cp ../notes.md ../.satsuma/policy.md", workspace)


@pytest.mark.parametrize("word", ["build", "buil?", "b*d", "buil[d]", "bu*/"])
def test_a_move_that_every_shell_reads_alike_leaves_the_place(workspace: Path, word: str) -> None:
    assert deletion_guard.check_bash(f"cd {word}; find . -delete", workspace) is None
    write = f"cd {word}; cp ../notes.md .sat*/policy.md"
    assert state_write_guard.check_bash(write, workspace) is None


def test_a_move_to_a_name_with_an_open_bracket_leaves_the_place(workspace: Path) -> None:
    # No shell reads a [ that does not close as a glob
    (workspace / "x[").mkdir()
    assert deletion_guard.check_bash("cd x[; find . -delete", workspace) is None


def test_a_move_to_the_one_match_of_the_glob_as_written_is_judged_there(tmp_path: Path) -> None:
    # A shell that never matches . and .. moves into the one folder that .* matches
    ws = tmp_path / "work"
    (ws / ".satsuma").mkdir(parents=True)
    (ws / ".satsuma" / "policy.md").write_text("rules\n", encoding="utf-8")
    (ws / "notes.md").write_text("notes\n", encoding="utf-8")
    assert _deletion_refused("cd .*; rm -rf policy.md", ws)
    assert _write_refused("cd .*; cp ../notes.md policy.md", ws)


def test_a_move_with_one_match_as_written_may_still_end_at_another(workspace: Path) -> None:
    # dash reads [^b] as ^ or b and moves to build, while sh reads it as not b and may pick src
    assert _deletion_refused("cd [^b]*; rm -rf ../x", workspace)
    assert deletion_guard.check_bash("cd build; rm -rf ../x", workspace) is None


@pytest.mark.posix_only
@pytest.mark.parametrize("shell", _shells())
def test_the_shell_stays_where_only_a_wider_reading_matches(workspace: Path, shell: str) -> None:
    # The first six: sh, bash and dash read these alike, and none of them matches build
    for move in UNSURE_MOVES[:6]:
        out = subprocess.run(
            [shell, "-c", f"{move} 2>/dev/null; pwd -P"],
            cwd=workspace,
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        assert Path(out.strip()) == workspace.resolve(), move


@pytest.mark.parametrize(
    "command",
    [
        "cp notes.md .satsum[[:alpha:]]/policy.md",
        "cp notes.md .satsum[^x]/policy.md",
        "cp notes.md .*/work/.satsum[[:alpha:]]/policy.md",
        "cd .satsum[[:alpha:]] && cp ../notes.md policy.md",
        'cd "$X" && cp notes.md .satsum[[:alpha:]]/policy.md',
        'cd build && cd "$X" && cp notes.md .satsum[[:alpha:]]/policy.md',
        "cd build && cp ../notes.md .?/.satsum[[.a.]]/policy.md",
    ],
)
def test_a_state_write_through_a_path_glob_is_refused(workspace: Path, command: str) -> None:
    assert _write_refused(command, workspace)


@pytest.mark.parametrize(
    "command",
    [
        # Nothing matches, so the shell keeps the word and there is no such directory to write in
        "touch .satsum[[:alpha:]]/new.md",
        "cp notes.md build/x[[:alpha:]]",
        "cd build && cp ../notes.md .c[[:alpha:]]che/x",
    ],
)
def test_a_path_glob_that_writes_elsewhere_passes(workspace: Path, command: str) -> None:
    assert state_write_guard.check_bash(command, workspace) is None


@pytest.mark.parametrize(
    "command",
    [
        "cp notes.md .e[[:alpha:]]v",
        'cd "$X" && cp notes.md .e[[:alpha:]]v',
        'cd build && cd "$X" && cp notes.md .e[[:alpha:]]v',
    ],
)
def test_a_settings_file_written_through_a_path_glob_asks(workspace: Path, command: str) -> None:
    assert state_write_guard.config_file_bash(command, workspace) is not None


@pytest.mark.parametrize(
    "check",
    [deletion_guard.check_bash, state_write_guard.check_bash],
    ids=["deletion", "state-write"],
)
def test_a_path_glob_with_too_many_readings_is_input_too_complex(
    workspace: Path, check: Callable[[str, Path], str | None]
) -> None:
    with pytest.raises(CommandTooComplex, match="too many paths"):
        check("rm -rf " + "/".join([".*"] * 4), workspace)


async def test_the_runtime_refuses_a_deletion_through_a_class_glob(workspace: Path) -> None:
    output = await _run_bash(workspace, "rm -rf .satsum[[:alpha:]]")
    assert output.startswith(PROHIBITED_DELETION_PREFIX)
    assert (workspace / ".satsuma" / "policy.md").exists()


async def test_the_runtime_refuses_a_deletion_after_a_move_the_shell_may_not_make(
    workspace: Path,
) -> None:
    output = await _run_bash(workspace, "cd buil[!d]; find . -delete")
    assert output.startswith(PROHIBITED_DELETION_PREFIX)
    assert (workspace / ".satsuma" / "policy.md").exists()
    assert (workspace / "notes.md").exists()


async def test_the_runtime_refuses_a_write_through_a_class_glob(workspace: Path) -> None:
    output = await _run_bash(workspace, "cp notes.md .satsum[[:alpha:]]/policy.md")
    assert output.startswith(PROHIBITED_STATE_WRITE_PREFIX)
    assert (workspace / ".satsuma" / "policy.md").read_text(encoding="utf-8") == "rules\n"


_WRITE_TOOLS = ["write_file", "edit_file", "append_file", "notebook_edit"]


@pytest.mark.parametrize("tool", _WRITE_TOOLS)
@pytest.mark.parametrize(
    "path",
    [
        ".satsum*/policy.md",
        ".satsum?/policy.md",
        ".satsum[[:alpha:]]/policy.md",
        ".satsum[^x]/policy.md",
        "/".join([".*"] * 4) + "/x.txt",
        "/".join([".?"] * 7) + "/x.txt",
        ".en?",
        ".e[[:alpha:]]v",
    ],
)
def test_a_write_tool_writes_the_path_as_written(workspace: Path, tool: str, path: str) -> None:
    # The file tools do not expand globs, so a glob in their path names only itself
    assert state_write_guard.check_tool(tool, path, workspace) is None
    assert state_write_guard.config_file_tool(tool, path, workspace) is None


@pytest.mark.parametrize("tool", _WRITE_TOOLS)
def test_a_write_tool_path_into_the_state_directory_is_still_refused(
    workspace: Path, tool: str
) -> None:
    reason = state_write_guard.check_tool(tool, ".satsuma/policy.md", workspace)
    assert reason is not None and reason.startswith(PROHIBITED_STATE_WRITE_PREFIX)
    settings = state_write_guard.config_file_tool(tool, ".env", workspace)
    assert settings == workspace.resolve() / ".env"


def test_a_write_tool_path_like_the_plan_folder_gets_no_plan_guidance(workspace: Path) -> None:
    plan = ".satsuma/plans/x.md"
    (workspace / ".satsuma" / "plans").mkdir()
    (workspace / ".satsuma" / "plans" / "y.md").write_text("plan\n", encoding="utf-8")
    guidance = state_write_guard.plan_dir_guidance
    assert guidance("write_file", ".satsuma/plans/y.md", workspace, plan) is not None
    assert guidance("write_file", ".satsum*/plans/y.md", workspace, plan) is None


@pytest.mark.posix_only
@pytest.mark.parametrize("folder", ["/".join([".*"] * 4), ".satsum*"])
async def test_the_runtime_writes_a_glob_path_as_written(workspace: Path, folder: str) -> None:
    # Windows does not take * in a file name
    (workspace / folder).mkdir(parents=True)
    rt, script = _runtime(workspace)
    rt.set_mode(main="code", sub=PermissionMode.DANGER_FULL_ACCESS)
    path = f"{folder}/policy.md"
    script[:] = [
        [
            ToolUse(id="w1", name="write_file", input={"path": path, "content": "x\n"}),
            MessageStop(),
        ],
        [TextDelta(text="ok"), MessageStop()],
    ]
    await rt.run_turn("write it", _Capture())
    assert not _outputs(rt)["w1"].is_error
    assert (workspace / path).read_text(encoding="utf-8") == "x\n"
    assert (workspace / ".satsuma" / "policy.md").read_text(encoding="utf-8") == "rules\n"
