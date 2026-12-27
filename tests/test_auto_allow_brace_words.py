"""Auto-allow: a path word the shell may expand by braces, read without seeing its quotes."""

from __future__ import annotations

import random
import re
import subprocess
import time
from pathlib import Path

import pytest

from satsumaestro.config.models import HookConfig, RuntimeConfig
from satsumaestro.engine.events import MessageStop, ToolUse
from satsumaestro.engine.runtime import ConversationRuntime
from satsumaestro.hooks.runner import HookRunner
from satsumaestro.prompt.builder import SystemPromptBuilder
from satsumaestro.security.auto_allow import (
    _DEFAULT_SECRET_PATTERNS,
    AutoAllowVerdict,
    SecretMatcher,
    _brace_word,
    evaluate_auto_allow,
)
from satsumaestro.security.enforcer import PermissionMode
from satsumaestro.security.jail import WorkspaceJail
from satsumaestro.security.policy import PermissionOutcome, default_policy
from satsumaestro.session.store import JSONLSessionStore, new_session
from satsumaestro.tools import default_registry
from satsumaestro.util.errors import MaxIterationsError
from tests.fixtures.mock_provider import MockProvider

_REASON = "brace expansion"

_FILES = {
    "a.txt": "b\na\n",
    "data.json": '[{"a": 1}]\n',
    "victim.txt": "v\n",
    "sub/f.txt": "f\n",
    "keys/server.key": "key-mark\n",
    ".env": "ENV-MARK=1\n",
}


@pytest.fixture
def ws(tmp_path: Path) -> Path:
    root = tmp_path / "ws"
    for name, text in _FILES.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
    return root


def _verdict(command: str, ws: Path) -> AutoAllowVerdict:
    matcher = SecretMatcher(_DEFAULT_SECRET_PATTERNS)
    return evaluate_auto_allow(command, jail=WorkspaceJail(ws), secrets=matcher)


def _sh(text: str, ws: Path) -> str:
    """``/bin/sh`` で ``text`` を動かした標準出力。"""
    done = subprocess.run(
        ["/bin/sh", "-c", text], cwd=ws, capture_output=True, text=True, check=False
    )
    return done.stdout


def _sh_words(text: str, ws: Path) -> list[str]:
    return _sh(f"printf '%s\\n' {text}", ws).split("\n")[:-1]


def _needs_braces(ws: Path) -> None:
    if _sh_words("{a,b}", ws) != ["a", "b"]:
        pytest.skip("/bin/sh does not expand braces")


@pytest.mark.parametrize(
    "command",
    [
        "cat {.env,b{c}}",
        "cat {a.txt,b{c}}",
        "cat a.txt{,{}}",
        "cat {a.txt,b'{'}",
        "head -1 {keys/server.key,x{1}}",
        "head -1 keys/{server.key,x{1}}",
        "head -n 1 sub/{f.txt,x{1}}",
        "ls {sub,x{}}",
        "cat < {a.txt,b{c}}",
        "cat a.txt | grep -c b {.env,x{1}}",
        "cd sub && cat {f.txt,x{}}",
        "find . -name victim.txt {-delete,-name,x{}}",
        "find . {-delete,-name,x{}}",
        "sort {--output=out.txt,a.txt,x{}}",
        "grep {-r,KEY,x{}} .",
        "git log {--output=x,--oneline,y{}}",
        "git show {HEAD:a.txt,x{}}",
        "git -C {sub,x{}} log",
    ],
)
def test_a_path_word_with_a_brace_inside_its_braces_is_not_read_only(
    ws: Path, command: str
) -> None:
    verdict = _verdict(command, ws)
    assert verdict.kind == "reject"
    assert _REASON in (verdict.reason or "")


@pytest.mark.parametrize(
    "command",
    [
        "jq '{a: 1}, {b: 2}' data.json",
        "jq '{a: {b: 1}, c: 2}' data.json",
        "grep -E 'a{2}, b{3}' a.txt",
        "grep -e 'a{2}, b{3}' a.txt",
    ],
)
def test_braces_the_check_cannot_tell_from_quoted_ones_are_not_read_only(
    ws: Path, command: str
) -> None:
    verdict = _verdict(command, ws)
    assert verdict.kind == "reject"
    assert _REASON in (verdict.reason or "")


@pytest.mark.parametrize(
    "command",
    ["cat {a.txt,b{c}} .env", "head -1 {a.txt,x{1}} keys/server.key", "cat .env {a.txt,b{c}}"],
)
def test_a_secret_file_named_beside_such_a_word_is_still_a_secret(ws: Path, command: str) -> None:
    assert _verdict(command, ws).kind == "secret"


@pytest.mark.parametrize(
    "command",
    [
        "cat k{eys,x{}}/server.key",
        "cat keys/{server,x{}}.key",
        "cat keys/{server,x}.key",
        "cat {a,b}.key",
        "head -n1 k{eys,x{}}/server.key",
        "cat < k{eys,x{}}/server.key",
        "git -C k{eys,x{}}/server.key log",
        "cd sub && cat ../k{eys,x{}}/server.key",
    ],
)
def test_a_word_that_names_a_secret_file_as_it_is_written_is_a_secret(
    ws: Path, command: str
) -> None:
    assert _verdict(command, ws).kind == "secret"


@pytest.mark.parametrize("word", ["{../x,y{}}", "/etc/{passwd,x{}}", "{a.txt,b{c}}"])
def test_a_word_that_names_no_secret_file_as_it_is_written_is_refused_for_its_braces(
    ws: Path, word: str
) -> None:
    verdict = _verdict(f"cat {word}", ws)
    assert (verdict.kind, verdict.reason) == ("reject", f"brace expansion: {word}")


@pytest.mark.parametrize(
    "command",
    [
        "git log HEAD@{1}..HEAD@{0}",
        "git diff HEAD@{1}..HEAD",
        "git show stash@{0}",
        "jq '{a: 1}' data.json",
        "jq '.[] | {id}' data.json",
        "jq '{a: 1} | {b: 2}' data.json",
        "grep -E 'a{2}b{3}' a.txt",
        "grep -E '(a{2}|b{3})' a.txt",
        "grep '}, {' a.txt",
        "grep '{a, b' a.txt",
        "grep 'a, b}' a.txt",
        "grep '{a.b}' a.txt",
        "grep 'a..b}' a.txt",
        "grep '{a..b' a.txt",
        "cut -d, -f1 a.txt",
        "ls {}",
    ],
)
def test_a_word_the_shell_leaves_as_written_runs_as_before(ws: Path, command: str) -> None:
    assert _verdict(command, ws).kind == "allow"


@pytest.mark.parametrize("command", ["cd {sub,x{}} && cat f.txt", "cd {sub,x'{'} && cat f.txt"])
def test_a_cd_to_such_a_word_is_not_read_only(ws: Path, command: str) -> None:
    for name in ("{sub,x{}}", "{sub,x{}"):
        (ws / name).mkdir()
        (ws / name / "f.txt").write_text("f\n", encoding="utf-8")
    verdict = _verdict(command, ws)
    assert verdict.kind == "reject"
    assert "cd target not literal" in (verdict.reason or "")


@pytest.mark.parametrize("name", ["{.aws,x{}}", "{.aws,x}"])
@pytest.mark.parametrize("option", ["", "-P "])
def test_a_secret_file_named_after_a_cd_to_such_a_word_is_still_a_secret(
    ws: Path, name: str, option: str
) -> None:
    (ws / name).mkdir()
    assert _verdict(f"cd {option}{name}; cat credentials", ws).kind == "secret"
    verdict = _verdict(f"cd {option}{name}; cat f.txt", ws)
    assert (verdict.kind, verdict.reason) == ("reject", f"cd: cd target not literal: {name}")


@pytest.mark.parametrize("name", ["{sub,x{}}", "{sub,x}"])
def test_a_cd_to_such_a_word_with_no_folder_of_that_name_is_not_read_only(
    ws: Path, name: str
) -> None:
    assert _verdict(f"cd {name} && cat f.txt", ws).kind == "reject"
    assert _verdict(f"cd {name}; cat credentials", ws).kind == "reject"


@pytest.mark.posix_only
def test_sh_does_not_move_to_the_folder_named_as_such_a_word_is_written(ws: Path) -> None:
    _needs_braces(ws)
    (ws / "{sub,x{}}").mkdir()
    assert not _sh("cd {sub,x{}} && pwd", ws).strip().endswith("}")
    assert _verdict("cd {sub,x{}} && cat f.txt", ws).kind == "reject"


@pytest.mark.posix_only
@pytest.mark.parametrize(
    ("word", "words"),
    [
        ("{.env,b{c}}", [".env", "b{c}"]),
        ("a.txt{,{}}", ["a.txt", "a.txt{}"]),
        ("{a.txt,b'{'}", ["a.txt", "b{"]),
        ("keys/{server.key,x{1}}", ["keys/server.key", "keys/x{1}"]),
        ("{-delete,-name,x{}}", ["-delete", "-name", "x{}"]),
        ("""{a:1"}",' {'b:2}""", ["a:1}", " {b:2"]),
        ("""a{2"}",' b{'3}""", ["a2}", "a b{3"]),
    ],
)
def test_sh_makes_several_words_of_such_a_word(ws: Path, word: str, words: list[str]) -> None:
    _needs_braces(ws)
    assert _sh_words(word, ws) == words
    assert _verdict(f"ls {word}", ws).kind == "reject"


@pytest.mark.posix_only
@pytest.mark.parametrize(
    "word",
    [
        "HEAD@{1}..HEAD@{0}",
        "stash@{0}",
        "{a}{b}",
        "a{2}b{3}",
        "},{",
        "{a,b",
        "a,b}",
        "{a.b}",
        "a..b}",
        "{a..b",
        "{}",
    ],
)
def test_sh_leaves_a_word_without_a_comma_or_a_sequence_in_braces(ws: Path, word: str) -> None:
    _needs_braces(ws)
    assert _sh_words(word, ws) == [word]
    assert _verdict(f"ls {word}", ws).kind == "allow"


@pytest.mark.posix_only
@pytest.mark.parametrize(
    ("command", "mark"),
    [
        ("cat {.env,b{c}}", "ENV-MARK"),
        ("head -1 keys/{server.key,x{1}}", "key-mark"),
        ("cat k{eys,x{}}/server.key", "key-mark"),
    ],
)
def test_sh_reads_a_secret_file_through_such_a_word(ws: Path, command: str, mark: str) -> None:
    _needs_braces(ws)
    assert mark in _sh(command, ws)
    assert _verdict(command, ws).kind != "allow"


@pytest.mark.posix_only
def test_sh_deletes_a_file_through_such_a_word(ws: Path) -> None:
    _needs_braces(ws)
    command = "find . -name victim.txt {-delete,-name,x{}}"
    _sh(command, ws)
    assert not (ws / "victim.txt").exists()
    assert _verdict(command, ws).kind == "reject"


class _CapturePrompter:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def decide(
        self, call: ToolUse, required: PermissionMode, warning: str | None = None
    ) -> PermissionOutcome:
        self.calls.append(str(call.input.get("command")))
        return PermissionOutcome(decision="deny", reason="captured")


async def _asked(ws: Path, mode: PermissionMode, command: str) -> list[str]:
    """``command`` を bash のツールで 1 回だけ動かし、確認に出たコマンドの並びを返す。"""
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
        config=RuntimeConfig(max_iterations=1),
    )
    prompter = _CapturePrompter()
    with pytest.raises(MaxIterationsError):
        await runtime.run_turn("go", prompter=prompter)  # type: ignore[arg-type]
    return prompter.calls


@pytest.mark.posix_only
@pytest.mark.parametrize("mode", [PermissionMode.READ_ONLY, PermissionMode.WORKSPACE_WRITE])
@pytest.mark.parametrize(
    "command",
    ["cat {.env,b{c}}", "head -1 keys/{server.key,x{1}}", "cd sub && cat {f.txt,x{}}"],
)
async def test_the_runtime_asks_before_it_runs_such_a_word(
    ws: Path, mode: PermissionMode, command: str
) -> None:
    assert await _asked(ws, mode, command) == [command]


@pytest.mark.posix_only
async def test_the_runtime_asks_before_a_find_that_may_delete(ws: Path) -> None:
    command = "find . -name victim.txt {-delete,-name,x{}}"
    assert await _asked(ws, PermissionMode.WORKSPACE_WRITE, command) == [command]
    assert (ws / "victim.txt").exists()


@pytest.mark.parametrize(
    "word",
    ["{a,b}", "{a{b,c}", "{a,b{c}", "a{,}", "{{,}", "{a}{b,c}", "{1..3}", "x{a{1..3}", "{..}"],
)
def test_a_comma_between_two_braces_or_a_sequence_in_one_pair_is_a_brace_word(word: str) -> None:
    assert _brace_word(word)


@pytest.mark.parametrize(
    "word",
    ["", "{}", "{a}b,c", "},{", "{a,b", "a,b}", "{1..{3}", "{a..b", "{.}.{.}", "{1}..{0}"],
)
def test_a_word_without_them_is_not_a_brace_word(word: str) -> None:
    assert not _brace_word(word)


def test_the_walk_over_a_word_answers_as_the_pattern_it_replaced() -> None:
    pattern = re.compile(r"\{.*,.*\}|\{[^{}]*\.\.[^{}]*\}")
    rng = random.Random(1226)
    words = ["".join(rng.choices("{},.ab-", k=rng.randrange(14))) for _ in range(20_000)]
    assert [word for word in words if _brace_word(word) != bool(pattern.search(word))] == []


_LONG_WORDS = {"commas": "{" * 2_000 + "," * 2_000, "dots": "{" + ".." * 20_000}


@pytest.mark.parametrize("shape", sorted(_LONG_WORDS))
@pytest.mark.parametrize("form", ['hostname "-{}"', 'cat "{}"', 'sort "-{}" a.txt', 'cd "{}"'])
def test_a_long_word_with_no_closing_brace_is_read_quickly(ws: Path, form: str, shape: str) -> None:
    # The pattern tried each brace against each comma, and took over 2 seconds on these words
    start = time.perf_counter()
    verdict = _verdict(form.replace("{}", _LONG_WORDS[shape]), ws)
    assert time.perf_counter() - start < 1.0
    assert "brace" not in verdict.reason


def test_a_long_word_the_shell_may_expand_is_still_not_read_only(ws: Path) -> None:
    word = "{" * 2_000 + "," * 2_000 + "}"
    assert _REASON in _verdict(f'cat "{word}"', ws).reason
    assert "by braces" in _verdict(f'sort "-{word}" a.txt', ws).reason
