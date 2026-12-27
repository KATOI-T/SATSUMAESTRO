"""自動許可は cd の後の場所を、bash と同じに（.. を場所の名前の上で畳んで）読む。"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from satsumaestro.config.models import HookConfig, RuntimeConfig, SandboxConfig
from satsumaestro.engine.events import MessageStop, ToolUse
from satsumaestro.engine.runtime import ConversationRuntime
from satsumaestro.hooks.runner import HookRunner
from satsumaestro.prompt.builder import SystemPromptBuilder
from satsumaestro.security.auto_allow import (
    _DEFAULT_SECRET_PATTERNS,
    AutoAllowVerdict,
    SecretMatcher,
    evaluate_auto_allow,
)
from satsumaestro.security.enforcer import PermissionMode
from satsumaestro.security.jail import WorkspaceJail
from satsumaestro.security.policy import PermissionOutcome, default_policy
from satsumaestro.session.store import JSONLSessionStore, new_session
from satsumaestro.tools import default_registry
from satsumaestro.util.errors import MaxIterationsError
from tests.fixtures.mock_provider import MockProvider

BASH = shutil.which("bash")
# bash の着いた場所と比べる。Git Bash は場所を /c/... の形で返すので、Windows では回さない
pytestmark = [
    pytest.mark.posix_only,
    pytest.mark.skipif(BASH is None, reason="bash で確かめる"),
]
_ROOT = getattr(os, "geteuid", lambda: 1)() == 0


@pytest.fixture(autouse=True)
def _no_cdpath(monkeypatch: pytest.MonkeyPatch) -> None:
    """利用者が CDPATH を出していても、判定と bash を CDPATH なしで比べる。"""
    monkeypatch.delenv("CDPATH", raising=False)


@pytest.fixture
def ws(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """作業場所 ``top/ws``。``l`` は中の深いディレクトリ ``a/b/c`` へのリンク。"""
    monkeypatch.delenv("PWD", raising=False)
    top = tmp_path.resolve()
    root = top / "ws"
    (root / "a" / "b" / "c" / "sub").mkdir(parents=True)
    (root / "sub").mkdir()
    (root / "a" / "y.txt").write_text("y\n")
    (root / "a" / "b" / "x.txt").write_text("x\n")
    (root / "a" / "b" / "c" / "f.txt").write_text("f\n")
    (root / "a" / "b" / "c" / "sub" / "f.txt").write_text("f\n")
    os.symlink(root / "a" / "b" / "c", root / "l")
    (top / "outside.txt").write_text("OUTSIDE\n")
    return root


def _verdict(root: Path, command: str, env: dict[str, str] | None = None) -> AutoAllowVerdict:
    return evaluate_auto_allow(
        command,
        jail=WorkspaceJail(root),
        secrets=SecretMatcher(_DEFAULT_SECRET_PATTERNS),
        env=env,
    )


def _bash_place(chain: str, root: Path, pwd: Path | None = None) -> Path:
    """``chain`` の後に bash がいる場所（cd が失敗したら、その前の場所）。"""
    env = {k: v for k, v in os.environ.items() if k not in ("PWD", "CDPATH")}
    if pwd is not None:
        env["PWD"] = str(pwd)
    done = subprocess.run(
        [str(BASH), "-c", f"{chain}; pwd -P"], cwd=root, env=env, capture_output=True, text=True
    )
    return Path(done.stdout.strip().splitlines()[-1])


@pytest.mark.parametrize(
    "chain",
    [
        "cd l && cd ../..",
        "cd l/../..",
        "cd l; cd ../..",
        "cd l && cd sub && cd ../../..",
        "cd l && cd ../../ws/..",
        "cd -P -L l && cd ../..",
    ],
)
def test_a_cd_that_climbs_out_of_a_link_asks(ws: Path, chain: str) -> None:
    # bash は l/.. を l のある場所と読み、作業場所の外へ出る。リンクの先から辿ると中に見えていた
    assert not _bash_place(chain, ws).is_relative_to(ws)
    v = _verdict(ws, f"{chain} && cat outside.txt")
    assert v.kind == "reject" and v.reason.startswith("cd: cd through a link:")


def test_paths_of_an_earlier_command_do_not_hide_the_link(ws: Path) -> None:
    # 前のコマンドがパスを取っても、場所の名前は次の cd まで保つ
    chain = "cat a/y.txt; cd l && cd ../.."
    assert not _bash_place(chain, ws).is_relative_to(ws)
    v = _verdict(ws, f"{chain} && cat outside.txt")
    assert v.kind == "reject" and v.reason.startswith("cd: cd through a link:")


def test_a_cd_that_bash_does_not_make_asks(ws: Path) -> None:
    # bash は .. の前の名前がディレクトリでないと移らない。後ろのコマンドは元の場所で動く
    assert _bash_place("cd nothing/../sub", ws) == ws
    v = _verdict(ws, "cd nothing/../sub; cat ../outside.txt")
    assert v.kind == "reject" and v.reason == "cd: cd through a link: nothing/../sub"


@pytest.mark.parametrize(
    "target", ["nothing/../sub", "nothing/../../ws/sub", "{ws}/nothing/../sub", "a.txt/../sub"]
)
@pytest.mark.parametrize("flags", ["-P", "-L -P"])
def test_a_physical_cd_that_bash_does_not_make_asks(ws: Path, flags: str, target: str) -> None:
    # -P では OS が書いたパスを辿るので、.. の前の名前が無いかディレクトリでなければ移らない
    (ws / "a.txt").write_text("a\n")
    target = target.format(ws=ws)
    chain = f"cd {flags} {target}"
    assert _bash_place(chain, ws) == ws
    v = _verdict(ws, f"{chain}; cat ../outside.txt")
    assert v.kind == "reject" and v.reason == f"cd: cd target cannot be entered: {target}"


@pytest.mark.skipif(_ROOT, reason="root は権限を見ずに入る")
def test_a_directory_that_cannot_be_entered_asks(ws: Path) -> None:
    closed = ws / "closed"
    closed.mkdir(mode=0o600)
    try:
        assert _bash_place("cd closed", ws) == ws
        v = _verdict(ws, "cd closed; cat ../outside.txt")
        assert v.kind == "reject" and v.reason == "cd: cd target cannot be entered: closed"
    finally:
        closed.chmod(0o700)


@pytest.mark.skipif(_ROOT, reason="root は権限を見ずに入る")
def test_a_physical_cd_through_a_directory_that_cannot_be_entered_asks(ws: Path) -> None:
    # -P の closed/.. は closed の中を通るので、入れなければ移らない
    closed = ws / "closed"
    closed.mkdir(mode=0o600)
    try:
        assert _bash_place("cd -P closed/..", ws) == ws
        v = _verdict(ws, "cd -P closed/..; cat ../outside.txt")
        assert v.kind == "reject" and v.reason == "cd: cd target cannot be entered: closed/.."
    finally:
        closed.chmod(0o700)


@pytest.mark.skipif(_ROOT, reason="root は権限を見ずに入る")
@pytest.mark.parametrize(
    ("chain", "place", "reason"),
    [
        ("cd closed/sub/../..", ".", "cd through a link: closed/sub/../.."),
        ("cd closed/sub", ".", "cd target is not a directory: closed/sub"),
        ("cd sub; cd ../closed/sub/../../sub", "sub", "cd through a link: ../closed/sub/../../sub"),
    ],
)
def test_a_cd_under_a_directory_that_cannot_be_entered_asks(
    ws: Path, chain: str, place: str, reason: str
) -> None:
    # 入れないディレクトリの下の名前は調べられない。例外にせず、確認に回す
    closed = ws / "closed"
    (closed / "sub").mkdir(parents=True)
    closed.chmod(0o600)
    try:
        assert _bash_place(chain, ws) == (ws / place).resolve()
        v = _verdict(ws, f"{chain}; cat a/y.txt")
        assert v.kind == "reject" and v.reason == f"cd: {reason}"
    finally:
        closed.chmod(0o700)


@pytest.mark.parametrize(
    "chain", ["cd l -P && cd ../..", "cd l -P; cd ../..", "cd l -L -P && cd ../.."]
)
def test_an_option_after_the_directory_asks(ws: Path, chain: str) -> None:
    # シェルは行き先の後ろの -P を読まない。古い bash は捨てて名前の上で移り、新しい bash は
    # cd を失敗させる。どちらも、-P で移ったと読んだ場所（a）には着かない
    assert _bash_place(chain, ws) != ws / "a"
    v = _verdict(ws, f"{chain} && cat y.txt")
    assert v.kind == "reject" and v.reason == "cd: cd requires exactly one directory"


def test_an_option_after_the_directory_does_not_move_the_check(ws: Path) -> None:
    # 新しい bash は余分な引数で cd を失敗させ、後ろのコマンドは元の場所から ../.. を辿る
    v = _verdict(ws, "cd a/b -L; cat ../../a/y.txt")
    assert v.kind == "reject" and v.reason == "cd: cd requires exactly one directory"


def test_an_option_alone_is_not_a_directory(ws: Path) -> None:
    # cd -P は行き先なしの cd（ホームへ移る）。同じ名前のディレクトリがあっても、行き先に読まない
    (ws / "-P").mkdir()
    (ws / "-P" / "f.txt").write_text("f\n")
    assert _bash_place("cd -P", ws) != ws / "-P"
    v = _verdict(ws, "cd -P && cat f.txt")
    assert v.kind == "reject" and v.reason == "cd: cd requires exactly one directory"


def test_the_name_from_pwd_is_followed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # PWD が作業場所をリンクの名前で呼んでいれば、bash はその名前から .. を畳む
    top = tmp_path.resolve()
    root = top / "deep" / "x" / "ws"
    (root / "sub").mkdir(parents=True)
    (root / "sub" / "f.txt").write_text("in\n")
    (top / "x" / "ws" / "sub").mkdir(parents=True)
    (top / "x" / "ws" / "sub" / "f.txt").write_text("OUTSIDE\n")
    os.symlink(top / "deep" / "x", top / "lnk")
    named = top / "lnk" / "ws"
    chain = "cd ../../x/ws/sub"
    assert _bash_place(chain, root, pwd=named) == top / "x" / "ws" / "sub"
    monkeypatch.setenv("PWD", str(named))
    v = _verdict(root, f"{chain} && cat f.txt")
    assert v.kind == "reject" and v.reason == f"cd: cd through a link: {chain[3:]}"
    # PWD が無ければ、bash も場所そのものから辿る
    assert _bash_place(chain, root) == root / "sub"
    monkeypatch.delenv("PWD")
    assert _verdict(root, f"{chain} && cat f.txt").kind == "allow"


@pytest.mark.parametrize(
    ("chain", "read"),
    [
        ("cd l", "f.txt"),
        ("cd l", "../x.txt"),
        ("cd l/sub && cd ..", "f.txt"),
        ("cd l && cd sub && cd ..", "f.txt"),
        ("cd -P l && cd ../..", "y.txt"),
        ("cd -L -P l && cd ../..", "y.txt"),
        ("cd -P l/..", "x.txt"),
        ("cd -P l/../..", "y.txt"),
        ("cd a/b && cd ..", "y.txt"),
        ("cd sub && cd ../a", "y.txt"),
    ],
)
def test_a_cd_that_lands_where_the_check_reads_runs_without_asking(
    ws: Path, chain: str, read: str
) -> None:
    place = _bash_place(chain, ws)
    assert place.is_relative_to(ws) and (place / read).is_file()
    assert _verdict(ws, f"{chain} && cat {read}").kind == "allow"


def _named_workspace(tmp_path: Path) -> tuple[Path, Path]:
    """作業場所 ``g/x/ws`` と、別の木の ``g2/y/z`` からそこを指すリンクの名前。"""
    top = tmp_path.resolve()
    root = top / "g" / "x" / "ws"
    (root / "sub").mkdir(parents=True)
    (root / "sub" / "f.txt").write_text("in\n")
    (top / "g2" / "x" / "ws" / "sub").mkdir(parents=True)
    (top / "g2" / "x" / "ws" / "sub" / "f.txt").write_text("OUTSIDE\n")
    (top / "g2" / "y").mkdir()
    os.symlink(root, top / "g2" / "y" / "z")
    return root, top / "g2" / "y" / "z"


_CLIMB = "cd ../../x/ws/sub"


def test_the_start_name_comes_from_the_environment_the_child_gets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # bash の子が使うのは渡した環境の PWD で、プロセスの PWD ではない
    root, named = _named_workspace(tmp_path)
    monkeypatch.delenv("PWD", raising=False)
    assert _bash_place(_CLIMB, root, pwd=named) == named.parent.parent / "x" / "ws" / "sub"
    v = _verdict(root, f"{_CLIMB} && cat f.txt", {"PWD": str(named)})
    assert v.kind == "reject" and v.reason == f"cd: cd through a link: {_CLIMB[3:]}"
    monkeypatch.setenv("PWD", str(named))
    assert _bash_place(_CLIMB, root) == root / "sub"
    assert _verdict(root, f"{_CLIMB} && cat f.txt", {}).kind == "allow"


def test_cdpath_is_read_from_the_environment_the_child_gets(
    ws: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    v = _verdict(ws, "cd sub && ls", {"CDPATH": str(ws / "a")})
    assert v.kind == "reject" and v.reason == "cd: CDPATH is set"
    monkeypatch.setenv("CDPATH", str(ws / "a"))
    assert _verdict(ws, "cd sub && ls", {}).kind == "allow"
    assert _verdict(ws, "cd sub && ls").reason == "cd: CDPATH is set"


class _CountingPrompter:
    def __init__(self) -> None:
        self.calls = 0

    def decide(self, *_: object, **__: object) -> PermissionOutcome:
        self.calls += 1
        return PermissionOutcome(decision="deny", reason="counted")


async def _cards(
    root: Path, command: str, env: dict[str, str] | None, sandbox: SandboxConfig | None = None
) -> int:
    """``env`` を持つ実行で ``command`` を出したとき、確認のカードが開いた数。"""
    rt = ConversationRuntime(
        session=new_session(root, "mock-model"),
        provider=MockProvider(  # type: ignore[arg-type]
            [ToolUse(id="b1", name="bash", input={"command": command}), MessageStop()]
        ),
        tools=default_registry(),
        policy=default_policy(PermissionMode.WORKSPACE_WRITE),
        prompt_builder=SystemPromptBuilder(),
        store=JSONLSessionStore(),
        hooks=HookRunner(HookConfig(), root),
        config=RuntimeConfig(max_iterations=1, sandbox=sandbox or SandboxConfig()),
        env=env,
    )
    prompter = _CountingPrompter()
    with pytest.raises(MaxIterationsError):
        await rt.run_turn("go", prompter=prompter)  # type: ignore[arg-type]
    return prompter.calls


async def test_the_runtime_checks_with_the_environment_it_gives_bash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 作業場所のパスを書くと ../ の一般の注意が出ないので、自動許可の判定だけで決まる
    root, named = _named_workspace(tmp_path)
    monkeypatch.delenv("PWD", raising=False)
    env = dict(os.environ)
    command = f"{_CLIMB} && cat f.txt {root}/sub/f.txt"
    assert await _cards(root, command, {**env, "PWD": str(named)}) == 1
    assert await _cards(root, command, env) == 0


@pytest.mark.parametrize(
    "sandbox", [SandboxConfig(env_strip=["PWD"]), SandboxConfig(env_mode="allow-list")]
)
async def test_the_runtime_names_the_place_as_the_bash_it_starts_does(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sandbox: SandboxConfig
) -> None:
    root, named = _named_workspace(tmp_path)
    monkeypatch.delenv("PWD", raising=False)
    env = {**os.environ, "PWD": str(named)}
    command = f"{_CLIMB} && cat f.txt {root}/sub/f.txt"
    # A bash that is handed no PWD starts at the place under its own name, as _bash_place shows
    assert _bash_place(_CLIMB, root) == root / "sub"
    assert await _cards(root, command, env, sandbox) == 0
    kept = sandbox.model_copy(update={"env_keep": ["PWD"]})
    assert await _cards(root, command, env, kept) == 1


@pytest.mark.parametrize(
    "sandbox", [SandboxConfig(env_strip=["CDPATH"]), SandboxConfig(env_mode="allow-list")]
)
async def test_the_runtime_reads_the_cdpath_it_gives_bash(ws: Path, sandbox: SandboxConfig) -> None:
    env = {**os.environ, "CDPATH": str(ws / "a")}
    assert await _cards(ws, "cd sub && ls", env) == 1
    assert await _cards(ws, "cd sub && ls", env, sandbox) == 0
    kept = sandbox.model_copy(update={"env_keep": ["CDPATH"]})
    assert await _cards(ws, "cd sub && ls", env, kept) == 1


async def test_the_runtime_reads_its_own_environment_when_it_is_given_none(
    ws: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert await _cards(ws, "cd sub && ls", None) == 0
    monkeypatch.setenv("CDPATH", str(ws / "a"))
    assert await _cards(ws, "cd sub && ls", None) == 1
    assert await _cards(ws, "cd sub && ls", None, SandboxConfig(env_strip=["CDPATH"])) == 0
    # An empty environment is one that was given: bash gets it, not the one of this process
    assert await _cards(ws, "cd sub && ls", {}) == 0
