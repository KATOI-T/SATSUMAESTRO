"""The shell glob reading covers every name a shell glob may match."""

from __future__ import annotations

import fnmatch
import itertools
import math
import os
import random
import shlex
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from satsumaestro.osdep import shell_glob
from satsumaestro.osdep.shell_glob import (
    MAX_GLOBS,
    bracket_globs,
    expansions,
    may_begin,
    may_match,
    wide_globs,
)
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


@pytest.mark.parametrize(
    ("name", "word"),
    [
        # Where letters are ordered a A b B, a range of capitals takes the small letters between
        (".satsuma", ".sat[A-Z]uma"),
        (".satsuma", ".sat[R-T]uma"),
        ("RM", "R[l-n]"),
        # and a range of letters takes the letters with accents, a range of digits other digits
        ("caf\u00e9", "caf[a-z]"),
        ("caf\u00e9", "caf[d-f]"),
        ("v\u0663", "v[0-9]"),
        # No order is known for an end that is no ASCII letter or digit
        ("rm", "r[a-_]"),
        ("r.", "r[+-z]"),
        ("rm", "r[\u00e0-\u00ff]"),
        ("r5", "r[\u00e0-\u00ff]"),
        # A caller that folds case reads [A-z] as [a-z], and ASCII has _ between the two cases
        ("a_b", "a[a-z]b"),
        ("x4", "x[0-2-5]"),
        ("x-", "x[a-c]"),
        # Czech and Slovak order the digits after the letters
        ("x0", "x[z-0]"),
        ("x7", "x[A-9]"),
        ("r.", "r[a-_]"),
        ("x~", "x[#-%]"),
        ("x3", "x[0-4]"),
        ("xb", "x[a-c-]"),
        ("xb", "x[-a-c]"),
        # A quoted [ is itself, and the rest of the word follows as written
        ("x[a-c]", "x[a-c]"),
        ("x[a-_]", "x[a-_]"),
    ],
)
def test_a_range_matches_what_some_locale_puts_in_it(name: str, word: str) -> None:
    assert may_match(name, word)


@pytest.mark.parametrize(
    ("name", "word"),
    [
        ("x5", "x[0-4]"),
        ("xa", "x[0-9]"),
        ("x_", "x[0-9]"),
        ("x1", "x[a-z]"),
        ("x.", "x[a-z]"),
        ("x.", "x[A-9]"),
        ("..", ".[a-z]"),
        ("..", ".[0-9A-Za-z]"),
        ("xab", "x[a-z]"),
    ],
)
def test_a_range_of_letters_or_digits_keeps_to_one_such_character(name: str, word: str) -> None:
    assert not may_match(name, word)


def test_a_range_between_the_cases_holds_when_the_glob_is_lowered() -> None:
    # Python lowers a glob before it matches names on Windows
    globs = wide_globs("my[A-z]dir") or []
    assert any(fnmatch.fnmatchcase("my_dir", glob.lower()) for glob in globs)
    assert any(fnmatch.fnmatchcase("my_dir", glob) for glob in globs)


def test_the_reading_of_a_range_takes_all_that_python_reads_in_it() -> None:
    rng = random.Random(1224)
    chars = [chr(c) for c in range(33, 127) if chr(c) != "/"]
    for _ in range(3000):
        body = "".join(rng.choice("abzABZ059-_.+~\\&|") for _ in range(rng.randint(3, 7)))
        if body[0] in "!^]" or "-" not in body[1:-1]:
            continue
        word = f"x[{body}]y"
        globs = wide_globs(word)
        assert globs is not None and len(globs) == 2
        for char in chars:
            if fnmatch.fnmatchcase(f"x{char}y", word):
                assert may_match(f"x{char}y", word), (word, char)


def test_a_range_has_two_readings() -> None:
    assert len(wide_globs("x[a-c]") or []) == 2
    assert len(wide_globs("x[a-_]") or []) == 2
    assert len(wide_globs("x[0-9]") or []) == 2


RANGES = [
    "[a-z]",
    "[A-Z]",
    "[R-T]",
    "[a-c]",
    "[s-u]",
    "[h-j]",
    "[x-z]",
    "[0-9]",
    "[2-4]",
    "[0-z]",
    "[A-z]",
    "[a-Z]",
    "[5-b]",
    "[Z-a]",
    "[z-0]",
    "[A-9]",
]
RANGE_CHARS = [c for c in map(chr, range(33, 127)) if c != "/"] + list(
    "\u00e9\u00df\u00c0\u00aa\uff41\uff21\u0663\uff13\u0969\u3042"
)
RANGE_LOCALES = [
    "C",
    "en_US.UTF-8",
    "ja_JP.UTF-8",
    "tr_TR.UTF-8",
    "et_EE.UTF-8",
    "lt_LT.UTF-8",
    "ar_SA.UTF-8",
    "hi_IN.UTF-8",
    "cs_CZ.UTF-8",
]


def _has_locale(name: str) -> bool:
    """この機械に言語の設定 ``name`` があるか（無い名前を渡すと、シェルは C で動く）。"""
    done = subprocess.run(["locale", "-a"], capture_output=True, text=True, check=False)
    return name.lower().replace("-", "") in done.stdout.lower().replace("-", "").split()


@pytest.mark.posix_only
@pytest.mark.parametrize("locale", RANGE_LOCALES)
@pytest.mark.parametrize("shell", _shells())
def test_every_character_the_shell_puts_in_a_range_is_matched(shell: str, locale: str) -> None:
    if not _has_locale(locale):
        pytest.skip(f"no locale {locale} on this machine")
    chars = " ".join(shlex.quote(c) for c in RANGE_CHARS)
    script = "; ".join(
        f"for c in {chars}; do case $c in {word}) printf '%s\\t%s\\n' {i} \"$c\";; esac; done"
        for i, word in enumerate(RANGES)
    )
    out = subprocess.run(
        [shell, "-c", script], env={**os.environ, "LC_ALL": locale}, capture_output=True, check=True
    ).stdout.decode("utf-8", "replace")
    seen = [(RANGES[int(index)], char) for index, char in (x.split("\t") for x in out.splitlines())]
    assert ("[a-c]", "b") in seen
    assert [(word, char) for word, char in seen if not may_match(char, word)] == []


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


LONG_WORDS = [
    "p" + "?" * 4096,
    "p" + "[" * 4096,
    "p" + "*?" * 4096,
    "p" + "*" * 4096 + "x",
    "[p]" + "?" * 4096,
]


@pytest.mark.parametrize("word", LONG_WORDS, ids=["any", "open", "star-any", "stars", "bracket"])
def test_the_start_of_a_long_glob_takes_few_matches(
    monkeypatch: pytest.MonkeyPatch, word: str
) -> None:
    # Each item but * takes one character, so the parts past the start are never matched
    calls: list[str] = []
    real = fnmatch.fnmatchcase

    def counted(name: str, pat: str) -> bool:
        calls.append(pat)
        return real(name, pat)

    monkeypatch.setattr(shell_glob.fnmatch, "fnmatchcase", counted)
    start = "satsumaestro."
    assert may_begin(start, word) is False
    assert len(calls) <= 2 * len(start) + 3


@pytest.mark.parametrize(
    ("start", "word", "expected"),
    [
        ("ab", "a***b", True),
        ("ab", "x**b", False),
        ("a", "*" * 10000, True),
        ("ab", "a*" * 99, True),
    ],
)
def test_a_run_of_stars_reads_as_one_star(start: str, word: str, expected: bool) -> None:
    assert may_begin(start, word) is expected


@pytest.mark.parametrize(
    ("word", "closed"),
    [
        ("[abc", "[[]abc"),
        ("a[b[c", "a[[]b[[]c"),
        ("a[]", "a[[]]"),
        ("a[!]", "a[[]!]"),
        ("x[/y]z", "x[[]/y]z"),
        ("[a]", "[a]"),
        ("a[[b]", "a[[b]"),
        ("[a][", "[a][[]"),
        ("a*?", "a*?"),
    ],
)
def test_an_open_bracket_is_written_closed(word: str, closed: str) -> None:
    assert shell_glob._closed(word) == closed


def _all_closed(glob: str) -> bool:
    """``glob`` の ``[`` がどれも、Python の読み方で閉じるか。"""
    i = glob.find("[")
    while i >= 0:
        end = glob.find("/", i)
        close = shell_glob._bracket_end(glob, i, len(glob) if end < 0 else end)
        if close < 0:
            return False
        i = glob.find("[", close + 1)
    return True


def test_the_closed_form_reads_as_the_glob_does() -> None:
    rng = random.Random(1223)
    for _ in range(5000):
        word = "".join(rng.choice("ab[]!*?") for _ in range(rng.randint(0, 9)))
        closed = shell_glob._closed(word)
        assert _all_closed(closed)
        for name in ("", "a", "ab", "[", "a[b", "]", "!", "a]", word):
            assert fnmatch.fnmatchcase(name, word) == fnmatch.fnmatchcase(name, closed)


def test_python_gets_globs_whose_brackets_close(monkeypatch: pytest.MonkeyPatch) -> None:
    # fnmatch reads on to the end of the pattern from each [ that does not close
    seen: list[str] = []
    real = fnmatch.fnmatchcase

    def recorded(name: str, pat: str) -> bool:
        seen.append(pat)
        return real(name, pat)

    monkeypatch.setattr(shell_glob.fnmatch, "fnmatchcase", recorded)
    assert not may_match("rm", "r" + "[" * 5000)
    assert not may_match("satsumaestro", "s" + "[" * 5000 + "x")
    globs = shell_glob.path_globs(".[" + "[" * 5000 + "/x[") or []
    assert globs and all(_all_closed(glob) for glob in globs)
    assert seen and all(_all_closed(pat) for pat in seen)


def test_an_open_bracket_is_looked_at_once_in_its_part(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[int] = []
    real = shell_glob._bracket_end

    def counted(pat: str, start: int, end: int) -> int:
        calls.append(start)
        return real(pat, start, end)

    monkeypatch.setattr(shell_glob, "_bracket_end", counted)
    word = "a" + "[" * 5000 + "/b" + "[" * 5000
    assert wide_globs(word) == [word]
    assert len(calls) == 2


def _dot_readings(pat: str) -> list[str] | None:
    """各段の読み（その段と、合いうる ``.`` か ``..``）を掛け合わせた glob（多すぎれば None）。"""
    names = [
        [part, *(d for d in (".", "..") if _may_be_dots(part) and fnmatch.fnmatchcase(d, part))]
        for part in pat.split("/")
    ]
    if math.prod(len(n) for n in names) > MAX_GLOBS:
        return None
    return ["/".join(p) for p in itertools.product(*names)]


def _may_be_dots(part: str) -> bool:
    """``part`` が、シェルが ``.`` か ``..`` に合わせうる形（``.`` で始まるグロブ）か。"""
    return part[:1] == "." and any(c in part for c in "*?[")


def test_the_dot_readings_are_every_reading_of_each_part() -> None:
    rng = random.Random(1223)
    parts = ["a", ".", "..", ".*", ".?", ".[!.]", ".[ab]", "*", "?", "[", "]", ".x*", ""]
    for _ in range(5000):
        word = "/".join(rng.choice(parts) for _ in range(rng.randint(1, 8)))
        assert shell_glob._dot_globs(word) == _dot_readings(word), word


def test_a_path_with_many_parts_is_read_quickly() -> None:
    # Copying the globs read so far at each part took 1.6 seconds at 65536 parts
    middle = "a/" * 200_000
    start = time.perf_counter()
    globs = shell_glob.path_globs(".*/" + middle + ".?")
    assert time.perf_counter() - start < 1.0
    assert globs == [f"{top}/{middle}{end}" for top in (".*", ".", "..") for end in (".?", "..")]


def test_the_dot_readings_stop_past_the_limit() -> None:
    assert len(shell_glob._dot_globs("/".join([".?"] * 6)) or []) == MAX_GLOBS
    assert shell_glob._dot_globs("/".join([".?"] * 7)) is None


# Seven brackets have more readings than are listed
_OVER = "[ab][cd][ef][gh][ij][kl][mn]"
_PIECES = ["[", "]", "[", "]", "*", "?", "!", "^", "-", ".", "a", "b", "z", "A", "0", " ", "|", ","]
_PIECES += ["[a-c]", "[^a]", "[!b]", "[]", "[[:alpha:]]", '[a"-"z]', "é", "[0-9]", "[.]", "x"]
_FIXED = ["", "a", "b", "z", ".", "..", ".a", "a]", "]", "[", "ab", "abc", "a.b", "a-b", "é", "A"]
_FIXED += ["0", "a ", "^", "!", "a]b]", "[a]", "x]]", ".env", "a b", "a|b", "a,b", "[]", "-", "]]"]


def test_past_the_limit_a_name_is_kept_only_when_a_reading_fits_it() -> None:
    assert wide_globs(_OVER) is None
    # With a ] quoted, the brackets up to it read as one character: am and zm fit that way
    names = ["acegikm", "bdfhjln", "am", "zm", "zzzzzzz", "acegikmm", "data.json", ""]
    assert expansions(_OVER, names) == ["acegikm", "bdfhjln", "am", "zm"]


def test_the_names_kept_are_the_ones_the_listed_readings_match(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # With no limit every reading is listed, and a name is kept exactly when one of them fits
    monkeypatch.setattr(shell_glob, "MAX_GLOBS", 10**6)
    rng = random.Random(1227)
    names = _FIXED + [
        "".join(rng.choice("ab]. [-^!z0A|,x") for _ in range(rng.randrange(1, 7)))
        for _ in range(120)
    ]
    for _ in range(500):
        word = "".join(rng.choice(_PIECES) for _ in range(rng.randrange(1, 11)))
        if word.count("[") > 7:
            continue
        globs = bracket_globs(word)
        fit = [name for name in names if any(fnmatch.fnmatch(name, g) for g in globs)]
        assert expansions(word, names) == fit, word


def test_each_part_of_a_path_is_read_against_its_own_part() -> None:
    names = ["sub/am", "sub/zzzzzzz", "src/acegikm", "tmp/am", "sub/am/x", "am"]
    # A path that has other parts than the glob was not listed part by part, and is kept
    assert expansions("s*/" + _OVER, names) == ["sub/am", "src/acegikm", "sub/am/x", "am"]


@pytest.mark.parametrize(
    ("word", "name", "fits"),
    [
        ("*" + _OVER, "xxacegikm", True),
        ("*" + _OVER, "", False),
        (_OVER + "*", "acegikmxx", True),
        (_OVER + "*", "", False),
        ("a**" + _OVER + "**z", "a..acegikm..z", True),
        ("a**" + _OVER + "**z", "az", False),
        ("a?" + _OVER, "axacegikm", True),
        ("a?" + _OVER, "bxacegikm", False),
        ("a?" + _OVER, "ax", False),
        ("x" + _OVER + "y", "xacegikmy", True),
        ("x" + _OVER + "y", "xacegikmz", False),
        (_OVER + "[", "acegikm[", True),
        (_OVER + "[", "acegikm", False),
    ],
)
def test_past_the_limit_the_rest_of_the_glob_is_read_as_python_reads_it(
    word: str, name: str, fits: bool
) -> None:
    assert wide_globs(word) is None
    assert expansions(word, [name]) == ([name] if fits else [])


def test_a_name_counts_as_matched_once_the_steps_run_out(monkeypatch: pytest.MonkeyPatch) -> None:
    names = ["zzzzzzz", "yyyyyyy"]
    assert expansions(_OVER, names) == []
    monkeypatch.setattr(shell_glob, "_MAX_STEPS", 3)
    assert expansions(_OVER, names) == names


@pytest.mark.parametrize(
    ("word", "name"),
    [("*" * 10 + "x", "a" * 20), ("[^a]" * 6 + "q", "b" * 7)],
    ids=["the places a run of stars holds", "the readings of each bracket"],
)
def test_the_steps_count_both_the_places_and_the_readings(
    monkeypatch: pytest.MonkeyPatch, word: str, name: str
) -> None:
    assert expansions(word, [name]) == []
    monkeypatch.setattr(shell_glob, "_MAX_STEPS", 100)
    assert expansions(word, [name]) == [name]


def test_a_part_too_long_to_read_keeps_every_name(monkeypatch: pytest.MonkeyPatch) -> None:
    assert expansions(_OVER, ["zzzzzzz"]) == []
    monkeypatch.setattr(shell_glob, "_MAX_PART", len(_OVER) - 1)
    assert expansions(_OVER, ["zzzzzzz"]) == ["zzzzzzz"]
    assert expansions("s*/" + _OVER, ["tmp/zzzzzzz"]) == []


@pytest.mark.parametrize(
    "word",
    ["[ab]" * 512, "*[ab]" * 400, "[a-b]*" * 300, "[^a]" * 500, _OVER * 70, ".[0]" * 500],
    ids=["brackets", "star-bracket", "range-star", "negated", "sevens", "indexes"],
)
def test_many_names_against_a_long_glob_take_little_time(word: str) -> None:
    names = ["ab" * 40 + str(i) for i in range(3000)] + [f"n{i}" for i in range(3000)]
    start = time.perf_counter()
    expansions(word, names)
    assert time.perf_counter() - start < 1.0
