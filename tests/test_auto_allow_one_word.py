"""The auto-allow check reads a word no command opens as one word while the shell leaves it one."""

from __future__ import annotations

import shutil
import time
from pathlib import Path

import pytest

from satsumaestro.config.models import HookConfig, PermissionConfig, RuntimeConfig
from satsumaestro.engine.events import MessageStop, ToolUse
from satsumaestro.engine.runtime import ConversationRuntime
from satsumaestro.hooks.runner import HookRunner
from satsumaestro.osdep.shell_glob import wide_globs
from satsumaestro.prompt.builder import SystemPromptBuilder
from satsumaestro.security.auto_allow import (
    AutoAllowVerdict,
    SecretMatcher,
    evaluate_auto_allow,
)
from satsumaestro.security.enforcer import PermissionMode
from satsumaestro.security.jail import WorkspaceJail
from satsumaestro.security.policy import PermissionOutcome, PermissionPolicy
from satsumaestro.security.policy_markdown import parse_policy_markdown
from satsumaestro.session.models import ToolResultBlock
from satsumaestro.session.store import JSONLSessionStore, new_session
from satsumaestro.tools import default_registry
from satsumaestro.util.errors import MaxIterationsError
from tests.fixtures.mock_provider import MockProvider

OUTSIDE = "OUTSIDE-12345"
SECRET = "TOP-SECRET-12345"
TWIN = "TWIN-LINE-12345"
ITEMS = "ITEMS-LINE-12345"
MODES = [PermissionMode.READ_ONLY, PermissionMode.WORKSPACE_WRITE]
# Seven brackets have more readings than are listed
_OVER = "[ab][cd][ef][gh][ij][kl][mn]"


@pytest.fixture
def ws(tmp_path: Path) -> Path:
    (tmp_path / "o.txt").write_text(f"{OUTSIDE}\n", encoding="utf-8")
    root = tmp_path / "ws"
    for folder in ("sub", "keys", "lock"):
        (root / folder).mkdir(parents=True)
    (root / "data.json").write_text('[{"items": [1, 2]}]\n', encoding="utf-8")
    (root / "notes.txt").write_text("notes 1.2\n", encoding="utf-8")
    (root / "sub" / "a.json").write_text("{}\n", encoding="utf-8")
    (root / "lock" / "a.txt").write_text("lock a\n", encoding="utf-8")
    (root / "lock" / "b.txt").write_text("lock b\n", encoding="utf-8")
    (root / "keys" / "server.key").write_text(f"{SECRET}\n", encoding="utf-8")
    (root / ".env").write_text(f"KEY={SECRET}\n", encoding="utf-8")
    return root


@pytest.fixture
def twins(ws: Path) -> Path:
    (ws / "real").mkdir()
    (ws / "real" / "target.txt").write_text(f"{TWIN}\n", encoding="utf-8")
    (ws / "twin").mkdir()
    for name in ("a", "b"):
        (ws / "twin" / name).symlink_to(ws / "real" / "target.txt")
    # Two names of one character that lead to one file, for a glob in an option value
    for name in ("1", "2"):
        (ws / name).symlink_to(ws / "real" / "target.txt")
    return ws


@pytest.fixture
def pair(ws: Path) -> Path:
    # Two names a glob in an option value of jq may become, the second one a filter of jq
    for name in ("a", "values"):
        (ws / name).write_text("[]\n", encoding="utf-8")
    (ws / ".items").write_text(f'"{ITEMS}"\n', encoding="utf-8")
    return ws


@pytest.fixture
def long_names(tmp_path: Path) -> Path:
    root = tmp_path / "long"
    root.mkdir()
    for name in ("data.json", "notes.txt", "zzzzzzz"):
        (root / name).write_text("x\n", encoding="utf-8")
    return root


def _verdict(ws: Path, command: str) -> AutoAllowVerdict:
    secrets = SecretMatcher.from_config(PermissionConfig())
    return evaluate_auto_allow(command, jail=WorkspaceJail(ws), secrets=secrets, env={})


def _reads(verdict: AutoAllowVerdict, ws: Path) -> set[str]:
    return {Path(path).relative_to(ws).as_posix() for _, path in verdict.reads}


_FILTERS = [
    "jq '.[0].items[1]' data.json",
    "jq '.[] | [.a, .b]' data.json",
    "jq '.[] | [.[0], .[1]]' data.json",
    "jq '.[] | [.[0], .[1], .[2]]' data.json",
    "jq '.[] | select(.tags[] == \"x\") | .ids[0]' data.json",
    "jq '.[] | .a[] | .b[]' data.json",
    "jq '.[0][1][2]' data.json",
    "jq '.[][0][1]' data.json",
    "jq '.[\"a-b\"]' data.json",
    "jq '[.[] | .name]' data.json",
    "jq '[.[] | [.a[], .b[]]]' data.json",
]

# Where the program stands among the options jq takes, and the values written to them
_PLACES = [
    "jq -r '.[0].items[1]' data.json",
    "jq -rc '.[0].items[1]' data.json",
    "jq --arg k v '.[0].items[1]' data.json",
    "jq --arg k -v '.[0].items[1]' data.json",
    "jq -c --indent 2 '.[0].items[1]' data.json",
    "jq --tab --sort-keys --arg a b --argjson j 1 '.[0].items[1]' data.json",
    "jq --slurpfile s data.json --rawfile r notes.txt '.[0].items[1]' data.json",
    "jq '.[0].items[1]' data.json -c",
    "jq '.[0].items[1]' data.json --arg k v",
    "jq '.[0].items[1]' --arg k v data.json",
    "jq -n --args '.[0].items[1]' data.json",
    "jq '.[0].items[1]' < data.json",
    "cat data.json | jq '.[0].items[1]'",
]


@pytest.mark.parametrize("command", _FILTERS + _PLACES)
def test_an_ordinary_filter_of_jq_runs(ws: Path, command: str) -> None:
    verdict = _verdict(ws, command)
    assert verdict.kind == "allow", verdict.reason
    assert "data.json" in _reads(verdict, ws)


@pytest.mark.parametrize(
    "command",
    [
        "jq . .?/o.txt",
        "jq -r . .?/o.txt",
        "jq -rc . .?/o.txt",
        "jq --arg k v . .?/o.txt",
        "jq --arg k -v . .?/o.txt",
        "jq -c --indent 2 . .?/o.txt",
        "jq --tab --sort-keys --arg a b --argjson j 1 . .?/o.txt",
        "jq . data.json .?/o.txt",
        "jq . .?/o.txt -c",
        "jq .?/o.txt .?/o.txt",
        "jq . < .?/o.txt",
        # The values of the options are read as files, as before
        "jq --arg a .?/o.txt -n .a",
        "jq --slurpfile s .?/o.txt -n .",
        "jq --rawfile r .?/o.txt . data.json",
    ],
)
def test_a_glob_in_a_file_of_jq_is_read_as_widely_as_before(ws: Path, command: str) -> None:
    verdict = _verdict(ws, command)
    assert verdict.kind == "reject"
    assert "outside workspace: ../o.txt" in verdict.reason


@pytest.mark.parametrize(
    "command",
    [
        "jq -- '.[0].items[1]' data.json",
        "jq '.[0].items[1]' data.json --",
        "jq - '.[0].items[1]' data.json",
        "jq -x '.[0].items[1]' data.json",
        "jq -h '.[0].items[1]' data.json",
        "jq '.[0].items[1]' -h data.json",
        "jq --indent=2 '.[0].items[1]' data.json",
        "jq --argfile a data.json '.[0].items[1]' data.json",
        "jq --unknown '.[0].items[1]' data.json",
    ],
)
def test_past_an_option_the_check_does_not_know_the_program_is_read_as_a_file(
    ws: Path, command: str
) -> None:
    verdict = _verdict(ws, command)
    assert verdict.kind == "reject"
    assert "outside workspace: .." in verdict.reason


@pytest.mark.parametrize(
    "command",
    [
        "jq -n .e[A-Z]v",
        "jq '.e[A-Z]v' data.json",
        "jq -n .[^a][^b][^c][^d][^e]",
        "grep -v -e .e[A-Z]v notes.txt",
        "grep -c .e[A-Z]v notes.txt",
        "rg -v .e[A-Z]v notes.txt",
        # The one name Python's glob finds for the word
        "jq -n .e*",
        "jq -n keys/*",
        "grep -c -e .e* notes.txt",
        # In a file of the command, and in the value of an option
        "jq . .e[A-Z]v",
        "jq --arg a .e[A-Z]v -n .a",
    ],
)
def test_a_word_that_may_be_the_secret_file_still_names_it(ws: Path, command: str) -> None:
    assert _verdict(ws, command).kind == "secret"


def test_a_program_that_may_be_one_name_outside_is_not_a_file_jq_opens(ws: Path) -> None:
    # sh and dash hand jq ../o.txt as its program, which it does not open
    verdict = _verdict(ws, "jq -n .?/o.txt")
    assert verdict.kind == "allow", verdict.reason
    assert not any("o.txt" in path and ".?" not in path for _, path in verdict.reads)


def test_a_program_glob_of_several_names_is_read_as_files(ws: Path) -> None:
    verdict = _verdict(ws, "jq -n lock/*")
    assert verdict.kind == "allow", verdict.reason
    assert _reads(verdict, ws) == {"lock/a.txt", "lock/b.txt"}


def test_a_program_glob_of_several_names_outside_asks(ws: Path, tmp_path: Path) -> None:
    (tmp_path / "p.txt").write_text("p\n", encoding="utf-8")
    verdict = _verdict(ws, "jq -n .?/*.txt")
    assert verdict.kind == "reject"
    assert "outside workspace" in verdict.reason


def test_a_program_whose_brackets_may_be_one_name_runs(ws: Path) -> None:
    (ws / "x").write_text("x\n", encoding="utf-8")
    verdict = _verdict(ws, "jq '[.[] | .name]' data.json")
    assert verdict.kind == "allow", verdict.reason
    assert "x" not in _reads(verdict, ws)


def test_a_program_whose_brackets_may_be_two_names_reads_them_as_files(ws: Path) -> None:
    for name in ("x", "y"):
        (ws / name).write_text("x\n", encoding="utf-8")
    # The shell would hand jq the two names, and jq opens the second as a file
    verdict = _verdict(ws, "jq '[.[] | .name]' data.json")
    assert verdict.kind == "allow", verdict.reason
    assert _reads(verdict, ws) == {"x", "y", "data.json"}


def test_a_program_that_may_be_a_secret_name_and_another_names_the_secret(ws: Path) -> None:
    for name in ("x", "y.key"):
        (ws / "sub" / name).write_text("x\n", encoding="utf-8")
    verdict = _verdict(ws, "cd sub && jq -n '[.[] | .name]*'")
    assert verdict.kind == "secret"
    assert "sub/y.key" in verdict.paths


@pytest.mark.parametrize(
    "command",
    [
        "jq '.items' data.json",
        "jq -c '.[0].items[1]' data.json",
        "jq -r '.[] | [.a, .b]' data.json",
        "jq -n '[1, 2] | length'",
        "cat data.json | jq '.[0]'",
    ],
)
def test_the_program_of_jq_is_not_a_read(ws: Path, command: str) -> None:
    verdict = _verdict(ws, command)
    assert verdict.kind == "allow", verdict.reason
    assert _reads(verdict, ws) <= {"data.json"}


def test_a_program_that_is_the_name_of_a_file_is_not_a_read(ws: Path) -> None:
    (ws / ".items").write_text("x\n", encoding="utf-8")
    (ws / ".[0]").write_text("x\n", encoding="utf-8")
    for command in ("jq .items data.json", "jq '.[0]' data.json"):
        verdict = _verdict(ws, command)
        assert verdict.kind == "allow", verdict.reason
        assert _reads(verdict, ws) == {"data.json"}


def test_with_an_option_the_check_does_not_know_the_first_operand_is_a_read(ws: Path) -> None:
    # The place of the program is not settled then, so the word is still read as a file
    verdict = _verdict(ws, "jq -- .items data.json")
    assert verdict.kind == "allow", verdict.reason
    assert _reads(verdict, ws) == {".items", "data.json"}


@pytest.mark.parametrize(
    "command",
    [
        "grep -c '[A-Z]' notes.txt",
        "grep -c -e '[A-Z]' notes.txt",
        "grep -E -c '[0-9]+[a-z]+[A-Z]' notes.txt",
        "rg -c '[A-Z]' notes.txt",
        "rg -c -e '[^a-z]' notes.txt",
    ],
)
def test_a_search_pattern_that_may_be_one_name_runs(ws: Path, command: str) -> None:
    # /bin/sh of macOS takes b into the range under en_US.UTF-8, and the pattern is then b
    (ws / "b").write_text("b\n", encoding="utf-8")
    verdict = _verdict(ws, command)
    assert verdict.kind == "allow", verdict.reason
    assert _reads(verdict, ws) == {"notes.txt"}


@pytest.mark.parametrize("command", ["grep -c '[A-Z]' notes.txt", "rg -c '[A-Z]' notes.txt"])
def test_a_search_pattern_that_may_be_two_names_asks(ws: Path, command: str) -> None:
    for name in ("b", "e"):
        (ws / name).write_text("x\n", encoding="utf-8")
    # With two names for the range, grep and rg read the second as a file
    assert _verdict(ws, command).kind == "reject"


def test_a_search_pattern_that_may_be_one_name_outside_runs(ws: Path) -> None:
    verdict = _verdict(ws, "grep -c -e .?/o.txt notes.txt")
    assert verdict.kind == "allow", verdict.reason
    assert _reads(verdict, ws) == {"notes.txt"}


@pytest.mark.parametrize(
    "command",
    [
        "grep -f .?/o.txt notes.txt",
        "grep -c --file .?/o.txt notes.txt",
        "rg -f .?/o.txt notes.txt",
        # Written after an operand, a value is an operand where POSIXLY_CORRECT ends the options
        "grep -c x notes.txt -f .?/o.txt",
        "grep -c x notes.txt --include .?/o.txt",
    ],
)
def test_a_value_grep_opens_that_may_be_one_name_outside_asks(ws: Path, command: str) -> None:
    # sh and dash make the value ../o.txt, and grep and rg open the file a value of -f names
    verdict = _verdict(ws, command)
    assert verdict.kind == "reject"
    assert "outside workspace" in verdict.reason


@pytest.mark.parametrize(
    "command", ["grep -f sub/[[:alpha:]].json notes.txt", "rg -f sub/[^b].json notes.txt"]
)
def test_a_value_grep_opens_is_read_as_the_name_the_shell_gives(ws: Path, command: str) -> None:
    # The shell makes the value sub/a.json, a name Python's glob does not find for it
    verdict = _verdict(ws, command)
    assert verdict.kind == "allow", verdict.reason
    assert _reads(verdict, ws) == {"sub/a.json", "notes.txt"}


@pytest.mark.parametrize(
    ("command", "kind"),
    [
        ("grep -f keys/server.[[:alpha:]]ey notes.txt", "secret"),
        ("rg -f .e[^x]v notes.txt", "secret"),
        ("grep -f ../[[:alpha:]].txt notes.txt", "reject"),
        ("grep -c x notes.txt -f ../[^x].txt", "reject"),
    ],
)
def test_a_value_grep_opens_is_checked_as_the_name_the_shell_gives(
    ws: Path, command: str, kind: str
) -> None:
    assert _verdict(ws, command).kind == kind


@pytest.mark.parametrize(
    ("command", "reads"),
    [
        ("grep -f note?.txt notes.txt", {"notes.txt"}),
        ("grep -c -f sub/?.json notes.txt", {"sub/a.json", "notes.txt"}),
        # A value that names no file stays as written while it may be one name at most
        ("grep -c --include .?/o.txt x notes.txt", {"notes.txt"}),
        ("rg -c -g sub/[[:alpha:]].json x notes.txt", {"notes.txt"}),
    ],
)
def test_a_value_of_one_name_inside_runs(ws: Path, command: str, reads: set[str]) -> None:
    verdict = _verdict(ws, command)
    assert verdict.kind == "allow", verdict.reason
    assert _reads(verdict, ws) == reads


def test_past_the_limit_of_readings_a_glob_that_fits_no_name_runs(long_names: Path) -> None:
    assert wide_globs(_OVER) is None
    verdict = _verdict(long_names, f"cat {_OVER}")
    assert verdict.kind == "allow", verdict.reason


def test_past_the_limit_of_readings_the_name_python_finds_is_read(long_names: Path) -> None:
    (long_names / "acegikm").write_text("x\n", encoding="utf-8")
    verdict = _verdict(long_names, f"cat {_OVER}")
    assert verdict.kind == "allow", verdict.reason
    assert _reads(verdict, long_names) == {"acegikm"}


def test_past_the_limit_of_readings_a_name_one_reading_fits_is_read(long_names: Path) -> None:
    # With every ] but the last two quoted, the word is a bracket and [mn]
    (long_names / "am").write_text("x\n", encoding="utf-8")
    verdict = _verdict(long_names, f"cat {_OVER}")
    assert verdict.kind == "allow", verdict.reason
    assert _reads(verdict, long_names) == {"am"}


def test_past_the_limit_of_readings_a_name_outside_one_reading_fits_asks(
    long_names: Path,
) -> None:
    (long_names.parent / "am").write_text("x\n", encoding="utf-8")
    verdict = _verdict(long_names, f"cat ../{_OVER}")
    assert verdict.kind == "reject"
    assert "outside workspace: ../am" in verdict.reason


def test_past_the_limit_of_readings_a_secret_name_that_fits_is_named(ws: Path) -> None:
    word = ".[^a][^b][^c][^d][^e]"
    assert wide_globs(word) is None
    assert _verdict(ws, f"cat {word}").kind == "secret"


def test_a_filter_of_many_brackets_is_read_quickly(ws: Path) -> None:
    for i in range(300):
        (ws / f"n{i}").write_text("x\n", encoding="utf-8")
    command = "jq '" + ".[0]" * 400 + "' data.json"
    started = time.monotonic()
    verdict = _verdict(ws, command)
    assert time.monotonic() - started < 2
    assert verdict.kind == "allow", verdict.reason


@pytest.mark.parametrize(
    "command",
    [
        "rg -v -e twin/* notes.txt",
        "grep -c -e twin/? notes.txt",
        "grep -c twin/[ab] notes.txt",
        "rg -c twin/? notes.txt",
    ],
)
def test_a_search_pattern_of_two_names_for_one_file_asks(twins: Path, command: str) -> None:
    # The two links are two words for the shell, and grep and rg read the second as a file
    verdict = _verdict(twins, command)
    assert verdict.kind == "reject"
    assert "several words" in verdict.reason


@pytest.mark.parametrize(
    "command",
    [
        # The shell hands grep -m 1 2: the word after the value is then a file, not the pattern
        "grep -m [12] .?/o.txt notes.txt",
        "grep -c -A [12] .?/o.txt notes.txt",
        "rg -m [12] .?/o.txt notes.txt",
        "grep -m [12] lock/b.txt notes.txt",
        "grep -c --include [12] lock/b.txt notes.txt",
        "grep -f twin/? notes.txt",
    ],
)
def test_an_option_value_of_two_names_for_one_file_asks(twins: Path, command: str) -> None:
    verdict = _verdict(twins, command)
    assert verdict.kind == "reject"
    assert "several words" in verdict.reason


def test_a_program_glob_of_two_names_for_one_file_is_read_as_files(twins: Path) -> None:
    # jq takes twin/a as its program and opens twin/b
    verdict = _verdict(twins, "jq -n twin/?")
    assert verdict.kind == "allow", verdict.reason
    assert _reads(verdict, twins) == {"real/target.txt"}


@pytest.mark.parametrize(
    "command", ["grep -c -e twin/a notes.txt", "grep -m [1] x notes.txt", "jq -n twin/[a]"]
)
def test_one_name_that_is_a_link_stays_one_word(twins: Path, command: str) -> None:
    verdict = _verdict(twins, command)
    assert verdict.kind == "allow", verdict.reason
    assert _reads(verdict, twins) <= {"notes.txt"}


# The shell hands jq --arg k a values: values is then the program, and the word after it a file
_SHIFTED = [
    "jq -c --arg k [av]* {word}",
    "jq -c --arg [av]* v {word}",
    "jq --indent [av]* {word}",
    "jq -c --argjson k [av]* {word}",
    "jq -c --slurpfile k [av]* {word}",
    "jq -c --rawfile k [av]* {word}",
    "jq -rc --arg x y --arg k [av]* {word}",
    "jq -c --arg k ?alues {word}",
    "jq -c --arg k v* {word}",
    # One name here, and two beside a file named v
    "jq -c --arg k [av] {word}",
    "jq -c --arg k -[av]* {word}",
]


@pytest.mark.parametrize("command", _SHIFTED)
def test_past_a_glob_in_an_option_value_of_jq_the_next_word_is_a_read(
    pair: Path, command: str
) -> None:
    verdict = _verdict(pair, command.format(word=".items"))
    assert verdict.kind == "allow", verdict.reason
    assert ".items" in _reads(verdict, pair)


@pytest.mark.parametrize("command", _SHIFTED)
def test_past_a_glob_in_an_option_value_of_jq_a_word_that_may_be_outside_asks(
    pair: Path, command: str
) -> None:
    verdict = _verdict(pair, command.format(word=".?/o.txt"))
    assert verdict.kind == "reject"
    assert "outside workspace" in verdict.reason


@pytest.mark.parametrize(
    "command",
    [
        "jq -c --arg k v .items data.json",
        "jq -c --arg k values .items data.json",
        "jq -c --indent 2 .items data.json",
        # After the program, a value of several words leaves the program where it is
        "jq -c .items data.json --arg k [av]*",
        "jq -c .items --arg k [av]* data.json",
        "jq -c .items --indent [av]* data.json",
    ],
)
def test_without_a_glob_in_a_value_before_it_the_program_of_jq_is_not_a_read(
    pair: Path, command: str
) -> None:
    verdict = _verdict(pair, command)
    assert verdict.kind == "allow", verdict.reason
    reads = _reads(verdict, pair)
    assert ".items" not in reads
    assert "data.json" in reads


def test_a_value_of_several_words_after_the_program_of_jq_is_read_as_files(pair: Path) -> None:
    # The shell hands jq .items data.json --arg k a values, and jq opens values as well
    verdict = _verdict(pair, "jq -c .items data.json --arg k [av]*")
    assert verdict.kind == "allow", verdict.reason
    assert {"a", "values", "data.json"} <= _reads(verdict, pair)


class _Capture:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def decide(
        self, call: ToolUse, required: PermissionMode, warning: str | None = None
    ) -> PermissionOutcome:
        self.calls.append(str(call.input.get("command")))
        return PermissionOutcome(decision="deny", reason="captured")


def _policy(mode: PermissionMode, deny: str | None = None) -> PermissionPolicy:
    rules = f"\n## Deny\n- {deny}\n" if deny else ""
    return parse_policy_markdown(f"---\nmode: {mode.value}\n---\n{rules}").policy


async def _run(
    ws: Path, mode: PermissionMode, command: str, prompter: _Capture, deny: str | None = None
) -> str:
    provider = MockProvider(
        [ToolUse(id="b1", name="bash", input={"command": command}), MessageStop()]
    )
    rt = ConversationRuntime(
        session=new_session(ws, "mock-model"),
        provider=provider,
        tools=default_registry(),
        policy=_policy(mode, deny),
        prompt_builder=SystemPromptBuilder(),
        store=JSONLSessionStore(),
        hooks=HookRunner(HookConfig(), ws),
        config=RuntimeConfig(max_iterations=1),
    )
    with pytest.raises(MaxIterationsError):
        await rt.run_turn("go", prompter=prompter)
    block = rt.session.messages[2].blocks[0]
    assert isinstance(block, ToolResultBlock)
    return block.output


@pytest.mark.skipif(shutil.which("jq") is None, reason="jq is not installed")
@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize(
    "command",
    ["jq -c '.[0].items[1]' data.json", "jq -c '.[] | [.items[0], .items[1], .a[0]]' data.json"],
)
async def test_an_ordinary_filter_of_jq_runs_without_a_card(
    ws: Path, mode: PermissionMode, command: str
) -> None:
    prompter = _Capture()
    output = await _run(ws, mode, command, prompter)
    assert prompter.calls == []
    assert "2" in output
    assert SECRET not in output


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize(
    "command", ["jq . .?/o.txt", "grep -c -e x .?/o.txt", "grep -f .?/o.txt notes.txt"]
)
async def test_a_file_glob_that_reaches_the_parent_still_shows_a_card(
    ws: Path, mode: PermissionMode, command: str
) -> None:
    prompter = _Capture()
    output = await _run(ws, mode, command, prompter)
    assert prompter.calls == [command]
    assert OUTSIDE not in output


@pytest.mark.skipif(shutil.which("jq") is None, reason="jq is not installed")
@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("command", ["jq -c '.[0].items' data.json", "jq -c .[0].items data.json"])
async def test_a_path_rule_on_dot_names_does_not_stop_a_filter_of_jq(
    ws: Path, mode: PermissionMode, command: str
) -> None:
    prompter = _Capture()
    output = await _run(ws, mode, command, prompter, deny="* when path glob:.*")
    assert prompter.calls == []
    assert "[1,2]" in output


@pytest.mark.parametrize("mode", MODES)
async def test_a_path_rule_on_the_file_of_jq_still_denies(ws: Path, mode: PermissionMode) -> None:
    rule = "* when path glob:data.json"
    prompter = _Capture()
    output = await _run(ws, mode, "jq -c '.[0].items' data.json", prompter, deny=rule)
    assert prompter.calls == []
    assert f"deny rule: {rule}" in output


@pytest.mark.parametrize("mode", MODES)
async def test_a_path_rule_denies_a_file_a_glob_at_the_program_of_jq_gives(
    ws: Path, mode: PermissionMode
) -> None:
    # The shell hands jq lock/a.txt as its program and lock/b.txt as a file
    rule = "* when path glob:lock/b.txt"
    prompter = _Capture()
    output = await _run(ws, mode, "jq -n lock/?.txt", prompter, deny=rule)
    assert prompter.calls == []
    assert f"deny rule: {rule}" in output


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize(
    "command",
    [
        "grep -v -e twin/? notes.txt",
        "grep -m [12] .?/o.txt notes.txt",
        "grep -m [12] lock/b.txt notes.txt",
    ],
)
async def test_two_names_for_one_file_where_one_word_is_read_show_a_card(
    twins: Path, mode: PermissionMode, command: str
) -> None:
    prompter = _Capture()
    output = await _run(twins, mode, command, prompter, deny="* when path glob:lock/b.txt")
    assert prompter.calls == [command]
    assert TWIN not in output
    assert OUTSIDE not in output


@pytest.mark.parametrize("mode", MODES)
async def test_a_path_rule_denies_the_file_two_links_at_the_program_of_jq_lead_to(
    twins: Path, mode: PermissionMode
) -> None:
    rule = "* when path glob:real/target.txt"
    prompter = _Capture()
    output = await _run(twins, mode, "jq -n twin/?", prompter, deny=rule)
    assert prompter.calls == []
    assert f"deny rule: {rule}" in output


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize(
    "command", ["jq -c --arg k [av]* .items", "jq --indent [av]* .items", "jq --arg [av]* v .items"]
)
async def test_a_path_rule_denies_the_file_after_a_glob_in_an_option_value_of_jq(
    pair: Path, mode: PermissionMode, command: str
) -> None:
    rule = "* when path glob:.items"
    prompter = _Capture()
    output = await _run(pair, mode, command, prompter, deny=rule)
    assert prompter.calls == []
    assert f"deny rule: {rule}" in output
    assert ITEMS not in output


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize(
    "command", ["jq -R --arg k [av]* .?/o.txt", "jq -R --rawfile k [av]* .?/o.txt"]
)
async def test_a_word_outside_after_a_glob_in_an_option_value_of_jq_shows_a_card(
    pair: Path, mode: PermissionMode, command: str
) -> None:
    prompter = _Capture()
    output = await _run(pair, mode, command, prompter)
    assert prompter.calls == [command]
    assert OUTSIDE not in output
