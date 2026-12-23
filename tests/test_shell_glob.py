"""The shell glob reading covers every name a shell glob may match."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from satsumaestro.osdep.shell_glob import MAX_GLOBS, may_begin, may_match, wide_globs
from satsumaestro.security import command_words

NAMES = [
    "satsumaestro",
    "satsumaestrx",
    "satsumaestr^",
    "satsumaestr]",
    "satsumaestr[",
    "satsumaestr-",
    "satsumaestr!",
    "satsumaestr:",
    "satsumaestro]",
    "stro",
    "sh",
    "s[x]",
    "s[aro",
]

# Words as written in a command: the shell removes the quotes, and the guards see the rest
WORDS = [
    "satsumaestr[[:alpha:]]",
    "satsumaestr[[:lower:]]",
    "satsumaestr[[:punct:]]",
    "satsumaestr[[=o=]]",
    "satsumaestr[[.o.]]",
    "satsumaestr[^x]",
    "satsumaestr[^o]",
    "satsumaestr[!x]",
    "satsumaestr[\\!x]",
    'satsumaestr[o"]"]',
    "satsumaestr[\\]o]",
    "satsumaestr[a-z]",
    'satsumaestr[n"-"p]',
    'satsumaestr"["o]',
    "satsumaestr[x[:alpha:]]",
    "satsumaestr[]o]",
    "satsumaestr[]-o]",
    "satsumaestr[o]]",
    "satsumaestr[[]",
    "satsumaestr[]]",
    "satsumaestr?",
    "s[[:alpha:]]ro",
    "s[[:alpha:]]",
    # The shell keeps a [ with no ] after its class as it is, and reads the class on its own
    "s[[:alpha:]ro",
    # A quoted [ is itself, and leaves the * after it a glob
    's"["*]',
]


def _shells() -> list[str]:
    return [found for name in ("sh", "bash", "dash") if (found := shutil.which(name))]


def _guard_word(written: str) -> str:
    tokens = command_words.tokenize(f"x {written}")
    assert tokens is not None
    return tokens[1].text


@pytest.mark.posix_only
@pytest.mark.parametrize("shell", _shells())
def test_every_name_the_shell_matches_is_matched(tmp_path: Path, shell: str) -> None:
    for name in NAMES:
        (tmp_path / name).write_text("", encoding="utf-8")
    script = "; ".join(
        f"for f in {word}; do printf '%s\\t%s\\n' {i} \"$f\"; done" for i, word in enumerate(WORDS)
    )
    out = subprocess.run(
        [shell, "-c", script], cwd=tmp_path, capture_output=True, text=True, check=True
    ).stdout
    missed = []
    for line in out.splitlines():
        index, name = line.split("\t")
        word = _guard_word(WORDS[int(index)])
        if name in NAMES and not may_match(name, word):
            missed.append((WORDS[int(index)], name))
    assert missed == []


@pytest.mark.parametrize(
    "word",
    [
        "satsumaestr[[:alpha:]]",
        "satsumaestr[^x]",
        "satsumaestr[[=o=]]",
        "satsumaestr[[.o.]]",
        "satsumaestr[o]]",
        "satsumaestr[n-p]",
        "satsumaestr[!x]",
    ],
)
def test_a_bracket_the_shell_may_read_otherwise_matches(word: str) -> None:
    assert may_match("satsumaestro", word)


@pytest.mark.parametrize(
    ("name", "word"),
    [
        ("satsumaestro", "satsumaes[[:alpha:]]"),
        ("satsumaestro", "satsumaestr[ab]"),
        ("stro", "x[[:alpha:]]ro"),
        ("stro", "s[[:alpha:]]r"),
    ],
)
def test_a_glob_no_reading_of_which_fits_does_not_match(name: str, word: str) -> None:
    assert not may_match(name, word)


BEGIN_NAMES = ["stro.x", "stro.cli", "satsumaestro.cli", "pytest", "py.test", "sx.y"]
BEGIN_WORDS = [
    "s*",
    "[s]tro?x",
    "[p]*",
    "*test",
    "st[!r]o.x",
    "s[[:alpha:]]ro.*",
    "[^p]*",
    "?tro?cli",
    "*.cli",
    "[a-z]tro.[!a]",
    "satsumaestr[o]?c*",
]


@pytest.mark.posix_only
@pytest.mark.parametrize("shell", _shells())
def test_every_name_the_shell_matches_is_found_by_its_start(tmp_path: Path, shell: str) -> None:
    for name in BEGIN_NAMES:
        (tmp_path / name).write_text("", encoding="utf-8")
    script = "; ".join(
        f"for f in {word}; do printf '%s\\t%s\\n' {i} \"$f\"; done"
        for i, word in enumerate(BEGIN_WORDS)
    )
    out = subprocess.run(
        [shell, "-c", script], cwd=tmp_path, capture_output=True, text=True, check=True
    ).stdout
    missed = []
    for line in out.splitlines():
        index, name = line.split("\t")
        word = _guard_word(BEGIN_WORDS[int(index)])
        for start in ("stro.", "satsumaestro."):
            if name in BEGIN_NAMES and name.startswith(start) and not may_begin(start, word):
                missed.append((BEGIN_WORDS[int(index)], name))
    assert missed == []


@pytest.mark.parametrize(
    ("start", "word", "expected"),
    [
        ("stro.", "s*", True),
        ("stro.", "[s]tro?x", True),
        ("stro.", "s[[:alpha:]]ro.x", True),
        ("stro.", "stro.", True),
        ("a.", "a[.]", True),
        ("ab", "a[b]c", True),
        ("stro.", "[p]*", False),
        ("stro.", "st[ab]o.x", False),
        ("stro.", "?tro", False),
        ("stro.", "stro", False),
        ("a[b", "a[b]x", False),
    ],
)
def test_a_glob_may_begin_with_a_start_that_a_leading_part_matches(
    start: str, word: str, expected: bool
) -> None:
    assert may_begin(start, word) is expected


@pytest.mark.parametrize("word", ["*.txt", "lock/[ab].txt", "a?c", "[abc", "a[bc]d*"])
def test_a_glob_python_reads_as_the_shell_does_is_kept(word: str) -> None:
    assert wide_globs(word) == [word]


def test_past_the_limit_the_brackets_stand_for_any_rest() -> None:
    word = "ab" + "[[:alpha:]]" * 8
    assert wide_globs(word) is None
    assert may_match("abc", word)
    assert may_match("ab", word)
    assert not may_match("xbc", word)


def test_the_readings_stay_within_the_limit() -> None:
    globs = wide_globs("a" + "[[:alpha:]]" * 2)
    assert globs is not None and 0 < len(globs) <= MAX_GLOBS


@pytest.mark.parametrize(
    "word",
    ["[^a]" * 2000, "[ab]" * 5000, "[[:alpha:]]" * 2000],
    ids=["caret", "pair", "class"],
)
def test_a_long_run_of_brackets_is_too_many_with_no_deep_calls(word: str) -> None:
    assert wide_globs(word) is None
    assert may_match("abc", "ab" + word)
    assert not may_match("xbc", "ab" + word)


def test_the_largest_tree_within_the_limit_is_read_whole() -> None:
    # Each bracket has two readings, so these 64 globs take the most calls a list can
    assert len(wide_globs("[^a]/" * 6) or []) == MAX_GLOBS
    assert wide_globs("[^a]/" * 7) is None
