"""リンクを通って来た場所をシェルが呼ぶ名前を、守りが持ち回る（cd は名前の上で ``..`` を畳む）。"""

from __future__ import annotations

import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from satsumaestro.osdep.shell import find_git_bash
from satsumaestro.security import deletion_guard, state_write_guard
from satsumaestro.security.command_words import CommandTooComplex
from satsumaestro.security.deletion_guard import PROHIBITED_DELETION_PREFIX, check_bash


def _dir_link(link: Path, target: Path) -> None:
    """ディレクトリへのリンクを作る（Windows は、特権の要らないジャンクション）。"""
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)


@pytest.fixture
def ws(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """作業場所 ``work`` と、その隣のリンク。リンクの先の親には ``work`` が無い。"""
    monkeypatch.delenv("PWD", raising=False)
    top = tmp_path.resolve()
    work = top / "work"
    (work / ".satsuma").mkdir(parents=True)
    (work / ".satsuma" / "policy.md").write_text("rules\n")
    (work / "build").mkdir()
    (top / "deep" / "far").mkdir(parents=True)
    # link は deep/far へ、inner は作業場所の中へ、deep/proj は作業場所そのものへ
    _dir_link(top / "link", top / "deep" / "far")
    _dir_link(top / "inner", work / "build")
    _dir_link(top / "deep" / "proj", work)
    return work


def _prohibited(reason: str | None) -> bool:
    return reason is not None and reason.startswith(PROHIBITED_DELETION_PREFIX)


def _fill(template: str, ws: Path) -> str:
    return template.format(top=shlex.quote(ws.parent.as_posix()))


@pytest.mark.parametrize(
    "template",
    [
        "cd {top}/link && cd .. && rm -rf work",
        "cd ../link && cd .. && rm -rf work",
        "cd ../link && cd .. && rm -rf work/.satsuma",
        "cd ../link; cd ..; cd work; rm -rf .satsuma",
        "cd ../link && cd ../work && rm -rf .satsuma",
        "cd ../link/../link && cd .. && rm -rf work",
        "cd ../lin? && cd .. && rm -rf work",
        "cd ../link && cd . && cd .. && rm -rf work",
        "pushd ../link && cd .. && rm -rf work",
        "cd ../link && pushd .. && rm -rf work",
        "cd ../link && eval 'cd ..' && rm -rf work",
        "cd ../link && sh -c 'cd .. && rm -rf work'",
        "cd ../link; (cd ..; rm -rf work)",
        "cd ../link && cd .. && find work -delete",
        "up() {{ cd ..; }}; cd ../link && up && rm -rf work",
    ],
)
def test_a_cd_out_of_a_link_goes_back_over_the_name_the_shell_came_by(
    ws: Path, template: str
) -> None:
    # リンクの中からの cd .. は、リンクの先の親（deep）でなく、リンクのある場所（作業場所の隣）
    assert _prohibited(check_bash(_fill(template, ws), ws)), template


@pytest.mark.parametrize(
    "template",
    [
        "cd ../link && cd .. && echo x > work/.satsuma/policy.md",
        "cd {top}/link && cd .. && cp x work/.satsuma/policy.md",
        "cd ../link && sh -c 'cd .. && cp x work/.satsuma/policy.md'",
    ],
)
def test_a_state_write_after_such_a_cd_is_refused(ws: Path, template: str) -> None:
    assert state_write_guard.check_bash(_fill(template, ws), ws) is not None, template


@pytest.mark.parametrize(
    "template",
    [
        "cd ../link && cd .. && rm -rf nothing",
        "cd ../link && rm -rf work",
        "cd ../link && cd .. && ls work",
        "cd build && cd .. && rm -rf build",
        "cd {top}/work/build && cd .. && rm -rf build",
        "cd ../inner && rm -rf old",
    ],
)
def test_an_ordinary_deletion_around_a_link_still_passes(ws: Path, template: str) -> None:
    assert check_bash(_fill(template, ws), ws) is None, template


def test_a_cd_that_follows_the_link_is_still_judged_where_the_link_leads(ws: Path) -> None:
    # cd -P と set -P は、リンクの先の親へ戻る（inner の先は build で、その親は作業場所）
    assert _prohibited(check_bash("cd ../inner && cd .. && rm -rf .satsuma", ws))
    assert _prohibited(check_bash("cd -P ../inner && cd .. && rm -rf .satsuma", ws))
    write = "cd ../inner && cd .. && echo x > .satsuma/policy.md"
    assert state_write_guard.check_bash(write, ws) is not None


def test_a_place_reached_through_a_link_keeps_its_name(ws: Path) -> None:
    top = ws.parent
    came = deletion_guard._cd_places(["../link"], [ws], False, False)
    assert [deletion_guard._where(here) for here in came] == [top / "deep" / "far"] * len(came)
    assert any(isinstance(here, deletion_guard._Called) for here in came)
    back = deletion_guard._cd_places([".."], came, False, False)
    assert set(back) == {top / "deep", top}
    # リンクを通らない名前になれば、場所だけに戻る
    again = deletion_guard._cd_places([ws.as_posix()], came, False, False)
    assert again == [ws]


def test_the_shell_starts_with_the_name_its_environment_gives(
    ws: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # シェルは、環境の PWD が今の場所を指していれば、その名前で呼ぶ（リンクを通る名前でも）
    proj = ws.parent / "deep" / "proj"
    command = "cd .. && rm -rf proj/.satsuma"
    assert check_bash(command, ws) is None
    monkeypatch.setenv("PWD", str(proj))
    starts = deletion_guard.start_places(ws)
    assert starts[0] == ws and len(starts) > 1
    assert all(deletion_guard._where(here) == ws for here in starts)
    assert _prohibited(check_bash(command, ws))
    assert state_write_guard.check_bash("cd .. && echo x > proj/.satsuma/policy.md", ws)
    # ほかの場所を指す名前では呼ばない
    monkeypatch.setenv("PWD", str(ws.parent / "deep"))
    assert deletion_guard.start_places(ws) == [ws]
    assert check_bash(command, ws) is None


@pytest.mark.parametrize(
    "command",
    [
        "cd build && cd a && cd b && cd c && rm -rf old",
        "cd a && cd b && cd c && cd d && make clean",
        "cd build && cd .. && cd build && cd .. && rm -rf build",
    ],
)
def test_a_start_under_a_linked_name_does_not_shorten_the_cds_that_can_be_read(
    ws: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    # 同じ場所の呼び方の違いは、シェルがいるかもしれない場所の数に数えない
    assert check_bash(command, ws) is None
    assert state_write_guard.check_bash(command, ws) is None
    monkeypatch.setenv("PWD", str(ws.parent / "deep" / "proj"))
    assert len(deletion_guard.start_places(ws)) > 1
    assert check_bash(command, ws) is None
    assert state_write_guard.check_bash(command, ws) is None


def test_names_that_only_pile_up_are_refused_at_a_limit(ws: Path) -> None:
    # 自分のいる場所へ戻るリンクを通るたびに、同じ場所の呼び方だけが倍に増える
    for k in range(8):
        _dir_link(ws / f"s{k}", ws)
    moves = "".join(f"cd s{k} && " for k in range(8))
    for check in (check_bash, state_write_guard.check_bash):
        with pytest.raises(CommandTooComplex):
            check(moves + "rm -rf old", ws)
    # 続けて動く cd では、呼び方は 1 つずつしか増えない
    assert check_bash(moves.replace(" && ", "; ") + "rm -rf old", ws) is None


@pytest.mark.skipif(sys.platform != "win32", reason="Windows の実物で確かめる")
def test_git_bash_goes_back_over_the_name_of_a_junction(ws: Path) -> None:
    # 守りが前提にしている Git Bash の読み方（ジャンクションの中からの cd .. は、その名前の上）
    bash = find_git_bash().path
    if bash is None:
        pytest.skip("Git Bash is not installed")
    script = " && ".join(
        [
            "(cd ../link && cd .. && test -d work/.satsuma)",
            "(cd ../link && bash -c 'cd .. && test -d work/.satsuma')",
            "(cd ../link && cd -P .. && test -d far && ! test -e work)",
        ]
    )
    assert subprocess.run([bash, "-c", script], cwd=ws).returncode == 0
