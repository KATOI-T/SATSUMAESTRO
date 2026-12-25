"""find の式が状態ディレクトリ（.satsuma）の中身まで消し得るなら、削除の絶対禁止で止める。"""

from __future__ import annotations

import os
import shlex
from pathlib import Path

import pytest

from satsumaestro.security import deletion_guard, find_expr
from satsumaestro.security.deletion_guard import PROHIBITED_DELETION_PREFIX, check_bash


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    ws = tmp_path / "work"
    (ws / ".satsuma" / "sessions").mkdir(parents=True)
    (ws / ".satsuma" / "policy.md").write_text("rules\n")
    (ws / ".satsuma" / "settings.local.json").write_text("{}\n")
    (ws / ".satsuma" / "sessions" / "s1.jsonl").write_text("{}\n")
    (ws / "src" / "__pycache__").mkdir(parents=True)
    (ws / "src" / "a.py").write_text("x = 1\n")
    (ws / "src" / "__pycache__" / "a.pyc").write_bytes(b"\0")
    (ws / "notes.md").write_text("notes\n")
    (ws / "build").mkdir()
    return ws


def _refused(command: str, cwd: Path) -> bool:
    reason = check_bash(command, cwd)
    return reason is not None and reason.startswith(PROHIBITED_DELETION_PREFIX)


@pytest.mark.parametrize(
    "command",
    [
        "find . -delete",
        "find . -name '*.md' -delete",
        "find . -type f -delete",
        "find . ! -name '*.py' -delete",
        "find . -not -name '*.py' -delete",
        "find . -name '*.json' -exec rm {} +",
        "find . -name '*.json' -exec rm -f {} \\;",
        "find . -name '*.json' -exec env rm {} +",
        "find . -name '*.json' -execdir /bin/rm {} +",
        "yes | find . -name '*.md' -ok rm {} \\;",
        "find . -name '*.md' -okdir rm -f {} \\;",
        "find . -path ./.satsuma -prune -o -name '*.md' -delete",
        "find . -type d -name '.*' -exec rm -rf {} +",
        "find . -maxdepth 2 -name '*.md' -delete",
        "find . -mtime +7 -delete",
        "find . -regex '.*md' -delete",
        "find ./ -name '*.md' -delete",
        "find * .satsuma/.. -name '*.md' -delete",
        "cd src && find .. -name '*.md' -delete",
        "find . -name '*.md' -print -o -delete",
        "find . -acl -delete",
        "find . ! -acl -delete",
        "find . -xattr -delete",
        "find . ! -readable -delete",
        "find . -name x -o ! -writable -delete",
        "find . -unknown -delete",
        "find . -maxdepth -delete",
    ],
)
def test_find_reaching_the_state_dir_is_prohibited(workspace: Path, command: str) -> None:
    reason = check_bash(command, workspace)
    assert reason is not None and reason.startswith(PROHIBITED_DELETION_PREFIX)
    assert "state directory" in reason or "working directory" in reason


@pytest.mark.parametrize(
    "command",
    [
        "find . -name '*.pyc' -delete",
        "find . -name __pycache__ -exec rm -rf {} +",
        "find . -name '*.pyc' -exec rm {} \\;",
        "find . -maxdepth 1 -name '*.md' -delete",
        "find . -path ./.satsuma -prune -o -name '*.md' -exec rm {} +",
        "find . ! -path './.satsuma*' -mtime +7 -delete",
        "find . -name '*.pyc' ! -readable -delete",
        "find . ! -path './.satsuma*' -xattr -delete",
        "find . -mindepth 3 -name '*.md' -delete",
        "find . -name '*.md' -print -o -name '*.pyc' -delete",
        "find . -type d -empty -delete",
        "find build -delete",
        "find src -type f -delete",
        "find . -name '*.md' -exec grep -l x {} +",
    ],
)
def test_find_that_stays_out_of_the_state_dir_is_allowed(workspace: Path, command: str) -> None:
    assert check_bash(command, workspace) is None


def test_an_empty_directory_inside_the_state_dir_counts(workspace: Path) -> None:
    (workspace / ".satsuma" / "empty").mkdir()
    assert _refused("find . -type d -empty -delete", workspace)


def test_without_a_state_dir_find_is_not_limited(tmp_path: Path) -> None:
    ws = tmp_path / "plain"
    ws.mkdir()
    (ws / "a.md").write_text("a\n")
    assert check_bash("find . -name '*.md' -delete", ws) is None


@pytest.fixture
def cached(workspace: Path) -> Path:
    """状態ディレクトリの中にも __pycache__ がある作業場所。"""
    (workspace / ".satsuma" / "evals" / "s1" / "__pycache__").mkdir(parents=True)
    (workspace / ".satsuma" / "evals" / "s1" / "__pycache__" / "run.pyc").write_bytes(b"\0")
    return workspace


@pytest.mark.parametrize(
    "command",
    [
        "find . -name __pycache__ -not -path './.satsuma/*' -exec rm -rf {} +",
        "find . ! -path './.satsuma*' -name '*.pyc' -delete",
        "find . ! -ipath './.SATSUMA*' -name '*.pyc' -delete",
        "find . -not -path '*/.satsuma/*' -name '*.pyc' -delete",
        "find . -path ./.satsuma -prune -o -name __pycache__ -exec rm -rf {} +",
    ],
)
def test_leaving_the_state_dir_out_by_path_is_allowed(cached: Path, command: str) -> None:
    assert _refused("find . -name __pycache__ -exec rm -rf {} +", cached)
    assert check_bash(command, cached) is None


def test_a_path_test_skips_the_state_dir_without_walking_it(
    cached: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """中を全部たどると上限を超える状態ディレクトリでも、パスで除いた式は通る。"""
    monkeypatch.setattr(find_expr, "_MAX_ENTRIES", 3)
    assert check_bash("find . ! -path './.satsuma*' -name '*.orig' -delete", cached) is None
    assert check_bash("find . -not -path './.satsuma/*' -name '*.orig' -delete", cached) is None
    assert _refused("find . -name '*.orig' -delete", cached)


def test_a_linked_state_dir_inside_the_workspace_is_guarded_at_its_target(
    tmp_path: Path,
) -> None:
    ws = tmp_path / "work"
    (ws / "meta" / "state").mkdir(parents=True)
    (ws / "meta" / "state" / "policy.md").write_text("rules\n")
    (ws / ".satsuma").symlink_to("meta/state")
    assert _refused("find . -name '*.md' -delete", ws)
    assert _refused("find . -name meta -exec rm -rf {} +", ws)
    assert _refused("find . -name .satsuma -delete", ws)
    assert check_bash("find . -name '*.pyc' -delete", ws) is None


def test_a_link_to_a_state_dir_outside_is_followed_only_with_follow_options(
    tmp_path: Path,
) -> None:
    ws = tmp_path / "work"
    ws.mkdir()
    outside = tmp_path / "state"
    outside.mkdir()
    (outside / "policy.md").write_text("rules\n")
    (ws / ".satsuma").symlink_to(outside)
    assert check_bash("find . -name '*.md' -delete", ws) is None
    assert _refused("find -L . -name '*.md' -delete", ws)
    assert _refused("find . -follow -name '*.md' -delete", ws)
    assert check_bash("find -L -P . -name '*.md' -delete", ws) is None


def test_the_user_config_home_is_guarded_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    (home / ".satsuma").mkdir(parents=True)
    (home / ".satsuma" / "settings.json").write_text("{}\n")
    # Windows の ~ は USERPROFILE。コマンドに書くパスは / の形にする（\ はシェルが落とす）
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(home))
    monkeypatch.setenv("SATSUMA_CONFIG_HOME", str(home / ".satsuma"))
    ws = tmp_path / "work"
    ws.mkdir()
    assert _refused(f"find {shlex.quote(home.as_posix())} -name '*.json' -delete", ws)
    assert _refused("find ~ -name '*.json' -delete", ws)
    assert _refused("find $HOME -type f -delete", ws)
    assert check_bash("find ~ -name '*.pyc' -delete", ws) is None


@pytest.mark.parametrize(
    "command",
    [
        "find -L / -delete",
        "find -H / -name x -delete",
        "find -P -L / -delete",
        "find -O3 / -delete",
        "find -D tree / -delete",
        "find -E / -regex x -delete",
        "find -x / -delete",
        "find -f / -delete",
        "find -f/ -delete",
        "find -xf / -delete",
        "find -L .. -delete",
        "find -d .. -name x -exec rm {} +",
    ],
)
def test_options_before_the_starting_points_do_not_hide_them(workspace: Path, command: str) -> None:
    assert _refused(command, workspace)


@pytest.mark.parametrize("action", ["-exec", "-execdir", "-ok", "-okdir"])
def test_every_exec_action_that_runs_rm_is_checked(workspace: Path, action: str) -> None:
    assert _refused(f"find / {action} rm -rf {{}} \\;", workspace)
    assert _refused(f"find .. -name x {action} rm {{}} +", workspace)


@pytest.mark.parametrize(
    "command",
    [
        "find . -maxdepth 0 -exec rm -rf / \\;",
        "find . -name x -exec rm -rf .. \\;",
        "find . -name x -ok rm -rf .satsuma \\;",
        "find . -name x -exec rm -f .satsuma/policy.md +",
        "find . -name x -exec env -C / rm -rf usr \\;",
        "find . -name x -exec sudo rm {} +",
        "find . -name x -execdir rm -rf .satsuma \\;",
        "find src -name x -execdir rm -rf ../.satsuma \\;",
        "find src -name x -okdir rm -rf ../../work \\;",
        "cd src && find . -name x -exec rm -rf ../.satsuma \\;",
    ],
)
def test_paths_written_after_rm_in_an_exec_action_are_checked(
    workspace: Path, command: str
) -> None:
    assert _refused(command, workspace)


@pytest.mark.parametrize(
    "command",
    [
        "find . -name '*.pyc' -exec rm -f build/stamp \\;",
        "find src -name '*.o' -execdir rm -f {}.d \\;",
        "find src -name x -execdir rm -f a.tmp \\;",
        "find src -name x -exec rm -rf build/out \\;",
    ],
)
def test_paths_written_after_rm_that_stay_out_are_allowed(workspace: Path, command: str) -> None:
    assert check_bash(command, workspace) is None


def test_an_exec_action_is_read_once_for_a_walk(workspace: Path) -> None:
    """動作のコマンドは、たどる項目ごとでなく、式につき 1 回だけ読む。"""
    read: list[list[str]] = []

    def changes(words: list[str]) -> bool:
        read.append(words)
        return False

    tokens = ["-exec", "ls", "{}", ";", "-name", "*.tmp", "-delete"]
    expression = find_expr.FindExpression(tokens, changes)
    assert expression.acts
    assert expression.first_changed(".", workspace, workspace / ".satsuma") is None
    assert read == [["ls", "{}"]]


def test_each_exec_action_keeps_its_own_answer(workspace: Path) -> None:
    """同じ語の動作が 2 つあっても、答えは動作ごとに持つ。"""
    answers = iter([False, True])
    tokens = ["-name", "*.md", "-exec", "x", ";", "-o", "-name", "*.json", "-exec", "x", ";"]
    expression = find_expr.FindExpression(tokens, lambda words: next(answers))
    state = workspace / ".satsuma"
    assert expression.first_changed(".", workspace, state) == state / "settings.local.json"
    assert expression.first_changed(".", workspace, state) == state / "settings.local.json"


@pytest.mark.parametrize(
    "command",
    [
        "find . -exec l[s] {} \\; -name '*.tmp' -delete",
        "find . -exec e[n]v l[s] {} \\; -name '*.tmp' -delete",
    ],
)
def test_a_glob_program_name_is_not_read_again_for_each_entry(
    workspace: Path, command: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """動作のグロブのコマンド名を読み直す回数は、状態ディレクトリの中の数で変わらない。"""
    read: list[str] = []
    names = deletion_guard._GlobReadings.names

    def counted(self: deletion_guard._GlobReadings, name: str) -> list[str]:
        read.append(name)
        return names(self, name)

    monkeypatch.setattr(deletion_guard._GlobReadings, "names", counted)
    assert check_bash(command, workspace) is None
    few = len(read)
    for k in range(30):
        (workspace / ".satsuma" / "sessions" / f"s{k}.tmp~").write_text("x\n")
    read.clear()
    assert check_bash(command, workspace) is None
    assert len(read) == few


@pytest.fixture
def walks(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, Path]]:
    """状態ディレクトリをたどった起点の書き方と、置いた場所。"""
    seen: list[tuple[str, Path]] = []
    walk = find_expr.FindExpression.first_changed

    def counted(
        self: find_expr.FindExpression, written: str, root: Path, start: Path, *, exact: bool = True
    ) -> Path | None:
        seen.append((written, root))
        return walk(self, written, root, start, exact=exact)

    monkeypatch.setattr(find_expr.FindExpression, "first_changed", counted)
    return seen


@pytest.mark.parametrize(
    "command",
    [
        "find */.. -name '*.zzz' -delete",
        "find src/.. build/.. src/__pycache__/../.. -name '*.zzz' -delete",
        "find src/.. build/.. -name '*.zzz' -exec rm {} +",
        "find src/.. build/.. -type f -name '*.zzz' -delete",
        "find src/../ build/..// -name '*.zzz' -delete",
    ],
)
def test_start_points_the_expression_cannot_tell_apart_get_one_walk(
    workspace: Path, command: str, walks: list[tuple[str, Path]]
) -> None:
    """式から見分けの付かない起点（同じ場所・同じ最後の名前）は、1 回だけたどる。"""
    assert check_bash(command, workspace) is None
    assert len(walks) == 1


@pytest.mark.parametrize("start", [".?/.?/.?", ".?/.. ../.?", ".?/.?/.?/.?/.?/.?"])
def test_the_readings_of_a_start_point_in_an_unknown_place_share_a_walk(
    workspace: Path, start: str, walks: list[tuple[str, Path]]
) -> None:
    """場所の分からない起点の読みは、置いた場所と最後の名前が同じなら 1 回だけたどる。"""
    command = f"find . -maxdepth 1 -name build -execdir find {start} -name '*.zzz' -delete ';'"
    assert check_bash(command, workspace) is None
    seen = [(root, os.path.basename(written)) for written, root in walks]
    assert len(seen) == len(set(seen))
    assert {name for _, name in seen} == {"..", ".?"}


@pytest.mark.parametrize(
    "command",
    [
        "find src/.. build/.. -path 'build/../.satsuma/*' -delete",
        "find src/.. build/.. -ipath 'BUILD/../.satsuma/*' -delete",
        "find src/.. . -name .. -prune -o -name policy.md -exec rm {} +",
        "find . src/.. -name . -prune -o -name policy.md -exec rm {} +",
        "find src/.. build/.. src -name '*.md' -delete",
    ],
)
def test_a_later_start_point_the_expression_reads_otherwise_is_still_judged(
    workspace: Path, command: str
) -> None:
    """パスの条件があるときの書き方と、起点そのものの名前が違う起点は、別にたどる。"""
    assert _refused(command, workspace)


def test_a_path_test_walks_each_start_point(workspace: Path, walks: list[tuple[str, Path]]) -> None:
    """パスの条件は起点の書き方の全体を見るので、書き方が違えば別にたどる。"""
    assert check_bash("find src/.. build/.. -path '*.zzz' -delete", workspace) is None
    assert [written for written, _ in walks] == ["src/..", "build/.."]


def test_a_start_point_placed_elsewhere_is_walked_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """最後の名前が同じでも、置いた場所が違う起点は別にたどる。"""
    home = tmp_path / "a" / "home" / ".satsuma"
    home.mkdir(parents=True)
    (home / "settings.json").write_text("{}\n")
    monkeypatch.setenv("SATSUMA_CONFIG_HOME", str(home))
    ws = tmp_path / "work"
    ws.mkdir()
    assert check_bash("find ../a/. -maxdepth 2 -name settings.json -delete", ws) is None
    assert _refused("find ../a/. ../a/home/. -maxdepth 2 -name settings.json -delete", ws)


def test_each_state_directory_under_a_start_point_is_walked(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """同じ起点の下に状態ディレクトリが 2 つあれば、どちらもたどる。"""
    home = workspace / "cfg" / ".satsuma"
    home.mkdir(parents=True)
    (home / "settings.json").write_text("{}\n")
    monkeypatch.setenv("SATSUMA_CONFIG_HOME", str(home))
    assert _refused("find . -name settings.json -delete", workspace)
