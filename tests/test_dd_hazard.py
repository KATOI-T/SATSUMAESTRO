"""The hazard check of dd: a dd that writes to standard output runs, one that writes a file asks."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from satsumaestro.config.models import HookConfig, RuntimeConfig
from satsumaestro.engine.events import AssistantEvent, MessageStop, TextDelta, ToolUse
from satsumaestro.engine.runtime import ConversationRuntime
from satsumaestro.engine.turn import NONINTERACTIVE_DENY_REASON
from satsumaestro.hooks.runner import HookRunner
from satsumaestro.prompt.builder import SystemPromptBuilder
from satsumaestro.security.bash_pipeline import hazard_warning, review_command
from satsumaestro.security.command_words import CommandTooComplex
from satsumaestro.security.deletion_guard import _Located, _located_commands
from satsumaestro.security.enforcer import PermissionMode
from satsumaestro.security.policy import PermissionOutcome, default_policy
from satsumaestro.security.remember_guard import DESTRUCTIVE, remember_blocker
from satsumaestro.session.models import ToolResultBlock
from satsumaestro.session.store import JSONLSessionStore, new_session
from satsumaestro.tools import default_registry
from tests.fixtures.mock_provider import SequencedMockProvider

_DD = "copies raw bytes to its target"


@pytest.mark.parametrize(
    "command",
    [
        "dd if=data.bin bs=4 count=1 status=none",
        "dd if=data.bin bs=1 skip=4 count=8 2>/dev/null | od -c",
        "dd if=data.bin bs=4 count=1 | wc -c > out.txt",
        "dd if=data*.bin count=1 status=none",
        "dd if=dat?.bin bs=4 count=1",
        "dd if=d[a]ta.bin count=1",
        "dd if=*of* count=1",
        "dd",
        "dd --help",
        "grep -c 'add if=' notes.txt",
        "grep -rn 'odd if=x' .",
        "grep -c 'add of=' notes.txt",
        "cat ddrescue.log | grep -c 'of='",
        "dd if=data.bin count=1 | grep -c proof=",
        "echo add {1..2000}",
        "c[a]t of=notes.txt",
        "dd if=data.bin count=1 | od -c\necho of=done",
        "man dd",
        'cat dd.log | grep "$X"',
        "head -c 12 data.bin | od -c",
        "ls {1..2000}",
    ],
)
def test_a_command_that_writes_no_file_with_dd_is_not_a_hazard(command: str) -> None:
    """of= の無い dd と、dd を動かさない文は確認に回さない。"""
    assert hazard_warning(command).kind == "allow"


@pytest.mark.parametrize(
    "command",
    [
        "dd if=data.bin of=copy.bin",
        "dd of=copy.bin",
        "dd if=/dev/urandom of=/dev/nvme0n1",
        "dd if=a o'f'=b",
        'dd if=a "of"=b',
        "dd if=a o\\f=b",
        "dd {if,of}=x",
        "dd if=a $X",
        'dd if=a "$@"',
        "dd if=a *",
        "dd if=a [o]f=b",
        "dd if=a `echo o`f=b",
        "ls | xargs dd if=/dev/zero",
        "ls | XARGS dd if=/dev/zero",
        "sh -c 'dd if=a of=b'",
        "eval 'dd if=a of=b'",
        "bash <<< 'dd if=a of=b'",
        "f() { dd if=a of=b; }; f",
        "alias x='dd if=a of=b'; x",
        "echo 'dd if=a of=b' | sh",
        "echo 'DD if=a of=b' | sh",
        "ssh host 'dd if=/dev/zero of=/dev/sda'",
        "busybox dd if=a of=b",
        "cat <<< 'dd if=a of=b'",
        "sudo dd if=/dev/zero of=/dev/sda",
        "env -i dd if=a of=b",
        "/bin/dd if=a of=b",
        "DD if=a of=b",
        "d[d] if=a of=b",
        "d\\d if=a of=b",
        "dd if=a {1..2000}",
    ],
)
def test_a_dd_that_writes_or_may_write_a_file_is_a_hazard(command: str) -> None:
    """of= で書く dd と、展開・xargs・ほかのプログラムへの文で書きうる dd は確認に回す。"""
    verdict = hazard_warning(command)
    assert verdict.kind == "warn" and _DD in verdict.message


@pytest.mark.parametrize(
    "command",
    [
        "IN='data.bin of=copy.bin'; dd if=$IN count=1 status=none",
        "dd if=$IN bs=$N count=1",
        "dd if=${IN} count=1",
        'dd if="$IN" count=1',
        "dd if=data.bin count=$N",
        "dd if=data.bin bs=4 count=1 status=$S",
        "dd if=data.bin count=`echo 1`",
        "dd if=data.bin skip=$((N + 1)) count=1",
    ],
)
def test_a_dd_whose_operand_value_the_shell_may_split_is_a_hazard(command: str) -> None:
    """値に $ かバッククォートのあるオペランドは、語に分かれて of= になりうるので確認に回す。"""
    verdict = hazard_warning(command)
    assert verdict.kind == "warn" and _DD in verdict.message


@pytest.mark.parametrize(
    "command",
    [
        "printf '%s\\n' 'dd if=data.bin \\\nof=copy.bin count=1 status=none' | sh",
        "echo 'dd if=a \"of\"=b' | sh",
        "echo 'dd if=a o\\f=b' | sh",
        "printf 'dd if=a\\tof=b\\n' | sh",
        "printf 'dd if=a\\x20of=b' | sh",
        "echo 'X=of; dd if=a $X=b' | sh",
        "echo 'dd if=a count=1' | sh",
        "echo 'DD if=a count=1' | sh",
        "cat <<'EOF' | sh\ndd if=a count=1\nEOF",
        'ssh host dd if=a "$X"',
        "ssh host dd $X",
        "busybox dd if=a $X",
        "grep 'dd if=' notes.txt",
        "f() { dd if=a count=1; }; f; echo 'dd if=a o\\f=b' | sh",
        "d[d] if=a count=1; echo 'dd if=a \\\nof=b' | sh",
        "echo 'd\\\nd if=a count=1' | sh",
        "echo 'dd\tif=a count=1' | sh",
        "ssh host dd `cat ops`",
    ],
)
def test_a_dd_that_another_program_may_run_from_a_string_is_a_hazard(command: str) -> None:
    """読み手が開かない文の中の dd は、of= が見えなくても確認に回す。"""
    verdict = hazard_warning(command)
    assert verdict.kind == "warn" and _DD in verdict.message


@pytest.mark.parametrize(
    "command",
    [
        "dd if=data.bin \\\ncount=1 status=none",
        "f() { dd if=data.bin count=1; }; f; f",
        "alias r='dd if=data.bin count=1'; r",
        "sh <<'EOF'\ndd if=data.bin count=1\nEOF",
        "find . -name '*.bin' -exec dd if={} count=1 \\;",
        "sudo dd if=data.bin count=1",
        "echo dd is a tool",
        "dd if=data.bin count=1 \\\n| od -c",
        "echo of=x; dd if=data.bin count=1",
    ],
)
def test_a_dd_the_reader_finds_in_the_text_is_read_by_its_operands(command: str) -> None:
    """読み手が見つける dd は、文の中の数が同じなら of= の有無で決める。"""
    assert hazard_warning(command).kind == "allow"


@pytest.mark.parametrize(
    "command",
    [
        "find . -name '*.img' | xargs dd count=1",
        "xargs -a list.txt dd if=a count=1",
        "cat ops | xargs sudo dd if=a",
        "cat ops | xargs -n 2 env dd if=a",
        "cat ops | xargs -I{} sh -c 'dd if=a {}'",
        "cat ops | xargs busybox dd",
        "cat ops | xargs ssh host dd",
        "cat ops | xargs DD if=a",
        "cat ops | xargs d[d] if=a",
        "cat ops | /usr/bin/XARGS dd if=a",
        "cat ops | x[a]rgs dd if=a",
        "cat ops | xargs xargs dd",
        "cat ops | xargs xargs d[d] if=a",
        "cat ops | sudo xargs -- dd if=a",
        "sh -c 'cat ops | xargs dd if=a'",
        "f() { xargs dd if=a; }; cat ops | f",
        "xargs dd <<< 'of=copy.bin'",
    ],
)
def test_a_dd_that_xargs_may_give_operands_is_a_hazard(command: str) -> None:
    """xargs が動かす dd は、入力から of= を受け取りうるので確認に回す。"""
    verdict = hazard_warning(command)
    assert verdict.kind == "warn" and _DD in verdict.message


@pytest.mark.parametrize(
    "command",
    [
        "dd if=data.bin count=1 | xargs echo",
        "dd count=1 < data.bin | xargs -n1 printf '%s\\n'",
        "ls | xargs wc -l; dd if=data.bin count=1 status=none",
        "dd if=data.bin count=1 | xargs -I{} echo {}",
        "sh -c 'dd if=data.bin count=1 | xargs echo'",
        "dd if=data.bin count=1 | x[a]rgs echo",
    ],
)
def test_a_dd_beside_an_xargs_that_runs_another_program_is_read_by_its_operands(
    command: str,
) -> None:
    """ほかのプログラムを動かす xargs の横の dd は、自分のオペランドで決める。"""
    assert hazard_warning(command).kind == "allow"


def test_a_dd_with_an_xargs_the_reader_cannot_read_again_is_a_hazard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """xargs の読み直しが読めないときは、dd がオペランドを受け取りうるとみなす。"""
    command = "cat ops | xargs dd if=a"

    def first_only(text: str, cwd: Path) -> _Located:
        if text != command:
            raise CommandTooComplex("too complex")
        return _located_commands(text, cwd)

    monkeypatch.setattr("satsumaestro.security.bash_pipeline._located_commands", first_only)
    verdict = hazard_warning(command)
    assert verdict.kind == "warn" and _DD in verdict.message


@pytest.mark.parametrize(
    "command",
    [
        "sh -c 'dd if=img.bin >/dev/sda'",
        "sh -c 'dd if=img.bin >>/dev/sda'",
        "sh -c 'dd if=img.bin 1>/dev/disk2'",
        "sh -c 'dd if=img.bin &>/dev/nvme0n1'",
        "sh -c 'dd if=img.bin 1<>/dev/sda'",
        "sh -c 'dd if=img.bin >|/dev/sda'",
        "sh -c 'dd if=img.bin >\"/dev/sda\"'",
        "sh -c 'dd if=img.bin >&/dev/sda'",
        'sh -c "dd if=img.bin >/dev/sda"',
        "sudo sh -c 'dd if=img.bin >/dev/sda'",
        "bash <<< 'dd if=img.bin >/dev/sda'",
        "sh <<'EOF'\ndd if=img.bin >/dev/sda\nEOF",
        "eval 'dd if=img.bin >/dev/sda'",
        "eval dd if=img.bin \\>/dev/sda",
        "sh -c 'dd if=img.bin >/dev/$D'",
        "sh -c 'dd if=img.bin > \"$OUT\"'",
        "sh -c 'exec >/dev/sda; dd if=img.bin'",
        "sh -c 'd[d] if=img.bin >/dev/sda'",
        "sh -c 'dd bs=1M < img.bin >/dev/sda'",
        "sh -c 'cd /dev && dd if=img.bin > sda'",
        "dd if=img.bin | sh -c 'cat >/dev/sda'",
        "sh -c 'dd if=data.bin count=1 > copy.bin'",
        "ssh host 'dd < img.bin > /dev/sda'",
        "echo 'dd < img.bin >/dev/sda' | sh",
        'sh -c "dd if=a >\'x"',
        "sh -c \"dd if=a >\\$'x'\"",
    ],
)
def test_a_dd_whose_output_a_script_redirects_to_a_file_is_a_hazard(command: str) -> None:
    """sh・eval などに渡す文が dd の出力をファイルへ向けるなら、of= と同じに確認に回す。"""
    verdict = hazard_warning(command)
    assert verdict.kind == "warn" and _DD in verdict.message


@pytest.mark.parametrize(
    "command",
    [
        "cd /dev && dd if=img.bin > sda",
        "cd / && dd if=img.bin > dev/sda",
        "pushd /dev && dd if=img.bin > sda",
        "env -C /dev sh -c 'dd if=img.bin > sda'",
        'cd "$X" && dd if=img.bin > out.bin',
        "cd sub && dd if=data.bin count=1 > copy.bin",
        "f() { cd /dev; }; f; dd if=img.bin > sda",
    ],
)
def test_a_dd_whose_output_goes_to_a_relative_path_after_a_cd_is_a_hazard(
    command: str,
) -> None:
    """cd で場所が動いた後の相対の行き先は、作業場所の確かめが読まないので確認に回す。"""
    verdict = hazard_warning(command)
    assert verdict.kind == "warn" and _DD in verdict.message


@pytest.mark.parametrize(
    "command",
    [
        "sh -c 'dd if=data.bin count=1 >/dev/null'",
        "sh -c 'dd if=data.bin count=1 2>/dev/null | od -c'",
        "sh -c 'dd if=data.bin count=1 >&2'",
        "sh -c 'dd if=data.bin count=1 2>&1 | od -c'",
        "sh -c 'dd if=data.bin count=1 >/dev/stdout'",
        "sh -c 'dd count=1 < data.bin | od -c'",
        "bash <<< 'dd if=data.bin count=1 2>/dev/null'",
        "dd if=data.bin count=1 > copy.bin",
        "dd if=data.bin count=1 1>&2",
        "cd sub && dd if=../data.bin count=1 2>/dev/null | od -c",
        "cd sub && dd if=../data.bin count=1 > /dev/null",
        "cd sub && dd if=../data.bin count=1 > /work/copy.bin",
        "cd sub && dd count=1 < ../data.bin | od -c",
        "sh -c 'dd count=1 < data.bin 2>/dev/null | od -c'",
        'dd if=data.bin count=1 | grep -c "it\'s"',
        "grep dd notes.txt > out.txt",
        "sh -c 'echo hi > out.txt'",
        "cd sub && echo hi > out.txt",
    ],
)
def test_a_redirect_the_workspace_check_reads_or_a_stream_is_not_a_dd_hazard(
    command: str,
) -> None:
    """標準の流れへのリダイレクトと、作業場所の確かめが読む行き先は、dd の形で確認に回さない。"""
    assert _DD not in hazard_warning(command).message


@pytest.mark.parametrize("command", ["dd " * 20_000, "echo " + "dd " * 20_000])
def test_a_long_line_of_dd_words_is_read_quickly(command: str) -> None:
    """dd の語が多い長い行も、行の長さに比べた時間で読む。"""
    # The text pattern went back over the rest of the line from each dd, about 7 s here
    start = time.perf_counter()
    assert hazard_warning(command).kind == "allow"
    assert time.perf_counter() - start < 1.0


def test_the_hazards_keep_their_order() -> None:
    """dd の形は、表で後ろにある形より先に見る。"""
    assert _DD in hazard_warning("dd if=/dev/zero of=x > /dev/sda").message
    assert "formats a device" in hazard_warning("mkfs.ext4 x; dd if=a of=b").message


@pytest.mark.parametrize(
    ("command", "kind"),
    [
        ("dd if=data.bin bs=4 count=1 status=none", "allow"),
        ("dd if=data.bin of=copy.bin", "warn"),
    ],
)
def test_danger_full_access_asks_only_for_the_dd_that_writes(
    tmp_path: Path, command: str, kind: str
) -> None:
    """danger-full-access で確認に回すのは of= のある dd だけ。"""
    assert review_command(command, PermissionMode.DANGER_FULL_ACCESS, tmp_path).kind == kind


def test_a_dd_that_reads_still_cannot_be_remembered() -> None:
    """読むだけの dd も、永続許可できないまま。"""
    command = "dd if=data.bin bs=4 count=1 | od -c"
    assert remember_blocker("bash", {"command": command}) == DESTRUCTIVE


class _CapturePrompter:
    def __init__(self) -> None:
        self.warnings: list[str | None] = []

    def decide(
        self, call: ToolUse, required: PermissionMode, warning: str | None = None
    ) -> PermissionOutcome:
        self.warnings.append(warning)
        return PermissionOutcome(decision="deny", reason="captured")


def _runtime(ws: Path, command: str) -> ConversationRuntime:
    script: list[list[AssistantEvent]] = [
        [ToolUse(id="b1", name="bash", input={"command": command}), MessageStop()],
        [TextDelta(text="done"), MessageStop()],
    ]
    return ConversationRuntime(
        session=new_session(ws, "mock-model"),
        provider=SequencedMockProvider(script),  # type: ignore[arg-type]
        tools=default_registry(),
        policy=default_policy(PermissionMode.DANGER_FULL_ACCESS),
        prompt_builder=SystemPromptBuilder(),
        store=JSONLSessionStore(),
        hooks=HookRunner(HookConfig(), ws),
        config=RuntimeConfig(),
    )


def _output(rt: ConversationRuntime) -> str:
    return next(
        block.output
        for message in rt.session.messages
        for block in message.blocks
        if isinstance(block, ToolResultBlock)
    )


@pytest.fixture
def ws(tmp_path: Path) -> Path:
    (tmp_path / "data.bin").write_bytes(b"ABCDEFGHIJKL")
    return tmp_path


@pytest.mark.posix_only
async def test_a_run_that_cannot_ask_runs_a_dd_that_reads(ws: Path) -> None:
    """確認を出せない実行でも、読むだけの dd は動く。"""
    rt = _runtime(ws, "dd if=data.bin bs=4 count=1 status=none")
    await rt.run_turn("show the first bytes")
    output = _output(rt)
    assert "ABCD" in output and NONINTERACTIVE_DENY_REASON not in output


@pytest.mark.posix_only
@pytest.mark.parametrize(
    "command",
    [
        "dd if=data.bin of=copy.bin status=none",
        "sh -c 'dd if=data.bin bs=4 count=1 status=none > copy.bin'",
        "bash <<< 'dd if=data.bin bs=4 count=1 status=none > copy.bin'",
        "mkdir sub && cp data.bin sub && cd sub && dd if=data.bin count=1 status=none > copy.bin",
        "IN='data.bin of=copy.bin'; dd if=$IN count=1 status=none",
    ],
)
async def test_a_run_that_cannot_ask_refuses_a_dd_that_writes(ws: Path, command: str) -> None:
    """確認を出せない実行では、ファイルへ書く dd は断られ、ファイルはできない。"""
    rt = _runtime(ws, command)
    await rt.run_turn("copy the file")
    assert _output(rt).startswith(NONINTERACTIVE_DENY_REASON)
    assert not list(ws.rglob("copy.bin"))


@pytest.mark.posix_only
@pytest.mark.parametrize(
    ("command", "asked"),
    [
        ("dd if=data.bin bs=4 count=1 status=none", False),
        ("dd if=data.bin of=copy.bin status=none", True),
    ],
)
async def test_the_card_is_shown_only_for_a_dd_that_writes(
    ws: Path, command: str, asked: bool
) -> None:
    """確認を出せる実行で、カードを出すのは of= のある dd だけ。"""
    prompter = _CapturePrompter()
    rt = _runtime(ws, command)
    await rt.run_turn("go", prompter=prompter)  # type: ignore[arg-type]
    if asked:
        assert len(prompter.warnings) == 1 and _DD in (prompter.warnings[0] or "")
    else:
        assert prompter.warnings == []
