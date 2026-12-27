"""Auto-allow: a jq program that is read from somewhere other than the command."""

from __future__ import annotations

import os
import random
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from satsumaestro.config.models import HookConfig, RuntimeConfig
from satsumaestro.engine.events import MessageStop, ToolUse
from satsumaestro.engine.runtime import ConversationRuntime
from satsumaestro.hooks.runner import HookRunner
from satsumaestro.prompt.builder import SystemPromptBuilder
from satsumaestro.security import state_write_guard
from satsumaestro.security.auto_allow import (
    _DEFAULT_SECRET_PATTERNS,
    _JQ_MODULE,
    AutoAllowVerdict,
    SecretMatcher,
    _jq_module,
    _jq_reads_elsewhere,
    evaluate_auto_allow,
)
from satsumaestro.security.enforcer import PermissionMode
from satsumaestro.security.jail import WorkspaceJail
from satsumaestro.security.policy import PermissionOutcome, default_policy
from satsumaestro.session.store import JSONLSessionStore, new_session
from satsumaestro.tools import default_registry
from satsumaestro.util.errors import MaxIterationsError
from tests.fixtures.mock_provider import MockProvider

_MODULE = "jq include or import reads a module"
_PROGRAM = "glob the shell may expand to a jq program"
_TOO_MANY = "glob that may stand for too many names"
# The path check reads the program of jq as a path glob in the widest reading of the shell,
# and refuses these filters
_READ_AS_PATHS = frozenset({"jq -n [^a][^a][^a][^a][^a]", "jq '[.[] | [.a[], .b[]]]' data.json"})
_WIDE_PATH_READING = pytest.mark.xfail(
    strict=True, reason="the path check reads a jq program as a path glob"
)

_FILES = {
    "prog.jq": "env\n",
    "mod.jq": "def x: env;\n",
    "data.json": '[{"a": 1}]\n',
    "sub/a.json": "{}\n",
    "sub/lib.jq": "def y: env;\n",
    "include/c.json": "{}\n",
    "import-map.json": "{}\n",
    "keys/server.key": "k\n",
    ".env": "KEY=1\n",
    ".satsuma/s.json": "{}\n",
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


@pytest.mark.parametrize(
    "command",
    [
        "jq -n -f prog.jq",
        "jq -n --from-file prog.jq",
        "jq -n --from-file=prog.jq",
        "jq -nf prog.jq",
        "jq -fn prog.jq",
        "jq -f prog.jq -n",
        "jq -n prog.jq -f",
        "jq -f prog.jq data.json",
        "cat data.json | jq -f prog.jq",
        "jq -n -L . x",
        "jq -n -L. x",
        "jq -nL . x",
        "jq -n -L sub y",
        "jq -n --library-path . x",
    ],
)
def test_a_program_file_or_a_module_folder_is_not_read_only(ws: Path, command: str) -> None:
    verdict = _verdict(command, ws)
    assert verdict.kind == "reject"
    assert "jq: option -" in (verdict.reason or "")


@pytest.mark.parametrize(
    "command",
    [
        "jq -n 'include \"./mod\"; x'",
        "jq -n 'include\"./mod\";x'",
        "jq -n 'include\t\"./mod\";x'",
        "jq -n 'include @text \"./mod\"; x'",
        "jq -n ' include \"./mod\"; x'",
        "jq -n 'import \"./mod\" as m; m::x'",
        "jq -n 'import @json \"./mod\" as m; m::x'",
        "jq -n 'module {}; include \"./mod\"; x'",
        "jq -n 'module {};import \"./mod\" as m; m::x'",
        'jq -n \'include "lib" {search: "./sub"}; y\'',
        "jq 'include \"./mod\"; x' data.json",
        "cat data.json | jq 'include \"./mod\"; x'",
    ],
)
def test_a_module_directive_is_not_read_only(ws: Path, command: str) -> None:
    verdict = _verdict(command, ws)
    assert verdict.kind == "reject"
    assert _MODULE in (verdict.reason or "")


_GLOBS = [
    ("env", "jq -n e*"),
    ("env", "jq -n e??"),
    ("env", "jq -n [e]nv"),
    ("env", "jq -n *"),
    ("env", "jq --arg a e* -n .a"),
    ("sub/env", "jq -n sub/e*"),
    ("sub/env", "jq . s*/*"),
    ("sub/env", "cd sub && jq -n e*"),
    ("$ENV", "jq -n ?ENV"),
    ("(env)", "jq -n ?env?"),
    ("(env)", "jq -n [^a][^a][^a][^a][^a]"),
    ("next-env.d.ts", "jq -n n*"),
    # A shell that matches a dot to .. hands jq ../env from the folder below
    ("env", "cd sub && jq -n .?/e*"),
    (".d/env", "jq -n .?/e*"),
    # Too many brackets to list their readings, so the word is read as *
    ("env", "jq '[.[] | [.a[], .b[]]]' data.json"),
    pytest.param('include "mod"; x', "jq -n i*", marks=pytest.mark.posix_only),
    pytest.param('#\ninclude #\n"mod"; x', "jq -n ?*", marks=pytest.mark.posix_only),
]


@pytest.mark.parametrize(("name", "command"), _GLOBS)
def test_a_glob_that_may_expand_to_such_a_program_is_not_read_only(
    ws: Path, name: str, command: str
) -> None:
    (ws / name).parent.mkdir(exist_ok=True)
    (ws / name).write_text("", encoding="utf-8")
    verdict = _verdict(command, ws)
    assert verdict.kind == "reject"
    assert _PROGRAM in (verdict.reason or "") or "jq env builtin" in (verdict.reason or "")


@pytest.mark.parametrize(("name", "command"), _GLOBS)
def test_without_a_file_of_that_name_the_glob_runs_as_before(
    ws: Path, name: str, command: str, request: pytest.FixtureRequest
) -> None:
    if command in _READ_AS_PATHS:
        request.applymarker(_WIDE_PATH_READING)
    expected = "reject" if "env" in command else "allow"
    assert _verdict(command, ws).kind == expected


@pytest.mark.parametrize(
    ("name", "command"),
    [
        ("myenv.json", "jq . m*.json"),
        ("envoy.json", "jq . e*.json"),
        ("$ENVIRON", "jq -n ?ENVIRON"),
        ("a.env", "jq . a.*"),
        ("imports", "jq . im*"),
    ],
)
def test_a_name_that_only_holds_the_letters_does_not_stop_a_glob(
    ws: Path, name: str, command: str
) -> None:
    (ws / name).write_text("", encoding="utf-8")
    assert _verdict(command, ws).kind == "allow"


@pytest.mark.parametrize(
    "command",
    ["ls e*", "cat e*", "wc -l e* data.json", "grep 'include \"mod\"; x' data.json"],
)
def test_another_command_is_not_read_as_jq(ws: Path, command: str) -> None:
    (ws / "env").write_text("", encoding="utf-8")
    assert _verdict(command, ws).kind == "allow"


def test_a_glob_with_too_many_readings_is_not_read_only(ws: Path) -> None:
    verdict = _verdict("jq -n .?/.?/.?/.?/.?/.?/.?", ws)
    assert verdict.kind == "reject"
    assert _TOO_MANY in (verdict.reason or "")


@pytest.mark.parametrize(
    "command",
    [
        "jq . data.json",
        "jq .[0] data.json",
        "jq -c .[] data.json",
        "jq -r .a? data.json",
        "jq -r '.[] | [.name, .version] | @tsv' data.json",
        "jq '.a // .b' data.json",
        "jq . *.json",
        "jq . sub/*.json",
        "cat data.json | jq .[0]",
        "jq --arg a b .a data.json",
        "jq -rc .a data.json",
        "jq -sR . data.json",
        "jq -S --tab . data.json",
        "jq --sort-keys --indent 2 . data.json",
        "jq --stream . data.json",
        "jq -h",
    ],
)
def test_a_program_written_in_the_command_runs_as_before(ws: Path, command: str) -> None:
    assert _verdict(command, ws).kind == "allow"


@pytest.mark.parametrize(
    "command",
    [
        "jq .include data.json",
        "jq '.include, .import' data.json",
        "jq '.[] | select(.type == \"import\")' data.json",
        "jq '.[] | select(.kind == \"include\") | .path' data.json",
        "jq . include/c.json",
        "jq . include/*.json",
        "jq . import-map.json",
        "jq -n i*",
        "jq . i*.json",
        "jq 'def imports: .a; imports | \"\\(.)\"' data.json",
    ],
)
def test_the_words_include_and_import_elsewhere_run_as_before(ws: Path, command: str) -> None:
    assert _verdict(command, ws).kind == "allow"


@_WIDE_PATH_READING
@pytest.mark.parametrize(
    "command",
    [
        # Read as .*, which matches .env, and .env as a jq program is a field of the input
        "jq '.[] | [.[0], .[1], .[2]]' data.json",
        "jq '.[] | [.a[], .b[], .c[]] | @csv' data.json",
    ],
)
def test_a_hidden_file_whose_name_is_a_field_does_not_stop_a_filter(ws: Path, command: str) -> None:
    (ws / ".env.local").write_text("", encoding="utf-8")
    assert _verdict(command, ws).kind == "allow"


@pytest.mark.parametrize(
    "command",
    [
        "jq -f prog.jq .env",
        "jq -n -L . . .env",
        "jq 'include \"./mod\"; .' keys/server.key",
        "jq . .e*",
    ],
)
def test_a_secret_file_named_beside_such_a_program_is_still_a_secret(
    ws: Path, command: str
) -> None:
    assert _verdict(command, ws).kind == "secret"


@pytest.mark.parametrize(
    "command",
    [
        "jq -f prog.jq .satsuma/s.json",
        "jq -nf prog.jq .satsuma/s.json",
        "jq --from-file prog.jq .satsuma/s.json",
        "jq -L . . .satsuma/s.json",
        "jq 'include \"./mod\"; .' .satsuma/s.json",
    ],
)
def test_such_a_program_is_not_a_write_for_the_state_directory_check(
    ws: Path, command: str
) -> None:
    assert state_write_guard.check_bash(command, ws) is None


_JQ = shutil.which("jq")


@pytest.mark.posix_only
@pytest.mark.skipif(_JQ is None, reason="jq is not installed")
@pytest.mark.parametrize(
    "command",
    [
        "jq -n e*",
        "jq -n ?ENV",
        "jq -n -f prog.jq",
        "jq -n prog.jq -f",
        "jq -n 'include \"./mod\"; x'",
        "jq -n 'include @text \"./mod\"; x'",
        "jq -n -L sub 'include \"lib\"; y'",
        'jq -n \'include "lib" {search: "./sub"}; y\'',
        "jq -n 'import \"./mod\" as m; m::x'",
    ],
)
def test_jq_prints_the_environment_through_each_of_these(ws: Path, command: str) -> None:
    for name in ("env", "$ENV"):
        (ws / name).write_text("", encoding="utf-8")
    env = {**os.environ, "HOME": str(ws / "sub"), "PROBE_NAME": "probe-value"}
    done = subprocess.run(
        ["/bin/sh", "-c", command], cwd=ws, env=env, capture_output=True, text=True, check=False
    )
    assert "probe-value" in done.stdout
    assert _verdict(command, ws).kind == "reject"


class _CapturePrompter:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def decide(
        self, call: ToolUse, required: PermissionMode, warning: str | None = None
    ) -> PermissionOutcome:
        self.calls.append(str(call.input.get("command")))
        return PermissionOutcome(decision="deny", reason="captured")


@pytest.mark.posix_only
@pytest.mark.parametrize("mode", [PermissionMode.READ_ONLY, PermissionMode.WORKSPACE_WRITE])
@pytest.mark.parametrize(
    "command",
    ["jq -n e*", "jq -n -f prog.jq", "jq -n 'include \"./mod\"; x'", "cd sub && jq -n -L . y"],
)
async def test_the_runtime_asks_before_it_runs_such_a_program(
    ws: Path, mode: PermissionMode, command: str
) -> None:
    (ws / "env").write_text("", encoding="utf-8")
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
    assert prompter.calls == [command]


def test_the_module_search_that_stops_at_the_last_quote_answers_as_the_whole_search() -> None:
    rng = random.Random(1226)
    pieces = [";", '"', " ", "import", "include", "x", "\n", "."]
    words = ["".join(rng.choices(pieces, k=rng.randrange(9))) for _ in range(20_000)]
    assert [word for word in words if _jq_module(word) != bool(_JQ_MODULE.search(word))] == []
    assert any(_jq_module(word) for word in words)


@pytest.mark.parametrize("word", ['include "', 'x; import "', 'import "a" as b; b::x'])
def test_a_directive_that_ends_at_the_last_quote_is_a_module(word: str) -> None:
    assert _jq_module(word)


def test_a_long_filter_of_import_words_with_no_quote_after_them_is_read_quickly(ws: Path) -> None:
    # Each import was read to the end of the word, which took over 3 seconds on this one
    word = '"' + ";import " * 40_000
    start = time.perf_counter()
    assert _jq_reads_elsewhere("jq", [word], ws, WorkspaceJail(ws)) is None
    assert time.perf_counter() - start < 1.0
