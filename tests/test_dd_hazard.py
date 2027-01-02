"""The hazard check of dd: a dd that only reads to a stream runs, any other dd asks."""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from satsumaestro.config.models import HookConfig, RuntimeConfig
from satsumaestro.engine.events import AssistantEvent, MessageStop, TextDelta, ToolUse
from satsumaestro.engine.runtime import ConversationRuntime
from satsumaestro.engine.turn import NONINTERACTIVE_DENY_REASON
from satsumaestro.hooks.runner import HookRunner
from satsumaestro.prompt.builder import SystemPromptBuilder
from satsumaestro.security import bash_pipeline
from satsumaestro.security.bash_pipeline import DD_PROGRAMS, hazard_warning, review_command
from satsumaestro.security.command_words import CommandTooComplex, tokenize
from satsumaestro.security.deletion_guard import _located_commands
from satsumaestro.security.enforcer import PermissionMode
from satsumaestro.security.policy import PermissionOutcome, default_policy
from satsumaestro.security.remember_guard import DESTRUCTIVE, remember_blocker
from satsumaestro.session.models import ToolResultBlock
from satsumaestro.session.store import JSONLSessionStore, new_session
from satsumaestro.tools import default_registry
from tests.fixtures.mock_provider import SequencedMockProvider

_DD = "copies raw bytes to its target"
_ROOT = getattr(os, "geteuid", lambda: 1)() == 0


@pytest.mark.parametrize(
    "command",
    [
        "dd if=data.bin bs=4 count=1 status=none",
        "dd if=data.bin bs=1 skip=4 count=8 2>/dev/null | od -c",
        "dd if=data*.bin count=1 status=none",
        "dd if=dat?.bin bs=4 count=1",
        "dd if=d[a]ta.bin count=1",
        "dd if=*of* count=1",
        "dd",
        "dd --help",
        "dd < data.bin count=1",
        "cat data.bin | dd count=1 | od -c",
        "dd if=data.bin count=1 | hexdump -C | head",
        "dd if=data.bin count=1 2>&1 | od -c",
        "dd if=data.bin count=1 1>&2",
        "dd if=data.bin count=1 > /dev/null",
        "dd if=data.bin count=1; dd if=data.bin count=1",
        "dd if=data.bin count=1 && dd if=data.bin skip=1 count=1",
        "gdd if=data.bin count=1 | od -c",
        "dd if=data.bin \\\ncount=1 status=none",
        "dd if=data.bin count=1 \\\n| od -c",
        "dd if=data.bin count=1 # of=copy.bin",
        "dd if=data.bin count=1 | od -c\necho of=done",
        "echo of=x; dd if=data.bin count=1",
        "dd if=data.bin count=1 | grep -c proof=",
        'dd if=data.bin count=1 | grep -c "it\'s"',
        "printf '%s\\n' 'dd of=example'",
        "echo 'dd of=example'",
        "echo dd if=a of=b",
        "echo dd is a tool",
        "grep 'dd if=' notes.txt",
        "grep -c 'add if=' notes.txt",
        "grep -rn 'odd if=x' .",
        "grep -c 'add of=' notes.txt",
        "cat <<< 'dd if=a of=b'",
        "cat ddrescue.log | grep -c 'of='",
        "echo add {1..2000}",
        "c[a]t of=notes.txt",
        "man dd",
        'cat dd.log | grep "$X"',
        "head -c 12 data.bin | od -c",
        "ls {1..2000}",
        "dd --version",
        "dd if=data.bin count=1 2>&-",
        "dd if=data.bin count=1 3<&0 | od -c",
        "dd if=a count={1,2}",
        "dd if='a{b}.bin' count=1",
        "dd if=data.bin count=1 | od -c > /dev/null",
        "printf '%s\\n' -v; dd if=data.bin count=1 | od -c",
        "printf -- '-v\\n'; dd if=data.bin count=1",
        "printf -; dd if=data.bin count=1",
        "printf 'x\\n'; dd if=data.bin count=1 | od -c",
        "printf '%s\\n' ok | dd count=1 | od -c",
        "printf '%%n\\n'; dd if=data.bin count=1 | od -c",
        "printf '\\045n\\n'; dd if=data.bin count=1",
        "printf '%5.2fn\\n' 1; dd if=data.bin count=1",
        "printf '%s\\n' '%n'; dd if=data.bin count=1",
        "printf '%s\\n' '\\u0025n'; dd if=data.bin count=1",
        "printf -- '%s\\n' n; dd if=data.bin count=1",
        "printf '%s\\n' *; dd if=data.bin count=1 | od -c",
        "printf '%s\\n' [ab]; dd if=data.bin count=1 | od -c",
        "printf -- '%s\\n' ?; dd if=data.bin count=1",
    ],
)
def test_a_dd_that_only_reads_to_a_stream_is_not_a_hazard(command: str) -> None:
    """of= の無い dd と表示だけのコマンドを、ファイルへ書かずにつないだ物は確認に回さない。"""
    assert hazard_warning(command).kind == "allow"


@pytest.mark.parametrize(
    "command",
    [
        "dd count=1 <<'EOF'\nabc\nEOF",
        "dd count=1 <<EOF\nabc\nEOF",
        "dd count=1 <<-EOF\n\tabc\n\tEOF",
        "dd count=1 <<EOF",
        "dd bs=1 count=3 <<EOF | od -c\nabc\nEOF",
        "cat <<EOF | dd bs=1 count=3 | od -c\nabc\nEOF",
        "cat <<'EOF'\nabc\nEOF\ndd if=data.bin count=1 | od -c",
        "dd if=data.bin count=1 | od -c; cat <<EOF\nabc\nEOF",
    ],
)
def test_a_dd_beside_a_heredoc_is_a_hazard(command: str) -> None:
    """ヒアドキュメントのあるコマンドは、dd を読むだけと決めずに確認に回す。"""
    verdict = hazard_warning(command)
    assert verdict.kind == "warn" and _DD in verdict.message


_NOT_ASCII_DIGITS = ["\uff13", "\u00b2", "\u0661"]


@pytest.mark.parametrize("digit", _NOT_ASCII_DIGITS)
@pytest.mark.parametrize("form", ["dd if=data.bin count=1 >&{}", "dd if=data.bin count=1 2>&{}"])
def test_a_dd_sent_to_a_name_of_a_digit_outside_ascii_is_a_hazard(form: str, digit: str) -> None:
    """ASCII でない数字は番号でなくファイルの名前なので、番号の写しと読まずに確認に回す。"""
    assert digit.isdigit()
    verdict = hazard_warning(form.format(digit))
    assert verdict.kind == "warn" and _DD in verdict.message


@pytest.mark.posix_only
@pytest.mark.parametrize("digit", _NOT_ASCII_DIGITS)
def test_a_digit_outside_ascii_after_a_redirect_names_a_file_in_a_real_shell(
    digit: str, tmp_path: Path
) -> None:
    """実物のシェルでも、>& の後ろの ASCII でない数字はファイルの名前で、dd はそこへ書く。"""
    if shutil.which("dd") is None:
        pytest.skip("dd is not installed")
    (tmp_path / "data.bin").write_bytes(b"abcd")
    command = f"dd if=data.bin count=1 status=none >&{digit}"
    subprocess.run(["sh", "-c", command], cwd=tmp_path, capture_output=True, timeout=30)
    assert (tmp_path / digit).read_bytes() == b"abcd"
    assert hazard_warning(command).kind == "warn"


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
        "sudo dd if=/dev/zero of=/dev/sda",
        "env -i dd if=a of=b",
        "/bin/dd if=a of=b",
        "DD if=a of=b",
        "d[d] if=a of=b",
        "d\\d if=a of=b",
        "dd if=a {1..2000}",
        "dd if=image.bin bs=4M | sudo tee /dev/sda",
        "dd if=data.bin count=1 | tee copy.bin",
        "eval dd if=img.bin '>' /dev/sda",
        "gdd if=image.bin of=/dev/disk2",
        "sudo gdd if=image.bin of=/dev/rdisk2 bs=4M",
        "GDD if=image.bin of=/dev/sda",
        "dcfldd if=image.bin of=/dev/sda",
        "dcfldd of=/dev/sda",
        "dcfldd if=data.bin hashlog=hash.txt",
        "dc3dd if=image.bin of=/dev/sda",
        "dd if=data.bin count=1 <> copy.bin",
        "dd if=data.bin count=1 >& copy.bin",
        "dd if=data.bin count=1 'x",
        "dd if=data.bin count=1\necho 'x",
        "echo x | dd of=copy.bin",
        "dd if=data.bin count=1 | dd of=copy.bin",
        "dd 'x",
        "dd\necho 'x",
        "g[d]d if=image.bin of=/dev/sda",
        "dcf[l]dd of=/dev/sda",
    ],
)
def test_a_dd_that_writes_or_may_write_a_file_is_a_hazard(command: str) -> None:
    """of= で書く dd と、展開・xargs・ほかのプログラム・出力の行き先で書きうる dd は確認に回す。"""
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
        "dd if=data.bin count=1 > $OUT",
        "dd if=data.bin count=1 2>/dev/$D",
        "dd if=data.bin count=1 <<< $X",
        "dd count=1 <<EOF\n$(date)\nEOF",
    ],
)
def test_a_dd_with_an_expansion_is_a_hazard(command: str) -> None:
    """値に $ かバッククォートのある語とリダイレクトは、書き先になりうるので確認に回す。"""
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
        'echo \'dd -- "if"=a "of"=b\' | sh',
        "echo 'dd -- \"of\"=b' | sh",
        "cat <<'EOF' | sh\ndd if=a count=1\nEOF",
        'ssh host dd if=a "$X"',
        "ssh host dd $X",
        "busybox dd if=a $X",
        "f() { dd if=a count=1; }; f; echo 'dd if=a o\\f=b' | sh",
        "d[d] if=a count=1; echo 'dd if=a \\\nof=b' | sh",
        "echo 'd\\\nd if=a count=1' | sh",
        "echo 'dd\tif=a count=1' | sh",
        "ssh host dd `cat ops`",
        "dd --version; echo 'dd if=a \"of\"=b' | sh",
        "dd; echo 'dd if=a o\\f=b' | sh",
        "dd if=data.bin count=1; echo 'dd if=a o\\f=b' | sh",
        "echo \"d'd' if=a of=b\" | sh",
        "echo 'd\\d if=a of=b' | sh",
        "echo 'dd * of=/dev/sda' | sh",
        "echo 'dd *' | sh",
        "echo 'dd<img.bin >/dev/sda' | sh",
        "echo 'dd>/dev/sda <img.bin' | sh",
    ],
)
def test_a_dd_that_another_program_may_run_from_a_string_is_a_hazard(command: str) -> None:
    """ほかのプログラムが文として動かしうる dd は、of= が見えなくても確認に回す。"""
    verdict = hazard_warning(command)
    assert verdict.kind == "warn" and _DD in verdict.message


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
        "cat ops | x[a]rgs busybox dd",
        "cat ops | x\\args dd if=data.bin count=1 status=none",
        "cat ops | x''args dd if=data.bin count=1 status=none",
        "cat ops | xargs xargs dd",
        "cat ops | xargs xargs d[d] if=a",
        "cat ops | sudo xargs -- dd if=a",
        "sh -c 'cat ops | xargs dd if=a'",
        "f() { xargs dd if=a; }; cat ops | f",
        "xargs dd <<< 'of=copy.bin'",
        "ls | xargs grep dd",
    ],
)
def test_a_dd_that_xargs_may_give_operands_is_a_hazard(command: str) -> None:
    """xargs の横の dd は、入力から of= を受け取りうるので確認に回す。"""
    verdict = hazard_warning(command)
    assert verdict.kind == "warn" and _DD in verdict.message


@pytest.mark.parametrize(
    "command",
    [
        "f() { dd if=data.bin count=1; }; f; f",
        "alias r='dd if=data.bin count=1'; r",
        "sh <<'EOF'\ndd if=data.bin count=1\nEOF",
        "find . -name '*.bin' -exec dd if={} count=1 \\;",
        "sudo dd if=data.bin count=1",
        "env dd if=data.bin count=1",
        "/bin/dd if=data.bin count=1",
        "DD if=data.bin count=1",
        "d[d] if=data.bin count=1",
        "dd if=data.bin count=1 &",
        "(dd if=data.bin count=1)",
        "X=1 dd if=data.bin count=1",
        "dd IF=data.bin count=1",
        "dd if=data.bin count=1 | xargs echo",
        "dd count=1 < data.bin | xargs -n1 printf '%s\\n'",
        "ls | xargs wc -l; dd if=data.bin count=1 status=none",
        "dd if=data.bin count=1 | x[a]rgs echo",
        "sh -c 'dd if=data.bin count=1 >/dev/null'",
        "sh -c 'dd if=data.bin count=1 2>/dev/null | od -c'",
        "bash <<< 'dd if=data.bin count=1 2>/dev/null'",
        "cd sub && dd if=../data.bin count=1 2>/dev/null | od -c",
        "cd sub && dd count=1 < ../data.bin | od -c",
        "dd if=data.bin bs=4 count=1 | wc -c > out.txt",
        "dd if=data.bin count=1 > copy.bin",
        "dd if=data.bin count=1 | cat > /dev/sda",
        "dcfldd if=data.bin count=1",
        "dc3dd if=data.bin cnt=1",
    ],
)
def test_a_dd_that_may_not_only_read_to_a_stream_is_a_hazard(command: str) -> None:
    """読むだけと分かる形のほか（ほかのプログラム・関数・ファイルへ書く形）は確認に回す。"""
    verdict = hazard_warning(command)
    assert verdict.kind == "warn" and _DD in verdict.message


@pytest.mark.parametrize(
    "command",
    [
        "printf -v 'BASH_CMDS[head]' /usr/bin/dd; "
        "dd if=data.bin count=1 status=none | head of=copy.bin status=none",
        "printf -vBASH_CMDS[head] /bin/dd; dd if=data.bin count=1 | head of=copy.bin",
        "printf '-v' 'BASH_CMDS[head]' /bin/dd; dd if=data.bin count=1 | head of=copy.bin",
        "printf \\-v X y; dd if=data.bin count=1",
        "printf -v 'commands[head]' /bin/dd; dd if=data.bin count=1 | head of=copy.bin",
        "printf -v PATH %s ./bin; dd if=data.bin count=1 | head -c 4",
        "printf -v X y\ndd if=data.bin count=1",
        "dd if=data.bin count=1 | od -c; printf -v X y",
        "printf -x y; dd if=data.bin count=1",
    ],
)
def test_a_printf_with_an_option_beside_a_dd_is_a_hazard(command: str) -> None:
    """printf の最初の引数がオプションなら、-v で後ろの語の動かす物を替えうるので確認に回す。"""
    verdict = hazard_warning(command)
    assert verdict.kind == "warn" and _DD in verdict.message


@pytest.mark.parametrize(
    "command",
    [
        "printf '%n' PATH; dd if=data.bin count=1 status=none | head of=copy.bin status=none",
        "printf 'ab%ln' PATH; dd if=data.bin count=1",
        "printf -- '%n' PATH; dd if=data.bin count=1",
        "printf '%*n' 3 PATH; dd if=data.bin count=1",
        "printf '%%%n' PATH; dd if=data.bin count=1",
        "printf '% n' PATH; dd if=data.bin count=1",
        "printf '%-5hn' PATH; dd if=data.bin count=1",
        "printf 'x\\n%n' PATH; dd if=data.bin count=1 | od -c",
        "printf %n PATH\ndd if=data.bin count=1",
        "dd if=data.bin count=1 | od -c; printf '%n' PATH",
        "printf -- x; printf '%n' PATH; dd if=data.bin count=1",
        "printf '%.0n' PATH; dd if=data.bin count=1",
        'printf "%\'#+0n" PATH; dd if=data.bin count=1',
    ],
)
def test_a_printf_format_with_n_beside_a_dd_is_a_hazard(command: str) -> None:
    """printf の書式の %n は PATH などを書き換え、後ろの語の動かす物を替えうるので確認に回す。"""
    verdict = hazard_warning(command)
    assert verdict.kind == "warn" and _DD in verdict.message


@pytest.mark.parametrize(
    "command",
    [
        "printf '\\u0025n' PATH; dd if=data.bin count=1 status=none | head of=copy.bin status=none",
        "printf '\\U00000025n' PATH; dd if=data.bin count=1",
        "printf -- '\\u0025n' PATH; dd if=data.bin count=1",
        'printf "x\\u0025n" PATH; dd if=data.bin count=1 | od -c',
        "dd if=data.bin count=1 | od -c; printf '\\u0025n' PATH",
    ],
)
def test_a_printf_format_with_a_code_point_escape_beside_a_dd_is_a_hazard(command: str) -> None:
    """printf の書式の符号位置のエスケープは、zsh では % になり %n を作れるので確認に回す。"""
    verdict = hazard_warning(command)
    assert verdict.kind == "warn" and _DD in verdict.message


@pytest.mark.parametrize(
    "command",
    [
        "printf [%]n PATH; dd if=data.bin count=1 status=none | head of=copy.bin status=none",
        "printf [%]n PATH; dd if=data.bin count=1",
        "printf ?n PATH; dd if=data.bin count=1",
        "printf *n PATH; dd if=data.bin count=1",
        "printf * PATH; dd if=data.bin count=1",
        "printf -- [%]n PATH; dd if=data.bin count=1",
        "printf '[%]n' PATH; dd if=data.bin count=1",
        "printf [-]v PATH %s 0; dd if=data.bin count=1 | head of=copy.bin",
        "printf ?v PATH %s 0; dd if=data.bin count=1",
        "printf '%s' x; printf ?v PATH %s 0; dd if=data.bin count=1",
        "printf '[%s]\\n' x; dd if=data.bin count=1 | od -c",
        "dd if=data.bin count=1 | od -c; printf [%]n PATH",
    ],
)
def test_a_printf_glob_in_the_format_or_first_argument_beside_a_dd_is_a_hazard(
    command: str,
) -> None:
    """printf の書式か最初の引数のグロブは -v や %n の名前のファイルになりうるので確認に回す。"""
    verdict = hazard_warning(command)
    assert verdict.kind == "warn" and _DD in verdict.message


_HEAD_RUNS_DD = {
    "bash": ["bash", "--posix", "-c", "printf -v 'BASH_CMDS[head]' {dd}; {rest}"],
    "zsh": ["zsh", "-c", "emulate sh; printf -v 'commands[head]' {dd}; {rest}"],
}


@pytest.mark.posix_only
@pytest.mark.parametrize("shell", sorted(_HEAD_RUNS_DD))
def test_a_printf_v_makes_a_later_head_run_dd_in_a_real_shell(shell: str, tmp_path: Path) -> None:
    """実物のシェルでも、printf -v で head の動かすプログラムを dd に替えると of= で書く。"""
    dd = shutil.which("dd")
    if shutil.which(shell) is None or dd is None:
        pytest.skip(f"{shell} or dd is not installed")
    if shell == "bash":
        major = subprocess.run(
            ["bash", "-c", "echo ${BASH_VERSINFO[0]}"], capture_output=True, text=True, timeout=30
        ).stdout.strip()
        if not major.isdigit() or int(major) < 4:
            pytest.skip("BASH_CMDS needs bash 4 or later")
    rest = "dd if=data.bin count=1 status=none | head of=copy.bin status=none"
    argv = [
        *_HEAD_RUNS_DD[shell][:-1],
        _HEAD_RUNS_DD[shell][-1].format(dd=shlex.quote(dd), rest=rest),
    ]
    (tmp_path / "data.bin").write_bytes(b"abcd")
    subprocess.run(argv, cwd=tmp_path, capture_output=True, timeout=30)
    assert (tmp_path / "copy.bin").read_bytes() == b"abcd"
    command = argv[-1].removeprefix("emulate sh; ")
    verdict = hazard_warning(command)
    assert verdict.kind == "warn" and _DD in verdict.message


_PATH_RUNS_DD = {
    "sh": ["sh", "-c", "{rest}"],
    "bash": ["bash", "--posix", "-c", "{rest}"],
    "zsh": ["zsh", "-c", "emulate sh; {rest}"],
}


@pytest.mark.posix_only
@pytest.mark.parametrize("shell", sorted(_PATH_RUNS_DD))
def test_a_printf_n_makes_a_later_head_run_dd_in_a_real_shell(shell: str, tmp_path: Path) -> None:
    """実物のシェルでも、printf の %n で PATH を替え head に作業場所の dd を動かすと of= で書く。"""
    dd = shutil.which("dd")
    if shutil.which(shell) is None or dd is None:
        pytest.skip(f"{shell} or dd is not installed")
    *head, template = _PATH_RUNS_DD[shell]
    probe = [*head, template.format(rest="printf '%n' X; echo \"$X\"")]
    if subprocess.run(probe, capture_output=True, text=True, timeout=30).stdout.strip() != "0":
        pytest.skip(f"printf of {shell} does not take %n")
    (tmp_path / "0").mkdir()
    for name in ("dd", "head"):
        (tmp_path / "0" / name).symlink_to(dd)
    (tmp_path / "data.bin").write_bytes(b"abcd")
    rest = "printf '%n' PATH; dd if=data.bin count=1 status=none | head of=copy.bin status=none"
    argv = [*head, template.format(rest=rest)]
    subprocess.run(argv, cwd=tmp_path, capture_output=True, timeout=30)
    assert (tmp_path / "copy.bin").read_bytes() == b"abcd"
    verdict = hazard_warning(rest)
    assert verdict.kind == "warn" and _DD in verdict.message


@pytest.mark.posix_only
@pytest.mark.parametrize("escape", ["\\u0025n", "\\U00000025n"])
def test_a_printf_code_point_escape_makes_a_later_head_run_dd_in_zsh(
    escape: str, tmp_path: Path
) -> None:
    """実物の zsh は書式の符号位置のエスケープを % と読み、%n と同じに PATH を替えて書く。"""
    dd = shutil.which("dd")
    if shutil.which("zsh") is None or dd is None:
        pytest.skip("zsh or dd is not installed")
    probe = ["zsh", "-c", f"emulate sh; printf '{escape}' X; echo \"$X\""]
    if subprocess.run(probe, capture_output=True, text=True, timeout=30).stdout.strip() != "0":
        pytest.skip("printf of zsh does not read the escape as a percent sign")
    (tmp_path / "0").mkdir()
    for name in ("dd", "head"):
        (tmp_path / "0" / name).symlink_to(dd)
    (tmp_path / "data.bin").write_bytes(b"abcd")
    rest = (
        f"printf '{escape}' PATH; dd if=data.bin count=1 status=none | head of=copy.bin status=none"
    )
    argv = ["zsh", "-c", f"emulate sh; {rest}"]
    subprocess.run(argv, cwd=tmp_path, capture_output=True, timeout=30)
    assert (tmp_path / "copy.bin").read_bytes() == b"abcd"
    verdict = hazard_warning(rest)
    assert verdict.kind == "warn" and _DD in verdict.message


_GLOB_SETS_PATH = {
    "%n": ("[%]n PATH", "printf '%n' X; echo \"$X\""),
    "-v": ("[-]v PATH %s 0", 'printf -v X %s 0; echo "$X"'),
}


@pytest.mark.posix_only
@pytest.mark.parametrize("name", sorted(_GLOB_SETS_PATH))
@pytest.mark.parametrize("shell", sorted(_PATH_RUNS_DD))
def test_a_printf_glob_makes_a_later_head_run_dd_in_a_real_shell(
    shell: str, name: str, tmp_path: Path
) -> None:
    """実物のシェルでも、printf のグロブが %n か -v の名前のファイルになると PATH を替えて書く。"""
    dd = shutil.which("dd")
    if shutil.which(shell) is None or dd is None:
        pytest.skip(f"{shell} or dd is not installed")
    *head, template = _PATH_RUNS_DD[shell]
    words, check = _GLOB_SETS_PATH[name]
    probe = [*head, template.format(rest=check)]
    if subprocess.run(probe, capture_output=True, text=True, timeout=30).stdout.strip() != "0":
        pytest.skip(f"printf of {shell} does not take {name}")
    (tmp_path / "0").mkdir()
    for program in ("dd", "head"):
        (tmp_path / "0" / program).symlink_to(dd)
    (tmp_path / "data.bin").write_bytes(b"abcd")
    (tmp_path / name).touch()
    rest = f"printf {words}; dd if=data.bin count=1 status=none | head of=copy.bin status=none"
    argv = [*head, template.format(rest=rest)]
    subprocess.run(argv, cwd=tmp_path, capture_output=True, timeout=30)
    assert (tmp_path / "copy.bin").read_bytes() == b"abcd"
    verdict = hazard_warning(rest)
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
        "grep dd notes.txt > out.txt",
        "sh -c 'echo hi > out.txt'",
        "cd sub && echo hi > out.txt",
        "ls dd/ > list.txt",
        "cat <<EOF\nabc\nEOF",
        "cat <<'EOF' > notes.md\nadd the odd rows\nEOF",
        "cat <<'EOF'\nuse dd to copy\nEOF",
    ],
)
def test_a_redirect_beside_no_dd_is_not_a_dd_hazard(command: str) -> None:
    """dd を動かさないコマンドのリダイレクトは、dd の形で確認に回さない。"""
    assert _DD not in hazard_warning(command).message


@pytest.mark.parametrize(
    "command",
    [
        "command -v dd >/dev/null",
        "command -v dd >/dev/null && echo found",
        "command -V dd || echo missing",
        "command -V dd >/dev/null",
        "if command -v dd >/dev/null; then echo found; else echo missing; fi",
        "! command -v dd > /dev/null",
        "cd sub && command -v dd >/dev/null",
        "hash dd 2>/dev/null",
        "type dd >/dev/null 2>&1",
        "which dd > /dev/null",
        "echo dd > out.txt",
        "echo $? dd > out.txt",
        'grep -c dd "$FILE"',
        'grep -c dd "${FILE}" > count.txt',
        "printf '%s\\n' \"$X\" 'dd of=example'",
        "cd sub && grep 'dd if=' notes.txt",
        "grep 'dd if=' notes.txt > hits.txt",
        "ls 'dd if='",
        "type dd if=data.bin",
        "echo 'dd if=a of=b' > script.sh",
        "echo dd if=a of=b > script.sh",
        "cat <<< 'dd if=a of=b' > script.sh",
        "echo 'dd if=a of=b' | cat > script.sh",
        "echo 'dd if=a of=b' >& 2",
        "if echo 'dd if=a of=b'; then echo x; fi",
        "! echo 'dd if=a of=b'",
        "echo 'udd if=a of=b'",
    ],
)
def test_a_line_of_programs_that_run_nothing_is_not_a_dd_hazard(command: str) -> None:
    """表示・名前の照会・cd だけの行は、dd の呼び出しの形の文字があっても確認に回さない。"""
    assert hazard_warning(command).kind == "allow"


@pytest.mark.parametrize(
    "command",
    [
        "PATH=/tmp/x ls 'dd if=a of=b'",
        "./ls 'dd if=a of=b'",
        "command rg 'dd if=' src/",
        "hash -p /bin/sh cat; cat -c 'dd if=a of=b'",
        "for f in a b; do echo 'dd if=a of=b'; done",
        "echo \"$(sh -c 'dd if=a of=b')\"",
        "echo `sh -c 'dd if=a of=b'`",
        "echo ${X:-y} 'dd if=a of=b'",
        "echo 'dd if=a of=b' > ${X:-out.txt}",
        "echo 'dd --flag of=b' | sh",
        "printf 'dd\\tif=a\\tof=b\\n' | sh",
        "echo 'dd if=a of=b' > >(sh)",
        "cat <<EOF\ndd if=a of=b\nEOF",
        "echo 'dd if=a of=b' > s.sh; sh s.sh",
        "echo 'dd if=a of=b' > s.sh; . s.sh",
        "echo 'dd if=a of=b' > s.sh; chmod +x s.sh",
        "printf -v X '%s' 'dd if=a of=b'",
        "printf '%n' X 'dd if=a of=b'",
        "rg 'dd if=' src/",
        "git commit -m 'add if= parsing'",
        "ls 'dd if=a of=b' | xargs -I{} sh -c {}",
    ],
)
def test_a_dd_call_beside_a_program_that_may_run_it_is_a_hazard(command: str) -> None:
    """渡された文字列を動かしうるプログラムが 1 つでもある行は、dd の呼び出しの形で確認に回す。"""
    verdict = hazard_warning(command)
    assert verdict.kind == "warn" and _DD in verdict.message


@pytest.mark.parametrize(
    "command",
    [
        "udd if=image.bin of=copy.bin",
        "udd of=copy.bin if=image.bin",
        "uu-dd if=a of=b",
        "sdd if=a of=b",
        "UDD if=a of=b",
        "udd  \tif=a of=b",
        "sudo udd if=a of=b",
        "ssh host udd if=a of=b",
        "echo 'udd if=a of=b' | sh",
        "add if=a",
        "odd if=x",
        "rg 'odd if=x' src/",
    ],
)
def test_a_name_that_ends_in_dd_before_if_or_of_is_a_hazard(command: str) -> None:
    """dd で終わる名前の後に if= か of= が続く形は、別の名前の dd かもしれないので確認に回す。"""
    verdict = hazard_warning(command)
    assert verdict.kind == "warn" and _DD in verdict.message


@pytest.mark.parametrize("command", ["udd --version", "ls udd", "add IF=a", "echo add if"])
def test_a_name_that_ends_in_dd_without_if_or_of_is_not_a_hazard(command: str) -> None:
    """dd で終わる名前でも、if= か of= が続かなければ確認に回さない。"""
    assert hazard_warning(command).kind == "allow"


@pytest.mark.parametrize(
    "command",
    [
        "rg '<dd>' src/",
        "rg '</dd>' src/",
        "rg '<dd class=\"term\">' src/",
        "sed -n '/<dd>/,/<\\/dd>/p' page.html",
        "rg 'dd = ' src/",
        "python3 -c 'dd = {}'",
    ],
)
def test_a_dd_word_in_a_tag_or_before_a_lone_equals_sign_is_not_a_hazard(command: str) -> None:
    """タグの名前の dd と、= の前に名前の無い dd の語は、dd の呼び出しの形と見ない。"""
    assert hazard_warning(command).kind == "allow"


@pytest.mark.parametrize(
    "command",
    [
        "echo '<dd if=a of=b>' | sh",
        "echo 'x <dd if=a of=b' | sh",
        "cat <<<dd\\ if=a\\ of=b | sh",
        "echo 'x <<dd >out' | sh",
    ],
)
def test_a_dd_call_after_an_angle_bracket_is_a_hazard(command: str) -> None:
    """< の後の dd でも、if= か of= が続くか、< が 2 つ以上なら、dd の呼び出しの形と見る。"""
    verdict = hazard_warning(command)
    assert verdict.kind == "warn" and _DD in verdict.message


@pytest.mark.parametrize(
    ("command", "kind"),
    [
        ("d'd' if=a {1..2000}", "warn"),
        ("echo x {1..2000}; d\\d count=1", "warn"),
        ("udd if=a {1..2000}", "warn"),
        ("echo 'add if=x' {1..2000}", "warn"),
        ("echo add {1..2000}", "allow"),
    ],
)
def test_a_command_too_complex_to_read_asks_when_it_holds_a_dd_word(
    command: str, kind: str
) -> None:
    """読めないほど大きいコマンドは、引用を外して dd の語があれば確認に回す。"""
    with pytest.raises(CommandTooComplex):
        tokenize(command)
        list(_located_commands(command, Path("/")))
    assert hazard_warning(command).kind == kind


_AFTER_A_CD = [
    ("ls", "allow"),
    ("grep -c total notes.txt", "allow"),
    ("echo add if", "allow"),
    ("dd if=data.bin of=copy.bin count=1", "warn"),
    ("dd < data.bin > copy.bin", "warn"),
    ("dd if=data.bin count=1 status=none | od -c", "warn"),
    ("echo 'dd if=a of=b'", "warn"),
    ("d'd' < data.bin", "warn"),
    ("udd if=image.bin of=copy.bin", "warn"),
    ("cat names.txt | xargs dd", "warn"),
]


@pytest.mark.parametrize(("rest", "kind"), _AFTER_A_CD)
def test_a_directory_the_reader_may_not_look_into_asks_when_the_command_holds_a_dd_word(
    monkeypatch: pytest.MonkeyPatch, rest: str, kind: str
) -> None:
    """cd の行き先を調べられないコマンドは例外にせず、引用を外して dd の語があれば確認に回す。"""

    def refuse(command: str, workspace: Path) -> Iterator[tuple[object, ...]]:
        raise PermissionError(13, "Permission denied", "/closed/sub")

    monkeypatch.setattr(bash_pipeline, "_located_commands", refuse)
    command = f"cd closed/sub; {rest}"
    assert hazard_warning(command).kind == kind
    assert review_command(command, PermissionMode.DANGER_FULL_ACCESS, Path("/")).kind == kind


def _skip_unless_the_reader_fails(command: str) -> None:
    """共有の読み手がこのコマンドで OS のエラーを出さない環境では、試験を飛ばす。"""
    try:
        list(_located_commands(command, Path("/")))
    except OSError:
        return
    pytest.skip("the reader looks at this directory without an error here")


@pytest.fixture
def closed(tmp_path: Path) -> Iterator[Path]:
    """中を見られないフォルダ（試験の後で権限を戻す）。"""
    folder = tmp_path / "closed"
    folder.mkdir()
    folder.chmod(0o000)
    try:
        yield folder
    finally:
        folder.chmod(0o700)


@pytest.mark.posix_only
@pytest.mark.skipif(_ROOT, reason="root は権限を見ずに入る")
@pytest.mark.parametrize(("rest", "kind"), _AFTER_A_CD)
def test_a_cd_under_a_closed_directory_does_not_break_the_check(
    closed: Path, rest: str, kind: str
) -> None:
    """中を見られないフォルダの下への cd があっても、検査は例外を出さずに答える。"""
    command = f"cd {closed}/sub; {rest}"
    _skip_unless_the_reader_fails(command)
    assert hazard_warning(command).kind == kind
    blocked = remember_blocker("bash", {"command": command})
    assert blocked == (DESTRUCTIVE if kind == "warn" else None)


@pytest.mark.posix_only
@pytest.mark.parametrize(("rest", "kind"), _AFTER_A_CD)
def test_a_cd_to_a_name_too_long_for_the_file_system_does_not_break_the_check(
    rest: str, kind: str
) -> None:
    """ファイルシステムが受けない長さの名前への cd があっても、検査は例外を出さずに答える。"""
    command = f"cd /{'a' * 300}; {rest}"
    _skip_unless_the_reader_fails(command)
    assert hazard_warning(command).kind == kind
    blocked = remember_blocker("bash", {"command": command})
    assert blocked == (DESTRUCTIVE if kind == "warn" else None)


@pytest.mark.parametrize(
    ("command", "kind"),
    [
        ("dd " * 20_000, "warn"),
        ("echo " + "dd " * 20_000, "allow"),
        ("dd -x " * 10_000, "warn"),
        ("dd" + " -/dd" * 10_000, "warn"),
        ("echo dd" + " -/dd" * 10_000, "allow"),
    ],
)
def test_a_long_line_of_dd_words_is_read_quickly(command: str, kind: str) -> None:
    """dd の語が多い長い行も、行の長さに比べた時間で読む。"""
    start = time.perf_counter()
    assert hazard_warning(command).kind == kind
    assert time.perf_counter() - start < 1.0


def test_the_hazards_keep_their_order() -> None:
    """dd の形は、表で後ろにある形より先に見る。"""
    assert _DD in hazard_warning("dd if=/dev/zero of=x > /dev/sda").message
    assert "formats a device" in hazard_warning("mkfs.ext4 x; dd if=a of=b").message


@pytest.mark.parametrize(
    ("command", "kind"),
    [
        ("dd if=data.bin bs=4 count=1 status=none", "allow"),
        ("printf '%s\\n' 'dd of=example'", "allow"),
        ("dd if=data.bin of=copy.bin", "warn"),
        ("gdd if=data.bin of=copy.bin", "warn"),
        ("dd if=data.bin count=1 | sudo tee copy.bin", "warn"),
        ("command -v dd >/dev/null", "allow"),
        ("udd if=image.bin of=copy.bin", "warn"),
    ],
)
def test_danger_full_access_asks_only_for_the_dd_that_may_write(
    tmp_path: Path, command: str, kind: str
) -> None:
    """danger-full-access で確認に回すのは、読むだけと分からない dd だけ。"""
    assert review_command(command, PermissionMode.DANGER_FULL_ACCESS, tmp_path).kind == kind


@pytest.mark.parametrize("program", sorted(DD_PROGRAMS))
def test_read_only_stops_every_dd_program(program: str, tmp_path: Path) -> None:
    """read-only は、dd の仲間（gdd・dcfldd・dc3dd）も dd と同じに止める。"""
    command = f"{program} if=data.bin count=1"
    assert review_command(command, PermissionMode.READ_ONLY, tmp_path).kind == "block"


@pytest.mark.parametrize(
    "command",
    [
        "dd if=data.bin bs=4 count=1 | od -c",
        "gdd if=data.bin bs=4 count=1 | od -c",
        "gdd --version",
        "dcfldd --version",
        "dc3dd --version",
        "env gdd if=data.bin count=1",
    ],
)
def test_a_dd_that_reads_still_cannot_be_remembered(command: str) -> None:
    """読むだけの dd も、その仲間（gdd・dcfldd・dc3dd）も、永続許可できないまま。"""
    assert remember_blocker("bash", {"command": command}) == DESTRUCTIVE


@pytest.mark.parametrize("command", ["ls gdd", "echo dcfldd", "ls udd", "echo add if"])
def test_a_word_that_is_no_dd_program_can_be_remembered(command: str) -> None:
    """dd の仲間でない語は、永続許可を止めない。"""
    assert remember_blocker("bash", {"command": command}) is None


@pytest.mark.parametrize("command", ["add if=a", "odd if=x", "udd if=image.bin of=copy.bin"])
def test_a_name_that_ends_in_dd_before_if_or_of_cannot_be_remembered(command: str) -> None:
    """dd で終わる名前に if= か of= が続くコマンドは、永続許可しない。"""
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
    """確認を出せる実行で、カードを出すのは読むだけと分からない dd だけ。"""
    prompter = _CapturePrompter()
    rt = _runtime(ws, command)
    await rt.run_turn("go", prompter=prompter)  # type: ignore[arg-type]
    if asked:
        assert len(prompter.warnings) == 1 and _DD in (prompter.warnings[0] or "")
    else:
        assert prompter.warnings == []
