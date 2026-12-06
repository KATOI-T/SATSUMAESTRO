"""Git Bash は相対の ``..`` を自分の名前空間で畳む（``/c/..`` は ``/``）。守りも同じに読む。"""

from __future__ import annotations

import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path, PureWindowsPath

import pytest

from satsumaestro.osdep import paths as paths_mod
from satsumaestro.osdep import shell as shell_mod
from satsumaestro.osdep.host import Host
from satsumaestro.osdep.paths import shell_cd_names, shell_names, shell_readings
from satsumaestro.osdep.shell import find_git_bash, shell_temp
from satsumaestro.security import deletion_guard, state_write_guard
from satsumaestro.security.deletion_guard import PROHIBITED_DELETION_PREFIX, check_bash, check_path

WINDOWS = Host("windows", "AMD64")
POSIX = Host("posix", "arm64")
GIT = "C:\\Program Files\\Git"
TEMP = "C:\\Users\\me\\AppData\\Local\\Temp"
PROJ = "C:\\Users\\me\\proj"

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows の実物で確かめる")


@pytest.fixture
def ws(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Windows と見せた作業場所。``/`` は ``git``、``/tmp`` は ``temp``、``/m``（M:）は親に写す。"""
    monkeypatch.setattr(shell_mod, "current_host", lambda: WINDOWS)
    monkeypatch.setattr(paths_mod, "current_host", lambda: WINDOWS)
    top = tmp_path.resolve()
    root = top / "ws"
    (root / ".satsuma").mkdir(parents=True)
    (root / ".satsuma" / "policy.md").write_text("x")
    (root / "build").mkdir()
    git, temp = top / "git", top / "temp"
    (git / "usr" / "bin").mkdir(parents=True)
    (temp / "a").mkdir(parents=True)
    # /bin は、本物と同じに根の下の usr/bin
    places = {"m": top, "tmp": temp, "bin": git / "usr" / "bin"}

    def host_path(word: str, host: Host | None = None) -> str:
        # 本物の Windows では、写した後のパスは / で始まらない（もう一度は写さない）
        if not word.startswith("/") or word.startswith(str(top)):
            return word
        parts = paths_mod._msys_parts(word)
        base = places.get(parts[0]) if parts else None
        return str(Path(git, *parts) if base is None else Path(base, *parts[1:]))

    def on_drive(place: str | None) -> str | None:
        # 本物の Windows のパスには必ずドライブ名がある。top の下を M:\ の下と見せる
        if place is None or not Path(place).is_relative_to(top):
            return place
        return str(PureWindowsPath("M:\\", *Path(place).relative_to(top).parts))

    def readings(
        word: str,
        *,
        here: str,
        roots: Sequence[str] = (),
        temp: str | None = None,
        host: Host | None = None,
    ) -> list[str]:
        return shell_readings(
            word,
            here=on_drive(here) or here,
            roots=[on_drive(r) or r for r in roots],
            temp=on_drive(temp),
            host=host,
        )

    def names(
        here: str, *, roots: Sequence[str] = (), temp: str | None = None, host: Host | None = None
    ) -> list[str]:
        mapped = [on_drive(r) or r for r in roots]
        return shell_names(on_drive(here) or here, roots=mapped, temp=on_drive(temp), host=host)

    def cd_names(
        word: str,
        *,
        names: Sequence[str],
        roots: Sequence[str] = (),
        temp: str | None = None,
        host: Host | None = None,
    ) -> list[str]:
        mapped = [on_drive(r) or r for r in roots]
        return shell_cd_names(word, names=names, roots=mapped, temp=on_drive(temp), host=host)

    monkeypatch.setattr(deletion_guard, "host_path", host_path)
    monkeypatch.setattr(deletion_guard, "shell_root", lambda: str(git))
    monkeypatch.setattr(deletion_guard, "shell_temp", lambda: str(temp))
    monkeypatch.setattr(deletion_guard, "shell_readings", readings)
    monkeypatch.setattr(deletion_guard, "shell_names", names)
    monkeypatch.setattr(deletion_guard, "shell_cd_names", cd_names)
    return root


def _prohibited(reason: str | None) -> bool:
    return reason is not None and reason.startswith(PROHIBITED_DELETION_PREFIX)


def _write(command: str, ws: Path) -> str | None:
    return state_write_guard.check_bash(command, ws)


def _read(word: str, here: str) -> list[str]:
    return shell_readings(word, here=here, roots=[GIT], temp=TEMP, host=WINDOWS)


# ── 読み方 ──


@pytest.mark.parametrize(
    "word",
    [
        "x/y",
        "./x",
        "../x",
        "../../..",
        "a/../../b",
        "/c/Users/../..",
        "~/../..",
        "$X/../../../..",
        "..\\..\\..\\..\\x",
        "C:../../../../x",
        "..x/..y",
    ],
)
def test_a_word_that_stays_on_its_drive_is_read_as_written(word: str) -> None:
    assert _read(word, PROJ) == [word]


@pytest.mark.parametrize(
    "word",
    [
        "/c/Users/" + "../" * 5 + "x",
        "~/" + "../" * 5 + "x",
        "$X/" + "../" * 5 + "x",
        "${X}/" + "../" * 5 + "x",
        "a\\b/" + "../" * 5 + "x",
        "C:a/" + "../" * 5 + "x",
    ],
)
def test_a_word_the_shell_does_not_join_to_the_place_is_read_as_written(word: str) -> None:
    # 根からの書き方・展開の残る書き方・Windows の書き方（\\ やドライブ）は、ここでは畳まない
    assert _read(word, PROJ) == [word]
    assert _read("a/" + "../" * 5 + "x", PROJ) == ["/c/Users/me/proj/a/" + "../" * 5 + "x"]


@pytest.mark.parametrize(
    ("word", "read"),
    [
        ("../../../..", "/c/Users/me/proj/../../../.."),
        ("../../../../usr/bin", "/c/Users/me/proj/../../../../usr/bin"),
        ("../../../../c/Users/me/proj", "/c/Users/me/proj/../../../../c/Users/me/proj"),
        ("a/../../../../../x", "/c/Users/me/proj/a/../../../../../x"),
        ("./..//../../../x/", "/c/Users/me/proj/../../../../x"),
        ("../../../../pro*", "/c/Users/me/proj/../../../../pro*"),
    ],
)
def test_a_word_that_climbs_above_its_drive_is_read_from_the_shell_root(
    word: str, read: str
) -> None:
    assert _read(word, PROJ) == [read]


@pytest.mark.parametrize(
    ("here", "word", "reads"),
    [
        # シェルの根の下は、/usr の形でもドライブの形でも呼ばれ得る（シェルの付ける名前が先）
        (GIT, "../x", ["/../x", "../x"]),
        (GIT + "\\usr", "../../x", ["/usr/../../x", "../../x"]),
        (GIT + "\\usr\\share", "../x", ["../x"]),
        ("c:\\program files\\git\\usr", "../../x", ["/usr/../../x", "../../x"]),
        # 根の下の usr\bin は /bin とも呼ばれる。/bin の上は /（/usr ではない）
        (GIT + "\\usr\\bin", "..", ["/bin/..", ".."]),
        (GIT + "\\usr\\bin", "../x", ["/bin/../x", "../x"]),
        (GIT + "\\usr\\bin\\core", "../../c/work", ["/bin/core/../../c/work", "../../c/work"]),
        (GIT + "\\usr\\bin\\core", "../x", ["../x"]),
        (GIT + "\\usr\\bin", "x/../y", ["x/../y"]),
        # /tmp の下も同じ
        (TEMP, "../x", ["/tmp/../x", "../x"]),
        (TEMP + "\\a", "../../x", ["/tmp/a/../../x", "../../x"]),
        (TEMP + "\\a", "../x", ["../x"]),
        (
            TEMP + "\\a",
            "../../../../../../../x",
            ["/tmp/a/" + "../" * 7 + "x", "/c/Users/me/AppData/Local/Temp/a/" + "../" * 7 + "x"],
        ),
        # ドライブの無い場所（別の機械の共有）は、書かれたまま
        ("\\\\server\\share\\x", "../../../y", ["../../../y"]),
    ],
)
def test_a_place_under_a_mount_may_be_called_in_more_than_one_way(
    here: str, word: str, reads: list[str]
) -> None:
    assert _read(word, here) == reads


@pytest.mark.parametrize(
    ("here", "word", "reads"),
    [
        # 根のすぐ下の名前は、相対で通ってもマウントと読まれ得る（/c はドライブ、/tmp、/bin）
        (GIT, "c/Users/me/proj", ["/c/Users/me/proj", "c/Users/me/proj"]),
        (GIT, "tmp/a", ["/tmp/a", "tmp/a"]),
        (GIT, "./usr//bin/", ["/usr/bin", "./usr//bin/"]),
        (GIT, "usr/../c/work", ["/usr/../c/work", "usr/../c/work"]),
        (GIT + "\\usr", "../c/work", ["/usr/../c/work", "../c/work"]),
        (GIT + "\\usr", "../x", ["/usr/../x", "../x"]),
        (
            GIT + "\\usr\\bin",
            "../../c/work",
            ["/bin/../../c/work", "/usr/bin/../../c/work", "../../c/work"],
        ),
        (GIT + "\\usr", "bin/../../c", ["/usr/bin/../../c", "bin/../../c"]),
        # 根を通らなければ、書かれたまま
        (GIT, ".", ["."]),
        (GIT + "\\usr", "c/work", ["c/work"]),
        (GIT + "\\usr", "bin/../c", ["bin/../c"]),
        # /tmp とドライブの下からは、上へ出ずに根へは届かない
        (TEMP, "c/work", ["c/work"]),
        ("C:\\", "c/work", ["c/work"]),
    ],
)
def test_a_word_that_passes_the_shell_root_is_read_from_the_shell_root(
    here: str, word: str, reads: list[str]
) -> None:
    assert _read(word, here) == reads


def test_posix_reads_a_relative_word_as_written() -> None:
    word = "../../../../c/Users/me/proj"
    assert shell_readings(word, here="/c/Users/me/proj", roots=["/"], host=POSIX) == [word]
    assert shell_readings("c/x", here="/", roots=["/"], host=POSIX) == ["c/x"]


def test_tmp_is_a_place_only_on_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TMP", TEMP)
    assert shell_temp(POSIX) is None
    assert shell_temp(WINDOWS) == TEMP


# ── 守り ──


@pytest.mark.parametrize(
    "command",
    [
        "cd / && rm -rf ../m/ws",
        "cd / && rm -rf ../../m/ws/.satsuma",
        "cd / && rm -rf ../m/w*",
        "cd /usr && rm -rf ../../m/ws",
        "cd /usr/bin && rm -rf ../../../m/ws/..",
        "cd /tmp && rm -rf ../m/ws",
        "cd /tmp/a && rm -rf ../../m/ws/.satsuma",
        "env -C /tmp rm -rf ../m/ws",
        "cd / && find ../m/ws -delete",
        "cd / && find ../m/w? -name policy.md -delete",
        "cd / && cd ../m/ws && rm -rf .satsuma",
        "cd /tmp && cd ../m && rm -rf ws",
        "cd / && bash -c 'rm -rf ../m/ws'",
    ],
)
def test_a_deletion_that_climbs_out_of_a_mount_is_read_from_the_shell_root(
    ws: Path, command: str
) -> None:
    assert _prohibited(check_bash(command, ws)), command


@pytest.mark.parametrize(
    "command",
    [
        "cd / && rm -rf m/ws",
        "cd / && rm -rf m/ws/.satsuma",
        "cd / && rm -rf m/w*",
        "cd / && rm -rf usr/../m/ws",
        "cd /usr && rm -rf ../m/ws",
        "cd /usr/bin && rm -rf ../../m/ws/.satsuma",
        "env -C / rm -rf m/ws",
        "cd / && find m/ws -delete",
        "cd /usr && find ../m/w? -name policy.md -delete",
        "cd / && cd m && rm -rf ws",
        "cd /usr && cd ../m && rm -rf ws",
        "cd /usr && cd ../m/ws && rm -rf .satsuma",
        "cd / && bash -c 'rm -rf m/ws'",
    ],
)
def test_a_deletion_that_goes_down_a_mount_from_the_shell_root_is_read_from_the_root(
    ws: Path, command: str
) -> None:
    # 上へ出なくても、根を通って下りる名前（m）はドライブ。Windows の読み方では git の下の m
    assert _prohibited(check_bash(command, ws)), command


@pytest.mark.parametrize(
    "command",
    [
        "cd /bin && cd .. && cd m && rm -rf ws",
        "cd /bin && cd ../m && rm -rf ws",
        "cd /bin && rm -rf ../m/ws",
        "cd /bin && cd .. && rm -rf m/ws",
        "env -C /bin rm -rf ../m/ws",
        "cd /bin && find ../m/ws -delete",
        "cd /bin && cd ../m/ws && rm -rf .satsuma",
        "cd /bin && bash -c 'rm -rf ../m/ws'",
        "cd /bin && rm -rf ../usr",
    ],
)
def test_a_deletion_above_the_bin_mount_is_read_from_the_shell_root(ws: Path, command: str) -> None:
    # /bin は根の下の usr/bin のマウント。そこからの .. は /usr でなく /
    assert _prohibited(check_bash(command, ws)), command


def test_the_bin_mount_has_the_shell_root_above_it(ws: Path) -> None:
    # /bin と呼ばれていれば上は根、/usr/bin と呼ばれていれば上は usr。どちらも候補にする
    git = ws.parent / "git"
    here = git / "usr" / "bin"
    assert deletion_guard._destinations("..", here) == [git, git / "usr"]
    assert deletion_guard._destinations("../m/ws", here) == [ws, git / "usr" / "m" / "ws"]
    assert deletion_guard._destination("x", here) == here / "x"


def test_a_name_under_the_shell_root_may_be_a_mount(ws: Path) -> None:
    # マウントとしての行き先と、Windows の読み方の行き先（根の下）の両方を候補にする
    git, temp = ws.parent / "git", ws.parent / "temp"
    assert deletion_guard._destinations("m/ws", git) == [ws, git / "m" / "ws"]
    assert deletion_guard._destinations("../m", git / "usr") == [ws.parent, git / "m"]
    assert deletion_guard._destinations("tmp/a", git) == [temp / "a", git / "tmp" / "a"]
    # マウントでない名前は、どちらの読み方でも同じ場所
    assert deletion_guard._destination("usr/bin", git) == git / "usr" / "bin"
    assert deletion_guard._destination("../../usr", git / "usr" / "bin") == git / "usr"


@pytest.mark.parametrize(
    "command",
    [
        "cd / && rm -rf ..",
        "cd / && rm -rf ../usr",
        "cd /tmp && rm -rf ../usr",
        "cd /usr && rm -rf ../../usr",
    ],
)
def test_the_shell_root_has_no_parent(ws: Path, command: str) -> None:
    reason = check_bash(command, ws)
    assert _prohibited(reason) and "filesystem root" in str(reason), command


@pytest.mark.parametrize(
    "command",
    [
        "cd / && rm -rf ../m/ws/build",
        "cd /tmp && rm -rf ../m/ws/build",
        "cd /tmp/a && rm -rf ../b",
        "cd / && rm -rf usr/bin/x",
        "cd / && find ../m/ws/build -delete",
        "cd / && rm -rf m/ws/build",
        "cd /usr && rm -rf ../m/ws/build",
        "cd / && find m/ws/build -delete",
        "cd / && cd m && rm -rf ws/build",
        "cd /bin && rm -rf ../m/ws/build",
        "cd /bin && cd .. && cd m && rm -rf ws/build",
        "cd /proc/cygdrive/m/ws/build && cd .. && rm -rf build",
        "cd /proc/cygdrive/m && cd ws/build/.. && rm -rf build",
        "cd /usr/bin && rm -rf ../share/x",
        "rm -rf ../x",
        "cd build && rm -rf ../build",
        "find . -path ./.satsuma -prune -o -name '*.tmp' -exec rm {} +",
    ],
)
def test_other_relative_deletions_are_read_as_before(ws: Path, command: str) -> None:
    assert check_bash(command, ws) is None, command


@pytest.mark.parametrize(
    "command",
    [
        "cd / && rm -rf ../proc/self/cwd/..",
        "cd /tmp && rm -rf ../proc/cygdrive/m/ws",
        "cd / && rm -rf ../proc/1234/cwd/..",
        "cd /usr && rm -rf ../../dev/fd/3/ws",
    ],
)
def test_a_climb_into_a_link_is_read_through_the_link(ws: Path, command: str) -> None:
    assert _prohibited(check_bash(command, ws)), command


@pytest.mark.parametrize(
    "command",
    [
        "cd / && cp x ../m/ws/.satsuma/policy.md",
        "cd /tmp && echo x > ../m/ws/.satsuma/policy.md",
        "cd /usr && cd ../../m/ws/.satsuma && cp x policy.md",
        "cd / && find ../m/ws -name policy.md -exec chmod 600 {} +",
    ],
)
def test_a_state_write_that_climbs_out_of_a_mount_is_refused(ws: Path, command: str) -> None:
    assert _write(command, ws) is not None, command


@pytest.mark.parametrize(
    "command",
    [
        "cd / && cp x m/ws/.satsuma/policy.md",
        "cd /usr && echo x > ../m/ws/.satsuma/policy.md",
        "cd /usr && cd ../m/ws/.satsuma && cp x policy.md",
        "cd / && cd m/ws && cp x .satsuma/policy.md",
        "cd / && find m/ws -name policy.md -exec chmod 600 {} +",
        "cd /bin && cp x ../m/ws/.satsuma/policy.md",
        "cd /bin && cd .. && cd m/ws && cp x .satsuma/policy.md",
        "cd /proc/cygdrive/m && cd ../.. && cp x cygdrive/m/ws/.satsuma/policy.md",
        "cd /proc/cygdrive/tmp && cd ../.. && echo x > cygdrive/m/ws/.satsuma/policy.md",
    ],
)
def test_a_state_write_that_goes_down_a_mount_from_the_shell_root_is_refused(
    ws: Path, command: str
) -> None:
    assert _write(command, ws) is not None, command


@pytest.mark.parametrize(
    "command",
    [
        "cd / && cp x ../m/ws/b",
        "cd /tmp && cp ../m/ws/b c",
        "cp x ../b",
        "cd / && cp x m/ws/b",
        "cd /usr && cp ../m/ws/b c",
        "cd / && cd m/ws && cp x b",
        "cd /bin && cp x ../m/ws/b",
    ],
)
def test_other_relative_writes_are_read_as_before(ws: Path, command: str) -> None:
    assert _write(command, ws) is None, command


def test_a_place_called_in_two_ways_is_judged_in_both(
    ws: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # /tmp を根の下の var/t に置くと、同じ場所が /var/t/a とも /tmp/a とも呼ばれ得る
    git = ws.parent / "git"
    here = git / "var" / "t" / "a"
    here.mkdir(parents=True)
    monkeypatch.setattr(deletion_guard, "shell_temp", lambda: str(git / "var" / "t"))
    assert deletion_guard._as_read("../x", here) == [("../x", here)]
    assert deletion_guard._as_read("../../x", here) == [("/tmp/a/../../x", here), ("../../x", here)]
    # 削除は、どちらの読み方でも判定する（/tmp/a/../../usr は根の直下の usr）
    assert check_bash("cd /var/t/a && rm -rf ../../x/y", ws) is None
    assert _prohibited(check_bash("cd /var/t/a && rm -rf ../../usr", ws))
    assert check_bash("cd /var/t/a && find ../../m/ws/build -delete", ws) is None
    assert _prohibited(check_bash("cd /var/t/a && find ../../m/ws -delete", ws))
    assert _write("cd /var/t/a && cp x ../../m/ws/b", ws) is None
    assert _write("cd /var/t/a && cp x ../../m/ws/.satsuma/policy.md", ws) is not None
    # cd の行き先は、読み方ごとの先がそろうときだけ 1 つに決める
    assert deletion_guard._destination("../x", here) == git / "var" / "t" / "x"
    assert deletion_guard._destination("../../x", here) is None
    assert deletion_guard._destinations("../../x", here) == [git / "x", git / "var" / "x"]
    # そろわなければ、どの行き先でも後のコマンドを判定する（/m/ws は作業場所。M:\m\ws は別の場所）
    ends = deletion_guard._destinations("../../../../m/ws", here)
    assert ends == [ws, ws.parent / "m" / "ws"]
    assert _prohibited(check_bash("cd /var/t/a && cd ../../../../m && rm -rf ws", ws))
    assert check_bash("cd /var/t/a && cd ../../../../m && rm -rf ws/build", ws) is None
    assert _write("cd /var/t/a && cd ../../../../m/ws && cp x .satsuma/policy.md", ws) is not None
    assert _write("cd /var/t/a && cd ../../../../m/ws && cp x b", ws) is None


@pytest.mark.parametrize(
    "command",
    [
        "cd /proc/cygdrive/m && cd ../.. && rm -rf cygdrive/m/ws",
        "cd /proc/cygdrive/m/ws && cd ../../.. && rm -rf cygdrive/m/ws",
        "cd /proc/cygdrive/m/ws/build && cd ../../../.. && cd cygdrive/m && rm -rf ws",
        "cd /proc/self/root/m && cd ../.. && rm -rf root/m/ws",
        "cd /proc/cygdrive/tmp && cd ../.. && rm -rf cygdrive/m/ws",
        "cd /proc/cygdrive/bin && cd ../.. && rm -rf cygdrive/m/ws",
        "cd /proc/cygdrive/m && cd ../.. && rm -rf cygdrive/m/ws/.satsuma",
        "cd /proc/cygdrive/m && cd ../../cygdrive/m && rm -rf ws",
    ],
)
def test_a_cd_out_of_a_root_alias_an_earlier_cd_went_through_ends_inside_proc(
    ws: Path, command: str
) -> None:
    # / の別名（/proc/cygdrive など）を通って来た場所からの cd .. は、別名の上（/proc の中）へ出る
    assert _prohibited(check_bash(command, ws)), command


@pytest.mark.parametrize(
    "command",
    [
        "cd /proc/cygdrive/m/ws/build && cd .. && rm -rf build",
        "cd /proc/cygdrive/tmp/a && cd .. && rm -rf a",
        "cd /proc/cygdrive/m; cd ws/build; cd ..; rm -rf build",
        "cd /proc/cygdrive/m/ws && rm -rf ../ws/build",
    ],
)
def test_an_ordinary_deletion_after_cds_through_a_root_alias_still_passes(
    ws: Path, command: str
) -> None:
    assert check_bash(command, ws) is None, command


def test_a_tool_path_keeps_the_reading_of_the_os(ws: Path) -> None:
    # ファイルのツールはシェルを通さないので、.. は OS の規則で畳む
    git = ws.parent / "git"
    assert check_path("../m/ws", git) is None
    assert state_write_guard.check_tool("write_file", "../m/ws/.satsuma/x", git) is None


@pytest.mark.parametrize("command", ["cd / && rm -rf ../m/ws", "cd /tmp && rm -rf ../usr"])
def test_posix_reads_relative_deletions_as_before(
    ws: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    monkeypatch.setattr(shell_mod, "current_host", lambda: POSIX)
    monkeypatch.setattr(paths_mod, "current_host", lambda: POSIX)
    assert deletion_guard._as_read("../m/ws", ws.parent / "git") == [("../m/ws", ws.parent / "git")]
    assert check_bash(command, ws) is None


# ── Windows の実機 ──


def _climb_to(path: Path, start: Path) -> str:
    """``start`` からドライブの根より上へ上がり、``/c/…`` の形で ``path`` へ下りる相対の書き方。"""
    posix = path.as_posix()
    return "../" * len(start.parts) + posix[0].lower() + posix[2:]


@windows_only
def test_git_bash_climbs_from_a_drive_into_its_own_root(tmp_path: Path) -> None:
    # 守りが前提にしている Git Bash の読み方（/c/.. は /。その下の c がドライブ）
    bash = find_git_bash().path
    if bash is None:
        pytest.skip("Git Bash is not installed")
    work = tmp_path.resolve() / "ws"
    work.mkdir()
    (work / "inner.txt").write_text("x")
    word = _climb_to(work / "inner.txt", work)
    done = subprocess.run([bash, "-c", 'test -e "$1"', "bash", word], cwd=work)
    assert done.returncode == 0


@windows_only
def test_a_climb_above_the_drive_reaches_the_guards(tmp_path: Path) -> None:
    root = tmp_path.resolve() / "ws"
    (root / ".satsuma").mkdir(parents=True)
    (root / "build").mkdir()
    here = _climb_to(root, root)
    for command in (
        f"rm -rf '{here}'",
        f"rm -rf '{here}/.satsuma'",
        f"cd build && rm -rf '../{here}'",
        f"find '{here}' -delete",
        f"cd '{here}/..' && rm -rf ws",
    ):
        assert _prohibited(check_bash(command, root)), command
    assert check_bash(f"rm -rf '{here}/build'", root) is None
    assert _write(f"cp x '{here}/.satsuma/policy.md'", root) is not None
    assert _write(f"cp x '{here}/b'", root) is None


@windows_only
@pytest.mark.parametrize("start", ["/tmp", "/"])
def test_a_cd_that_climbs_out_of_a_mount_reaches_the_guards(tmp_path: Path, start: str) -> None:
    # /tmp や / からの .. を、Git Bash は / と読み、Windows はドライブの上の親と読む。
    # 行き先が食い違っても、後のコマンドはどちらの行き先でも判定する
    root = tmp_path.resolve() / "ws"
    (root / ".satsuma").mkdir(parents=True)
    (root / "build").mkdir()
    above = root.parent.as_posix()
    climb = "../" + above[0].lower() + above[2:]
    reason = check_bash(f"cd {start} && cd '{climb}' && rm -rf ws", root)
    assert _prohibited(reason) and str(root) in str(reason)
    assert _prohibited(check_bash(f"cd {start} && cd '{climb}/ws' && rm -rf .satsuma", root))
    assert check_bash(f"cd {start} && cd '{climb}' && rm -rf ws/build", root) is None
    assert _write(f"cd {start} && cd '{climb}/ws' && cp x .satsuma/policy.md", root) is not None
    assert _write(f"cd {start} && cd '{climb}/ws' && cp x b", root) is None


def _down_to(path: Path, up: str) -> str:
    """シェルの根まで ``up`` で上がり、そこから ``c/…`` の形で ``path`` へ下りる相対の書き方。"""
    posix = path.as_posix()
    return up + posix[0].lower() + posix[2:]


_FROM_THE_ROOT = [("/", ""), ("/usr", "../"), ("/usr/bin", "../../"), ("/bin", "../")]


@windows_only
@pytest.mark.parametrize(("start", "up"), _FROM_THE_ROOT)
def test_git_bash_goes_down_a_drive_from_its_own_root(tmp_path: Path, start: str, up: str) -> None:
    # 守りが前提にしている Git Bash の読み方（根のすぐ下の c は、相対で通ってもドライブ）
    bash = find_git_bash().path
    if bash is None:
        pytest.skip("Git Bash is not installed")
    work = tmp_path.resolve() / "ws"
    work.mkdir()
    (work / "inner.txt").write_text("x")
    word = _down_to(work / "inner.txt", up)
    done = subprocess.run([bash, "-c", f'cd {start} && test -e "$1"', "bash", word], cwd=work)
    assert done.returncode == 0


@windows_only
@pytest.mark.parametrize(("start", "up"), _FROM_THE_ROOT)
def test_a_word_that_goes_down_a_drive_from_the_shell_root_reaches_the_guards(
    tmp_path: Path, start: str, up: str
) -> None:
    # 上へ出ない書き方でも、根を通って c へ下りればドライブ。Windows は Git の入れ先の下の c と読む
    if find_git_bash().path is None:
        pytest.skip("Git Bash is not installed")
    root = tmp_path.resolve() / "ws"
    (root / ".satsuma").mkdir(parents=True)
    (root / "build").mkdir()
    down = _down_to(root.parent, up)
    reason = check_bash(f"cd {start} && cd '{down}' && rm -rf ws", root)
    assert _prohibited(reason) and str(root) in str(reason)
    assert _prohibited(check_bash(f"cd {start} && rm -rf '{down}/ws'", root))
    assert _prohibited(check_bash(f"cd {start} && cd '{down}/ws' && rm -rf .satsuma", root))
    assert check_bash(f"cd {start} && rm -rf '{down}/ws/build'", root) is None
    assert check_bash(f"cd {start} && cd '{down}' && rm -rf ws/build", root) is None
    assert _write(f"cd {start} && cp x '{down}/ws/.satsuma/policy.md'", root) is not None
    assert _write(f"cd {start} && cd '{down}/ws' && cp x .satsuma/policy.md", root) is not None
    assert _write(f"cd {start} && cp x '{down}/ws/b'", root) is None


@windows_only
def test_git_bash_goes_up_from_the_bin_mount_to_its_root() -> None:
    # 守りが前提にしている Git Bash の読み方（/bin は usr/bin のマウントで、その上は /）
    bash = find_git_bash().path
    if bash is None:
        pytest.skip("Git Bash is not installed")
    script = 'cd /bin && cd .. && test "$PWD" = / && cd /usr/bin && cd .. && test "$PWD" = /usr'
    assert subprocess.run([bash, "-c", script]).returncode == 0


@windows_only
def test_a_cd_above_the_bin_mount_reaches_the_guards(tmp_path: Path) -> None:
    # /bin からの cd .. は /（Git の入れ先の usr ではない）。その後の c/… はドライブ
    if find_git_bash().path is None:
        pytest.skip("Git Bash is not installed")
    root = tmp_path.resolve() / "ws"
    (root / ".satsuma").mkdir(parents=True)
    (root / "build").mkdir()
    down = _down_to(root.parent, "")
    reason = check_bash(f"cd /bin && cd .. && cd '{down}' && rm -rf ws", root)
    assert _prohibited(reason) and str(root) in str(reason)
    assert _prohibited(check_bash(f"cd /bin && cd .. && rm -rf '{down}/ws/.satsuma'", root))
    reason = check_bash("cd /bin && rm -rf ../usr", root)
    assert _prohibited(reason) and "filesystem root" in str(reason)
    assert check_bash(f"cd /bin && cd .. && cd '{down}' && rm -rf ws/build", root) is None
    assert (
        _write(f"cd /bin && cd .. && cd '{down}/ws' && cp x .satsuma/policy.md", root) is not None
    )
    assert _write(f"cd /bin && cd .. && cd '{down}/ws' && cp x b", root) is None
