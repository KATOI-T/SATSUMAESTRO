"""The deletion and state-write checks read a find name or path pattern the way find may."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from satsumaestro.security import deletion_guard, state_write_guard
from satsumaestro.security.deletion_guard import PROHIBITED_DELETION_PREFIX
from satsumaestro.security.find_expr import _matches
from satsumaestro.security.state_write_guard import PROHIBITED_STATE_WRITE_PREFIX
from tests.test_glob_program_names import _run_bash


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    ws = tmp_path / "work"
    (ws / ".satsuma" / "sessions").mkdir(parents=True)
    (ws / ".satsuma" / "policy.md").write_text("rules\n", encoding="utf-8")
    (ws / ".satsuma" / "sessions" / "s1.jsonl").write_text("{}\n", encoding="utf-8")
    (ws / "build").mkdir()
    (ws / "build" / "a.tmp").write_text("", encoding="utf-8")
    (ws / "notes.md").write_text("notes\n", encoding="utf-8")
    return ws


def _deletion_refused(command: str, cwd: Path) -> bool:
    reason = deletion_guard.check_bash(command, cwd)
    return reason is not None and reason.startswith(PROHIBITED_DELETION_PREFIX)


def _write_refused(command: str, cwd: Path) -> bool:
    reason = state_write_guard.check_bash(command, cwd)
    return reason is not None and reason.startswith(PROHIBITED_STATE_WRITE_PREFIX)


# (name, pattern, -iname or -ipath, whether every find matches: None when it depends)
MATCHES = [
    # A backslash makes the next character stand for itself
    (".satsuma", ".satsum\\a", False, True),
    (".satsuma", "\\.satsuma", False, True),
    ("a*", "a\\*", False, True),
    ("ab", "a\\*", False, False),
    # Classes, equivalence classes and collating symbols
    (".satsuma", ".satsum[[:alpha:]]", False, True),
    (".satsum1", ".satsum[[:alpha:]]", False, False),
    (".satsuma", ".satsum[[=a=]]", False, True),
    (".satsuma", ".satsum[[.a.]]", False, True),
    ("b", "[a-c[:digit:]]", False, True),
    ("e", "[[=e=]]", False, True),
    ("E", "[[=e=]]", False, None),
    # With -iname glibc compares these to the written character, a BSD find to the folded one
    ("A", "[[=a=]]", True, None),
    ("A", "[[.a.]]", True, None),
    ("A", "[[.a.]]", False, False),
    ("a", "[[.a.]]", True, True),
    ("A", "[![=a=]]", True, None),
    # A leading ^ negates, but not with POSIXLY_CORRECT in glibc
    (".satsuma", ".satsum[^x]", False, None),
    (".satsumx", ".satsum[^x]", False, None),
    (".satsum^", ".satsum[^x]", False, True),
    ("]", "[^]]", False, None),
    ("a", "[!x]", False, True),
    ("x", "[!x]", False, False),
    ("]", "[]a]", False, True),
    ("a-", "[a-]-", False, True),
    # Ranges go by code in the C locale and as a dictionary does in a UTF-8 one on macOS
    ("m", "[a-z]", False, True),
    ("M", "[a-z]", False, None),
    ("_", "[A-z]", False, None),
    (".", "[a-z]", False, False),
    ("5", "[0-9]", False, True),
    ("z", "[!A-Y]", False, True),
    # Forms find versions read in different ways
    ("b", "[[:digit:]a-z]", False, None),
    ("5", "[[:digit:]-Z]", False, None),
    ("]", "[a-\\]]", False, None),
    ("[", "[", False, None),
    ("a[", "a[", False, None),
    ("ab", "a[", False, False),
    ("a\\", "a\\", False, None),
    ("a", "a\\", False, False),
    ("a", "[\\]a]", False, None),
    ("a", "[[:foo:]]", False, None),
    ("ab", "a[[:foo:]]", False, None),
    ("b", "a[[:foo:]]", False, False),
    ("a", "a" * 5000, False, None),
    # Folding the case
    (".SATSUMA", ".satsum[a]", True, True),
    ("A", "[[:upper:]]", True, None),
    ("a", "[[:upper:]]", True, False),
    ("a", "[[:lower:]]", True, True),
    ("A", "[[:lower:]]", True, None),
    ("\u212a", "k", True, None),
    ("k", "\u212a", True, None),
    ("k", "[\u212a]", True, None),
    # In the C locale ? and a bracket stand for one byte of a character
    ("é", "é", False, True),
    ("é", "*", False, True),
    ("é", "?", False, None),
    ("é", "??", False, None),
    ("é", "???", False, False),
    ("a\udcff", "a\udcff", False, None),
    # Path patterns
    ("./.satsuma/policy.md", "./.satsum\\a/*", False, True),
    ("./.satsuma/policy.md", "./.satsum[[:alpha:]]/*", False, True),
    ("./.satsuma/policy.md", "*/polic[[:alpha:]].md", False, True),
    ("./.SATSUMA/x", "./.satsum[[:alpha:]]/*", True, True),
]


@pytest.mark.parametrize(("name", "pattern", "fold", "expected"), MATCHES)
def test_a_pattern_matches_as_every_find_does_or_is_undecided(
    name: str, pattern: str, fold: bool, expected: bool | None
) -> None:
    assert _matches(name, pattern, fold=fold) is expected


NAMES = [*"aAbzMQeEkK_^][-:1é", "ab", "a[", "a\\"]
PATTERNS = [
    "[a-z]",
    "[!a-z]",
    "[^a-z]",
    "[A-Z]",
    "[A-z]",
    "[Z-a]",
    "[]-a]",
    "[!]]",
    "[^^]",
    "[[:alpha:]]",
    "[[:upper:]]",
    "[[:lower:]]",
    "[![:punct:]]",
    "[[:digit:]a-z]",
    "[[=a=]]",
    "[[=A=]]",
    "[![=a=]]",
    "[[.a.]]",
    "[[.A.]]",
    "[![.A.]]",
    "[[.-.]]",
    "[[:foo:]]",
    "[\\]a]",
    "[a\\]",
    "\\a",
    "a\\",
    "a\\[",
    "[",
    "a[",
    "?",
    "??",
    "[é]",
    "*[!a]",
    "[a-]",
    "[a-\\]]",
    "[[:digit:]-Z]",
]


def _find() -> str | None:
    found = shutil.which("find")
    return found if found and os.name != "nt" else None


@pytest.mark.posix_only
@pytest.mark.skipif(_find() is None, reason="needs find")
@pytest.mark.parametrize("locale", ["C", "C.UTF-8", "en_US.UTF-8"])
def test_the_real_find_never_contradicts_the_reading(tmp_path: Path, locale: str) -> None:
    find = _find()
    assert find is not None
    # One folder for each name, as names that differ only in case may share a file
    for at, name in enumerate(NAMES):
        (tmp_path / str(at)).mkdir()
        (tmp_path / str(at) / name).write_text("", encoding="utf-8")
    contradictions = []
    for pattern in PATTERNS:
        for test, fold in (("-name", False), ("-iname", True)):
            out = subprocess.run(
                [find, str(tmp_path), "-mindepth", "2", test, pattern],
                capture_output=True,
                text=True,
                env={**os.environ, "LC_ALL": locale},
            ).stdout
            found = {NAMES[int(Path(line).parent.name)] for line in out.splitlines()}
            for name in NAMES:
                expected = _matches(name, pattern, fold=fold)
                if expected is not None and expected != (name in found):
                    contradictions.append((test, pattern, name, expected))
    assert contradictions == []


@pytest.mark.parametrize(
    "command",
    [
        "find . -name '.satsum[[:alpha:]]' -exec rm -rf {} +",
        "find . -name '.satsum[^x]' -exec rm -rf {} +",
        "find . -name '.satsum[[=a=]]' -delete",
        "find . -name '.satsum[[.a.]]' -delete",
        "find . -name '.satsum\\a' -exec rm -rf {} +",
        "find . -name '\\.satsuma' -delete",
        "find . -name '.satsum[]a]' -delete",
        "find . -iname '.SATSUM[[:alpha:]]' -exec rm -rf {} +",
        "find . -path './.satsum[[:alpha:]]/*' -delete",
        "find . -path './.satsum[^x]/policy.md' -delete",
        "find . -path './.satsum\\a/*' -delete",
        "find . -path '*[[:alpha:]]/policy.md' -delete",
        "find . -name 's[[:digit:]].jsonl' -delete",
        # A UTF-8 locale on macOS takes [A-Z] as all the letters from A to Z, small ones too
        "find . -name '[A-Z]*' -delete",
        # find versions differ on these, so the files in the state directory may match
        "find . -name '.satsum[\\]a]' -delete",
        "find . -name '.satsum[[:foo:]]' -delete",
    ],
)
def test_a_deletion_through_a_find_pattern_is_refused(workspace: Path, command: str) -> None:
    assert _deletion_refused(command, workspace)


@pytest.mark.parametrize(
    "command",
    [
        "find . -name '*.tmp' -delete",
        "find . -name '*.tmp[^x]' -delete",
        "find . -name '[[:digit:]]*.log' -delete",
        "find . -name '[0-9]*.log' -delete",
        "find . -ipath './.SATSUM[[:upper:]]/*' -delete",
        "find . -name '*.md' ! -path './.satsum[[:alpha:]]/*' -delete",
        "find . -name '*.md' ! -path './.satsum\\a/*' -delete",
    ],
)
def test_a_find_pattern_that_deletes_nothing_guarded_passes(workspace: Path, command: str) -> None:
    assert not _deletion_refused(command, workspace)


@pytest.mark.parametrize(
    "command",
    [
        "find . -name '.satsum[[:alpha:]]' -exec cp notes.md {}/policy.md \\;",
        "find . -path './.satsum[^x]' -exec cp notes.md {}/policy.md \\;",
        "find . -name '.satsum\\a' -exec cp notes.md {}/policy.md \\;",
        "find . -name 's[[:digit:]].jsonl' -exec cp notes.md {} \\;",
    ],
)
def test_a_state_write_through_a_find_pattern_is_refused(workspace: Path, command: str) -> None:
    assert _write_refused(command, workspace)


@pytest.mark.parametrize(
    "command",
    [
        "find . -name '*.tmp' -exec cp notes.md {} \\;",
        "find . -name '*.md' ! -path './.satsum[[:alpha:]]/*' -exec touch {} +",
    ],
)
def test_a_find_pattern_that_writes_elsewhere_passes(workspace: Path, command: str) -> None:
    assert not _write_refused(command, workspace)


async def test_the_runtime_refuses_a_find_class_that_reaches_the_state_directory(
    workspace: Path,
) -> None:
    output = await _run_bash(workspace, "find . -name '.satsum[[:alpha:]]' -exec rm -rf {} +")
    assert output.startswith(PROHIBITED_DELETION_PREFIX)
    assert (workspace / ".satsuma" / "policy.md").exists()
