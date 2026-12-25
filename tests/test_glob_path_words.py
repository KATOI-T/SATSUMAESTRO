"""The deletion and state-write checks read a glob in a path the way the shell may expand it."""

from __future__ import annotations

import shutil
import subprocess
import sys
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
from tests.test_shell_glob import _has_locale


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
    "command",
    [
        # sh on macOS orders letters a A b B in most locales, so [A-Z] takes s
        "rm -rf .sat[A-Z]uma",
        "rm -rf .sat[R-T]uma",
        "rm -rf ../wor[A-Z]",
        "rm -rf ../[U-X]ork",
        "find .sat[A-Z]uma -delete",
        "cd build; rm -rf ../.sat[A-Z]uma",
        "cd .sat[A-Z]uma; rm -rf policy.md",
        'cd "$X" && rm -rf .sat[A-Z]uma',
        # An end that is no letter or digit has no order that is known
        "rm -rf .sat[+-z]uma",
        "rm -rf ../wor[A-_]",
    ],
)
def test_a_deletion_through_a_range_some_locale_reads_wider_is_refused(
    workspace: Path, command: str
) -> None:
    assert _deletion_refused(command, workspace)


@pytest.mark.parametrize(
    "command", ["cp notes.md .sat[A-Z]uma/policy.md", "cd .sat[R-T]uma; cp ../notes.md policy.md"]
)
def test_a_state_write_through_a_range_some_locale_reads_wider_is_refused(
    workspace: Path, command: str
) -> None:
    assert _write_refused(command, workspace)


def test_a_settings_file_written_through_a_range_asks(workspace: Path) -> None:
    assert state_write_guard.config_file_bash("cp notes.md .e[M-O]v", workspace) is not None


@pytest.mark.parametrize(
    "command",
    [
        "rm -rf build[0-9]",
        "rm -rf buil[a-z]",
        "rm -rf ../wor[0-9]",
        "rm -rf ../[0-9]*",
        "rm -rf .sat[0-9]uma",
        "cd build; rm -rf .[a-z]*",
        "cd build; rm -rf .[A-Za-z0-9]*",
    ],
)
def test_a_range_that_deletes_nothing_guarded_passes(workspace: Path, command: str) -> None:
    assert deletion_guard.check_bash(command, workspace) is None


@pytest.mark.parametrize(
    "command", ["rm -rf ../caf[a-z]", "rm -rf ../caf[d-f]", "rm -rf ../[a-z]af?"]
)
def test_a_range_of_letters_may_take_a_letter_with_an_accent(tmp_path: Path, command: str) -> None:
    ws = _files(tmp_path / "caf\u00e9")
    assert _deletion_refused(command, ws)
    assert deletion_guard.check_bash("rm -rf ../caf[0-9]x", ws) is None


@pytest.mark.posix_only
def test_sh_reads_a_range_of_capitals_wider_where_the_locale_orders_so(workspace: Path) -> None:
    # The fact the reading stands on; it holds for the sh of macOS, and bash 5 reads as in C
    if sys.platform != "darwin" or not _has_locale("en_US.UTF-8"):
        pytest.skip("needs the sh of macOS and its en_US.UTF-8 locale")
    done = subprocess.run(
        ["/bin/sh", "-c", "echo .sat[A-Z]uma"],
        cwd=workspace,
        env={"PATH": "/usr/bin:/bin", "LC_ALL": "en_US.UTF-8"},
        capture_output=True,
        text=True,
        check=True,
    )
    assert done.stdout.strip() == ".satsuma"


@pytest.mark.parametrize(
    "command", ["cd build && rm -rf .*", "cd build && rm -rf .[!.]*", "rm -rf build/.*"]
)
def test_a_glob_that_may_be_dot_dot_counts_the_directory_above(
    workspace: Path, command: str
) -> None:
    # sh and dash expand it to .. as well, which is the workspace from build
    reason = deletion_guard.check_bash(command, workspace)
    assert reason is not None and "directory above it" in reason


# What -execdir runs is read from a place the command does not name: the folder of each match
_IN_EXECDIR = "find . -maxdepth 1 -name build -execdir {} ';'"


@pytest.mark.parametrize(
    "inner",
    [
        "find build/.? -delete",
        "find build/.[.] -delete",
        "find build/.[!x] -delete",
        "find b*/.? -delete",
        "find build/.cache/.?/.? -delete",
        "find src build/.? -delete",
        "find -L build/.? -delete",
        "find build/.? -name policy.md -delete",
        "find build/.? -path 'build/../.satsuma/*' -delete",
        "find .?/.? -path '../../.satsuma/*' -delete",
        "sh -c 'find build/.? -delete'",
        "sh -c 'find build/.? -exec rm -rf {} +'",
    ],
)
def test_a_find_start_point_that_may_be_dot_dot_is_placed_like_dot_dot(
    workspace: Path, inner: str
) -> None:
    # build/.? may be build/.., the unknown place itself, which may hold the state directory
    assert _deletion_refused(_IN_EXECDIR.format(inner), workspace)
    assert _deletion_refused(_IN_EXECDIR.format(inner.replace(".?", "..")), workspace)


def test_a_find_start_point_that_may_be_dot_dot_is_placed_so_under_okdir(workspace: Path) -> None:
    command = "find . -maxdepth 1 -name build -okdir find build/.? -delete ';'"
    assert _deletion_refused(command, workspace)


@pytest.mark.parametrize("start", ["build/.?", "build/.[.]", "b*/.?", "build/.."])
def test_a_state_write_from_a_find_start_point_that_may_be_dot_dot_is_refused(
    workspace: Path, start: str
) -> None:
    inner = f"sh -c 'find {start} -name policy.md -exec cp notes.md {{}} \\;'"
    assert _write_refused(_IN_EXECDIR.format(inner), workspace)


@pytest.mark.parametrize(
    "inner",
    [
        "find build/.cache -delete",
        "find build/.c* -delete",
        "find build/.cach? -delete",
        "find build/.cache/.? -delete",
        "find build/.? -name '*.pyc' -delete",
        "find build/.? -maxdepth 0 -delete",
        "find build/.? -name policy.md -print",
        # find shows the paths under build/.. with that head, which ./.satsuma/* does not match
        "find build/.? -path './.satsuma/*' -delete",
    ],
)
def test_a_find_start_point_in_an_unknown_place_that_reaches_nothing_guarded_passes(
    workspace: Path, inner: str
) -> None:
    assert deletion_guard.check_bash(_IN_EXECDIR.format(inner), workspace) is None
    written_out = _IN_EXECDIR.format(inner.replace(".?", ".."))
    assert deletion_guard.check_bash(written_out, workspace) is None


def test_a_find_start_point_named_like_a_folder_above_is_placed_there(workspace: Path) -> None:
    # Two folders above the workspace, that name is the folder that holds the workspace
    inner = f"find {workspace.parent.name} -delete"
    assert _deletion_refused(_IN_EXECDIR.format(inner), workspace)
    assert deletion_guard.check_bash(_IN_EXECDIR.format(inner + "x"), workspace) is None


def test_a_find_start_point_deeper_than_the_workspace_is_placed_nowhere(workspace: Path) -> None:
    state = workspace.resolve() / ".satsuma"
    assert deletion_guard._nearest_above(("*",), state) == workspace.resolve()
    # More folders deep than the workspace is, so it cannot be the workspace or a folder above
    assert deletion_guard._nearest_above(("*",) * 40, state) is None


@pytest.mark.posix_only
def test_sh_starts_the_inner_find_above_its_place_through_a_dot_glob(workspace: Path) -> None:
    command = _IN_EXECDIR.format("find build/.? -name policy.md -print")
    done = subprocess.run(
        ["/bin/sh", "-c", command], cwd=workspace, capture_output=True, text=True, check=False
    )
    if "build/.." not in done.stdout:
        pytest.skip("this sh does not expand .? to ..")
    assert done.stdout.split() == ["build/../.satsuma/policy.md"]


async def test_the_runtime_refuses_a_find_from_a_dot_glob_under_execdir(workspace: Path) -> None:
    output = await _run_bash(workspace, _IN_EXECDIR.format("find build/.? -delete"))
    assert output.startswith(PROHIBITED_DELETION_PREFIX)
    assert (workspace / ".satsuma" / "policy.md").exists()
    assert (workspace / "notes.md").exists()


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


def _files(ws: Path) -> Path:
    (ws / ".satsuma").mkdir(parents=True)
    (ws / ".satsuma" / "policy.md").write_text("rules\n", encoding="utf-8")
    (ws / "build").mkdir()
    (ws / "notes.md").write_text("notes\n", encoding="utf-8")
    return ws


@pytest.fixture
def bracketed(tmp_path: Path) -> Path:
    # The workspace is w[1]; the glob w[1] matches the folder w1 next to it, with the same files
    _files(tmp_path / "w1")
    return _files(tmp_path / "w[1]")


@pytest.fixture
def below_bracket(tmp_path: Path) -> Path:
    # The workspace is in a[1]; the glob a[1] matches the empty folder a1 next to it
    (tmp_path / "a1").mkdir()
    return _files(tmp_path / "a[1]" / "work")


# The checks read a word without its quotes, so they read it as a glob and as the name written
@pytest.mark.parametrize(
    "command",
    [
        "rm -rf '../w[1]'",
        "cd build; rm -rf '../../w[1]'",
        "rm -rf '../w[1]/.satsuma'",
        "cd build; rm -rf '../../w[1]/.satsuma/policy.md'",
        "cd build; cd '../../w[1]'; rm -rf .satsuma",
        "cd build; cd '../../w[1]'; find . -delete",
        "cd '../w[1]'; rm -rf .satsuma",
    ],
)
def test_a_deletion_through_the_name_as_written_is_refused(bracketed: Path, command: str) -> None:
    assert _deletion_refused(command, bracketed)


def test_a_deletion_of_the_absolute_name_as_written_is_refused(bracketed: Path) -> None:
    assert _deletion_refused(f"rm -rf '{bracketed}'", bracketed)


@pytest.mark.parametrize(
    "command",
    [
        "cp notes.md '../w[1]/.satsuma/policy.md'",
        "cd build; cp ../notes.md '../../w[1]/.satsuma/policy.md'",
        "cd build; cd '../../w[1]'; cp notes.md .satsuma/policy.md",
    ],
)
def test_a_state_write_through_the_name_as_written_is_refused(
    bracketed: Path, command: str
) -> None:
    assert _write_refused(command, bracketed)


@pytest.fixture
def ranged(tmp_path: Path) -> Path:
    # The workspace is w[A-Z]; a range read by the locale matches wa next to it, which has new.md
    beside = _files(tmp_path / "wa")
    (beside / ".satsuma" / "new.md").write_text("", encoding="utf-8")
    (beside / "extra.md").write_text("", encoding="utf-8")
    return _files(tmp_path / "w[A-Z]")


# A write may make the name as written, so that name counts before it is there
@pytest.mark.parametrize(
    "command",
    [
        "cp notes.md '../w[A-Z]/.satsuma/new.md'",
        "cd build; cp ../notes.md '../../w[A-Z]/.satsuma/new.md'",
        "touch '../w[A-Z]/.satsuma/new.md'",
        "mv notes.md '../w[A-Z]/.satsuma/new.md'",
    ],
)
def test_a_state_write_to_a_new_name_as_written_is_refused(ranged: Path, command: str) -> None:
    assert _write_refused(command, ranged)


def test_a_state_write_to_a_new_name_beside_the_match_of_a_class_is_refused(
    bracketed: Path,
) -> None:
    (bracketed.parent / "w1" / ".satsuma" / "new.md").write_text("", encoding="utf-8")
    assert _write_refused("cp notes.md '../w[1]/.satsuma/new.md'", bracketed)


@pytest.mark.parametrize(
    "command",
    [
        "cp notes.md '../w[A-Z]/extra.md'",
        "cp notes.md '../w[A-Z]/build/new.md'",
        "cp notes.md ../wa/.satsuma/new.md",
    ],
)
def test_a_write_to_a_new_name_as_written_outside_the_state_passes(
    ranged: Path, command: str
) -> None:
    assert state_write_guard.check_bash(command, ranged) is None


def test_a_state_write_to_a_new_absolute_name_from_an_unknown_place_is_refused(
    ranged: Path,
) -> None:
    assert _write_refused(f"cd \"$X\"; cp notes.md '{ranged}/.satsuma/new.md'", ranged)


def test_a_new_absolute_name_read_in_an_unknown_place_is_a_path_of_the_write(ranged: Path) -> None:
    # The shell that find runs in each folder has no known place, and only it reads the name
    command = f"find build -execdir sh -c \"cp notes.md '{ranged}/.satsuma/new.md'\" ';'"
    paths = state_write_guard._mentioned_paths(command, ranged.resolve(), find_patterns=False)
    assert ranged.resolve() / ".satsuma" / "new.md" in paths


def test_a_deletion_does_not_count_a_name_as_written_that_is_not_there(ranged: Path) -> None:
    command = "rm -rf '../w[A-Z]/.satsuma/new.md'"
    assert deletion_guard.check_bash(command, ranged) is None
    targets = deletion_guard.bash_targets(command, ranged)
    assert [t.parent.parent.name for t in targets] == ["wa"]
    absolute = f"cd \"$X\"; rm -rf '{ranged}/.satsuma/new.md'"
    assert deletion_guard.check_bash(absolute, ranged) is None


@pytest.mark.parametrize(
    "command",
    ["rm -rf ../w1", "rm -rf ../w?", "rm -rf ../w1/.satsuma", "rm -rf buil[d]", "rm -rf ../w[2]"],
)
def test_a_deletion_beside_the_bracketed_workspace_passes(bracketed: Path, command: str) -> None:
    assert deletion_guard.check_bash(command, bracketed) is None


def test_the_folder_that_the_glob_matches_is_still_judged(bracketed: Path) -> None:
    # Here the workspace is w1: a bare ../../w[1] moves into it, and a quoted one into w[1]
    beside = bracketed.parent / "w1"
    assert _deletion_refused("cd build; cd ../../w[1]; rm -rf .satsuma", beside)
    assert _write_refused("cd build; cd ../../w[1]; cp notes.md .satsuma/policy.md", beside)
    assert _deletion_refused("cd build; rm -rf ../../w[1]/.satsuma", beside)


def test_a_state_write_beside_the_bracketed_workspace_passes(bracketed: Path) -> None:
    assert state_write_guard.check_bash("cp notes.md ../w1/.satsuma/policy.md", bracketed) is None


@pytest.mark.parametrize(
    "command",
    [
        "rm -rf '../../a[1]'",
        "cd build; rm -rf '../../../a[1]'",
        "cd '../../a[1]'; rm -rf work",
        "cd build; cd '../../../a[1]'; rm -rf work",
    ],
)
def test_a_folder_above_named_as_written_is_refused(below_bracket: Path, command: str) -> None:
    assert _deletion_refused(command, below_bracket)


@pytest.mark.parametrize("command", ["rm -rf ../../a1", "cd ../../a1; rm -rf work"])
def test_the_folder_that_only_the_glob_matches_is_not_guarded(
    below_bracket: Path, command: str
) -> None:
    assert deletion_guard.check_bash(command, below_bracket) is None


def test_the_name_as_written_is_a_target_only_when_it_is_there(workspace: Path) -> None:
    (workspace / "x1").write_text("", encoding="utf-8")
    (workspace / "x[1]").write_text("", encoding="utf-8")

    def names(command: str) -> list[str]:
        return sorted(t.name for t in deletion_guard.bash_targets(command, workspace))

    assert names("rm -rf x[1]") == ["x1", "x[1]"]
    assert names("rm -rf buil[d]") == ["build"]
    assert deletion_guard.check_bash("rm -rf x[1]", workspace) is None


@pytest.mark.posix_only
def test_a_name_that_matches_its_own_glob_is_one_target(workspace: Path) -> None:
    (workspace / "x?").write_text("", encoding="utf-8")
    targets = deletion_guard.bash_targets("rm -rf x?", workspace)
    assert [t.name for t in targets] == ["x?"]


@pytest.mark.posix_only
@pytest.mark.parametrize("shell", _shells())
def test_the_shell_reads_a_quoted_glob_as_written_and_a_bare_one_as_a_glob(
    bracketed: Path, shell: str
) -> None:
    def lands(word: str) -> Path:
        script = f"cd build && cd {word} && pwd -P"
        done = subprocess.run(
            [shell, "-c", script], cwd=bracketed, capture_output=True, text=True, check=True
        )
        return Path(done.stdout.strip())

    assert lands("'../../w[1]'") == bracketed.resolve()
    assert lands("../../w[1]") == (bracketed.parent / "w1").resolve()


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


async def test_the_runtime_refuses_a_deletion_through_the_name_as_written(
    below_bracket: Path,
) -> None:
    output = await _run_bash(below_bracket, "cd build; rm -rf '../../../a[1]'")
    assert output.startswith(PROHIBITED_DELETION_PREFIX)
    assert (below_bracket / "notes.md").exists()


async def test_the_runtime_refuses_a_deletion_through_a_range(workspace: Path) -> None:
    output = await _run_bash(workspace, "rm -rf .sat[A-Z]uma")
    assert output.startswith(PROHIBITED_DELETION_PREFIX)
    assert (workspace / ".satsuma" / "policy.md").exists()


async def test_the_runtime_refuses_a_write_through_a_range(workspace: Path) -> None:
    output = await _run_bash(workspace, "cp notes.md .sat[A-Z]uma/policy.md")
    assert output.startswith(PROHIBITED_STATE_WRITE_PREFIX)
    assert (workspace / ".satsuma" / "policy.md").read_text(encoding="utf-8") == "rules\n"


async def test_the_runtime_refuses_a_write_to_a_new_name_as_written(ranged: Path) -> None:
    output = await _run_bash(ranged, "cp notes.md '../w[A-Z]/.satsuma/new.md'")
    assert output.startswith(PROHIBITED_STATE_WRITE_PREFIX)
    assert not (ranged / ".satsuma" / "new.md").exists()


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
