"""自動許可は cd の後の場所を、bash と同じに（.. を場所の名前の上で畳んで）読む。"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from satsumaestro.security.auto_allow import (
    _DEFAULT_SECRET_PATTERNS,
    AutoAllowVerdict,
    SecretMatcher,
    evaluate_auto_allow,
)
from satsumaestro.security.jail import WorkspaceJail

BASH = shutil.which("bash")
pytestmark = pytest.mark.skipif(BASH is None, reason="bash で確かめる")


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


def _verdict(root: Path, command: str) -> AutoAllowVerdict:
    return evaluate_auto_allow(
        command, jail=WorkspaceJail(root), secrets=SecretMatcher(_DEFAULT_SECRET_PATTERNS)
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


@pytest.mark.skipif(os.geteuid() == 0, reason="root は権限を見ずに入る")
def test_a_directory_that_cannot_be_entered_asks(ws: Path) -> None:
    closed = ws / "closed"
    closed.mkdir(mode=0o600)
    try:
        assert _bash_place("cd closed", ws) == ws
        v = _verdict(ws, "cd closed; cat ../outside.txt")
        assert v.kind == "reject" and v.reason == "cd: cd target cannot be entered: closed"
    finally:
        closed.chmod(0o700)


@pytest.mark.skipif(os.geteuid() == 0, reason="root は権限を見ずに入る")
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
