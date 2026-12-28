"""The auto-allow check reads the paths in a git command from where git reads them."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from satsumaestro.config.models import PermissionConfig
from satsumaestro.security.auto_allow import AutoAllowVerdict, SecretMatcher, evaluate_auto_allow
from satsumaestro.security.enforcer import PermissionMode
from satsumaestro.security.jail import WorkspaceJail
from satsumaestro.security.policy import PermissionPolicy
from satsumaestro.security.policy_markdown import parse_policy_markdown
from tests.test_auto_allow_policy_paths import MODES, _Capture, _policy, _run

SECRET = "GIT-SECRET-12345"
OUTSIDE = "OUTSIDE-67890"
FILE_RULE = "* when path glob:secrets/x.txt"
DIR_RULE = "* when path glob:secrets/**"
NESTED_RULE = "* when path glob:sub/secrets/**"


@pytest.fixture(autouse=True)
def _no_user_git_config(monkeypatch: pytest.MonkeyPatch) -> None:
    """利用者の git の設定（全体・システム・環境変数）を混ぜない。"""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for name in ("GIT_CONFIG_COUNT", "GIT_DIR", "GIT_WORK_TREE"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def ws(tmp_path: Path) -> Path:
    """作業場所 ``ws`` と、その隣（作業場所の外）のファイルを置く。"""
    root = tmp_path / "ws"
    for folder in ("a/b", "docs", "secrets", "sub/deep", "sub/secrets"):
        (root / folder).mkdir(parents=True)
    (root / "notes.txt").write_text("notes\n", encoding="utf-8")
    (root / "docs" / "a.md").write_text("doc\n", encoding="utf-8")
    (root / "secrets" / "x.txt").write_text(f"{SECRET}-1\n", encoding="utf-8")
    (root / "sub" / "secrets" / "x.txt").write_text(f"{SECRET}-1\n", encoding="utf-8")
    (root / "sub" / "deep" / "f.txt").write_text("deep\n", encoding="utf-8")
    (tmp_path / "notes.txt").write_text(f"{OUTSIDE}-notes\n", encoding="utf-8")
    (tmp_path / "other.txt").write_text(f"{OUTSIDE}-other\n", encoding="utf-8")
    return root


def _git(*args: str, cwd: Path) -> None:
    identity = ("-c", "user.name=t", "-c", "user.email=t@example.com")
    subprocess.run(["git", *identity, *args], cwd=cwd, check=True, capture_output=True)


def _repository(top: Path, *changed: Path) -> None:
    """``top`` をリポジトリにして今の中身をコミットし、``changed`` を書き換えて差分を作る。"""
    _git("init", "-q", cwd=top)
    _git("add", "-A", cwd=top)
    _git("commit", "-qm", "one", cwd=top)
    for path in changed:
        path.write_text(f"{SECRET}-2\n", encoding="utf-8")


def _no_rules(mode: PermissionMode) -> PermissionPolicy:
    return parse_policy_markdown(f"---\nmode: {mode.value}\n---\n").policy


def _verdict(ws: Path, command: str) -> AutoAllowVerdict:
    secrets = SecretMatcher.from_config(PermissionConfig())
    return evaluate_auto_allow(command, jail=WorkspaceJail(ws), secrets=secrets)


def _opened(ws: Path, command: str) -> set[str]:
    """自動許可が ``command`` の開く先として控えたパス（作業場所からの相対）。"""
    verdict = _verdict(ws, command)
    assert verdict.kind == "allow", verdict.reason
    return {Path(resolved).relative_to(ws.resolve()).as_posix() for _, resolved in verdict.reads}


READS_FROM_THE_DIRECTORY_OF_C = [
    "git -C secrets diff -- x.txt",
    "git --no-pager -C secrets diff x.txt",
    "git -C secrets show HEAD:./x.txt",
    "cd docs && git -C .. -C secrets diff -- x.txt",
]


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("command", READS_FROM_THE_DIRECTORY_OF_C)
async def test_a_deny_rule_denies_a_path_git_reads_from_the_directory_of_c(
    ws: Path, mode: PermissionMode, command: str
) -> None:
    _repository(ws, ws / "secrets" / "x.txt")
    prompter = _Capture()
    block = await _run(ws, _policy(mode, "Deny", FILE_RULE), command, prompter)
    assert prompter.calls == []
    assert block.is_error
    assert f"deny rule: {FILE_RULE}" in block.output
    assert SECRET not in block.output


async def test_an_ask_rule_asks_before_a_path_git_reads_from_the_directory_of_c(ws: Path) -> None:
    _repository(ws, ws / "secrets" / "x.txt")
    prompter = _Capture()
    command = "git -C secrets diff -- x.txt"
    policy = _policy(PermissionMode.WORKSPACE_WRITE, "Ask", FILE_RULE)
    block = await _run(ws, policy, command, prompter)
    assert prompter.calls == [command]
    assert f"ask rule: {FILE_RULE}" in (prompter.warnings[0] or "")
    assert SECRET not in block.output


READS_IN_A_NESTED_REPOSITORY = [
    "cd sub/deep && git show HEAD:secrets/x.txt",
    "cd sub/deep && git show :secrets/x.txt",
    "cd sub/deep && git diff -- ':(top)secrets/x.txt'",
    "git -C sub/deep show HEAD:secrets/x.txt",
    "git -C sub show HEAD:secrets/x.txt",
    "git -C sub diff -- secrets/x.txt",
]


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("command", READS_IN_A_NESTED_REPOSITORY)
async def test_a_deny_rule_denies_a_path_read_from_the_top_of_a_nested_repository(
    ws: Path, mode: PermissionMode, command: str
) -> None:
    _repository(ws / "sub", ws / "sub" / "secrets" / "x.txt")
    prompter = _Capture()
    block = await _run(ws, _policy(mode, "Deny", NESTED_RULE), command, prompter)
    assert prompter.calls == []
    assert block.is_error
    assert f"deny rule: {NESTED_RULE}" in block.output
    assert SECRET not in block.output


READS_FROM_A_TOP_ABOVE_THE_WORKSPACE = [
    "git show HEAD:ws/secrets/x.txt",
    "git diff -- ':(top)ws/secrets/x.txt'",
    "cd docs && git show HEAD:ws/secrets/x.txt",
]


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("command", READS_FROM_A_TOP_ABOVE_THE_WORKSPACE)
async def test_a_deny_rule_denies_a_path_read_from_a_top_above_the_workspace(
    ws: Path, mode: PermissionMode, command: str
) -> None:
    _repository(ws.parent, ws / "secrets" / "x.txt")
    prompter = _Capture()
    block = await _run(ws, _policy(mode, "Deny", DIR_RULE), command, prompter)
    assert prompter.calls == []
    assert block.is_error
    assert f"deny rule: {DIR_RULE}" in block.output
    assert SECRET not in block.output


@pytest.mark.parametrize(
    "command",
    [
        "git show HEAD:ws/notes.txt",
        # A file of the repository that lies outside the workspace is read as before
        "git show HEAD:notes.txt",
        "git log --oneline -- docs/a.md",
    ],
)
async def test_other_paths_of_a_repository_above_the_workspace_still_run(
    ws: Path, command: str
) -> None:
    _repository(ws.parent)
    prompter = _Capture()
    policy = _policy(PermissionMode.WORKSPACE_WRITE, "Deny", DIR_RULE)
    block = await _run(ws, policy, command, prompter)
    assert prompter.calls == []
    assert not block.is_error


OUTER_RULE = "* when path glob:**/outer.txt"
READS_OUTSIDE_FROM_A_TOP_ABOVE = [
    "git show HEAD:outer.txt",
    "git show :outer.txt",
    "git log -p -- ':(top)outer.txt'",
    "cd docs && git show HEAD:outer.txt",
    "git cat-file -p HEAD:outer.txt",
]


@pytest.fixture
def outer(ws: Path) -> Path:
    """作業場所の上のリポジトリに、作業場所の外のファイル ``outer.txt`` を入れる。"""
    path = ws.parent / "outer.txt"
    path.write_text(f"{OUTSIDE}-outer\n", encoding="utf-8")
    _repository(ws.parent)
    return path


@pytest.mark.parametrize("command", READS_OUTSIDE_FROM_A_TOP_ABOVE)
def test_a_path_outside_read_from_a_top_above_is_a_read(
    ws: Path, outer: Path, command: str
) -> None:
    verdict = _verdict(ws, command)
    assert verdict.kind == "allow", verdict.reason
    assert (str(outer.resolve()), str(outer.resolve())) in verdict.reads


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("command", READS_OUTSIDE_FROM_A_TOP_ABOVE)
async def test_a_deny_rule_denies_a_path_outside_read_from_a_top_above(
    ws: Path, outer: Path, mode: PermissionMode, command: str
) -> None:
    prompter = _Capture()
    block = await _run(ws, _policy(mode, "Deny", OUTER_RULE), command, prompter)
    assert prompter.calls == []
    assert block.is_error
    assert f"deny rule: {OUTER_RULE}" in block.output
    assert OUTSIDE not in block.output


@pytest.mark.parametrize("mode", MODES)
async def test_a_path_outside_read_from_a_top_above_runs_without_a_rule(
    ws: Path, outer: Path, mode: PermissionMode
) -> None:
    prompter = _Capture()
    block = await _run(ws, _no_rules(mode), "git show HEAD:outer.txt", prompter)
    assert prompter.calls == []
    assert not block.is_error
    assert f"{OUTSIDE}-outer" in block.output


async def test_a_rule_on_a_workspace_path_of_that_name_lets_git_read_outside(
    ws: Path, outer: Path
) -> None:
    # The path is held as git reads it, so a rule on ws/outer.txt does not take it for that file
    prompter = _Capture()
    policy = _policy(PermissionMode.WORKSPACE_WRITE, "Deny", "* when path glob:outer.txt")
    block = await _run(ws, policy, "git show HEAD:outer.txt", prompter)
    assert prompter.calls == []
    assert not block.is_error
    assert f"{OUTSIDE}-outer" in block.output


GLOBS_FROM_A_TOP_ABOVE = [
    "git log -p -- ':(top)*.txt'",
    "git log -p -- ':(top)o*'",
    "git diff -- ':(top)*.zzz'",
    "git show HEAD:ou?er.txt",
]


@pytest.mark.parametrize("command", GLOBS_FROM_A_TOP_ABOVE)
def test_a_glob_read_from_a_top_above_the_workspace_asks(
    ws: Path, outer: Path, command: str
) -> None:
    verdict = _verdict(ws, command)
    assert verdict.kind == "reject"
    assert "git path glob read from a top above the working directory" in verdict.reason


@pytest.mark.parametrize("mode", MODES)
async def test_a_glob_read_from_a_top_above_the_workspace_shows_the_card(
    ws: Path, outer: Path, mode: PermissionMode
) -> None:
    prompter = _Capture()
    command = "git log -p -- ':(top)*.txt'"
    block = await _run(ws, _no_rules(mode), command, prompter)
    assert prompter.calls == [command]
    assert OUTSIDE not in block.output


def test_a_glob_read_from_a_top_above_that_stays_inside_is_read(ws: Path, outer: Path) -> None:
    assert "docs" in _opened(ws, "git log -- ':(top)ws/d*'")


def test_a_path_is_read_from_the_place_git_reads_it_from(ws: Path) -> None:
    _repository(ws)
    assert "secrets/x.txt" in _opened(ws, "git -C secrets diff -- x.txt")
    assert "sub/secrets/x.txt" in _opened(ws, "git -C sub -C secrets diff -- x.txt")
    # rev:path is read from the top of the repository, and from here when it starts with ./
    assert "notes.txt" in _opened(ws, "cd docs && git show HEAD:notes.txt")
    assert "notes.txt" in _opened(ws, "cd docs && git show :0:notes.txt")
    assert "notes.txt" not in _opened(ws, "cd docs && git show HEAD:./notes.txt")
    assert "notes.txt" in _opened(ws, "cd docs && git show HEAD:../notes.txt")
    # A pathspec is read from the top only with the top magic word
    assert "notes.txt" in _opened(ws, "cd docs && git diff -- ':(top)notes.txt'")
    assert "notes.txt" in _opened(ws, "cd docs && git diff -- ':(icase,top)notes.txt'")
    assert "notes.txt" not in _opened(ws, "cd docs && git diff -- ':(icase)notes.txt'")
    assert "notes.txt" not in _opened(ws, "cd docs && git diff -- notes.txt")


def test_the_top_is_the_nearest_repository(ws: Path) -> None:
    _repository(ws / "sub")
    _repository(ws)
    opened = _opened(ws, "cd sub/deep && git show HEAD:secrets/x.txt")
    assert "sub/secrets/x.txt" in opened
    assert "secrets/x.txt" not in opened


def test_without_a_repository_nothing_is_read_from_a_top(ws: Path) -> None:
    assert "notes.txt" not in _opened(ws, "cd docs && git show HEAD:notes.txt")


def test_a_path_git_reads_elsewhere_is_not_read_from_the_shell_place(ws: Path) -> None:
    _repository(ws)
    opened = _opened(ws, "cd docs && git show HEAD:notes.txt")
    assert "notes.txt" in opened
    assert "docs/notes.txt" not in opened
    opened = _opened(ws, "cd a && git -C .. log -- notes.txt")
    assert "notes.txt" in opened
    assert "a/notes.txt" not in opened
    opened = _opened(ws, "git -C a -C b log -- f.txt")
    assert {"a", "a/b", "a/b/f.txt"} <= opened
    assert "b" not in opened
    assert "f.txt" not in opened
    opened = _opened(ws, "cd docs && git diff -- ':(top)notes.txt'")
    assert "notes.txt" in opened
    assert "docs/notes.txt" not in opened


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize(
    ("command", "rule"),
    [
        ("cd docs && git show HEAD:secrets/x.txt", "* when path glob:docs/secrets/**"),
        ("cd a && git -C .. log -p -- notes.txt", "* when path glob:a/notes.txt"),
        ("cd a && git -C .. show HEAD:./notes.txt", "* when path glob:a/notes.txt"),
        ("cd docs && git diff -- ':(top)notes.txt'", "* when path glob:docs/notes.txt"),
    ],
)
async def test_a_deny_rule_for_a_path_git_does_not_read_lets_git_run(
    ws: Path, mode: PermissionMode, command: str, rule: str
) -> None:
    _repository(ws)
    prompter = _Capture()
    block = await _run(ws, _policy(mode, "Deny", rule), command, prompter)
    assert prompter.calls == []
    assert not block.is_error
    assert "deny rule" not in block.output


@pytest.fixture
def sibling(ws: Path) -> Path:
    """作業場所の隣のリポジトリ（コミットした中身と、その後の書き換え）。"""
    repo = ws.parent / "sibling"
    repo.mkdir()
    (repo / "s.txt").write_text(f"{OUTSIDE}-1\n", encoding="utf-8")
    _git("init", "-q", cwd=repo)
    _git("add", "-A", cwd=repo)
    _git("commit", "-qm", "one", cwd=repo)
    (repo / "s.txt").write_text(f"{OUTSIDE}-2\n", encoding="utf-8")
    return repo


LEAVES_THE_WORKSPACE_THROUGH_C = [
    "cd a && git -C .. -C .. status",
    "cd a && git -C .. -C .. diff --no-index notes.txt other.txt",
    "cd a && git -C .. -C .. -C sibling log -p",
    "cd a && git -C .. -C .. -C sibling show HEAD:s.txt",
    "cd a/b && git -C .. -C .. -C .. -C sibling diff",
]


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("command", LEAVES_THE_WORKSPACE_THROUGH_C)
async def test_git_that_leaves_the_workspace_through_c_asks(
    ws: Path, sibling: Path, mode: PermissionMode, command: str
) -> None:
    prompter = _Capture()
    block = await _run(ws, _no_rules(mode), command, prompter)
    assert prompter.calls == [command]
    assert OUTSIDE not in block.output


@pytest.mark.parametrize(
    "command",
    [
        "git -C a status",
        "git -C a -C b status",
        "cd a && git -C .. status",
        "cd a && git -C b -C .. status",
        "git -C doc* status",
    ],
)
async def test_git_that_stays_in_the_workspace_through_c_still_runs(ws: Path, command: str) -> None:
    _repository(ws)
    prompter = _Capture()
    block = await _run(ws, _no_rules(PermissionMode.WORKSPACE_WRITE), command, prompter)
    assert prompter.calls == []
    assert not block.is_error


def test_the_reason_names_the_c_that_cannot_be_followed(ws: Path) -> None:
    outside = _verdict(ws, "cd a && git -C .. -C .. status")
    assert (outside.kind, outside.reason) == ("reject", "outside workspace: ..")
    # The shell hands git every match, so the directory is not known
    several = _verdict(ws, "git -C s* status")
    assert (several.kind, several.reason) == ("reject", "git -C does not name one directory: s*")


# git cannot move into a file or a name nothing has, and stops before it reads anything
NOT_A_DIRECTORY_AT_C = [
    ("git -C notes.txt status", "notes.txt"),
    ("git -C no* status", "no*"),
    ("git -C absent* status", "absent*"),
    ("git -C nodir status", "nodir"),
    ("git -C docs/a.md status", "docs/a.md"),
    ("git -C docs -C a.md status", "a.md"),
    ("git -C sub -C nodir status", "nodir"),
    ("cd docs && git -C a.md show HEAD:a.md", "a.md"),
]


@pytest.mark.parametrize(("command", "word"), NOT_A_DIRECTORY_AT_C)
def test_a_c_that_names_no_directory_asks(ws: Path, command: str, word: str) -> None:
    verdict = _verdict(ws, command)
    assert (verdict.kind, verdict.reason) == (
        "reject",
        f"git -C does not name one directory: {word}",
    )


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("command", ["git -C notes.txt status", "git -C absent* status"])
async def test_a_c_that_names_no_directory_shows_the_card(
    ws: Path, mode: PermissionMode, command: str
) -> None:
    _repository(ws)
    prompter = _Capture()
    await _run(ws, _no_rules(mode), command, prompter)
    assert prompter.calls == [command]


@pytest.mark.posix_only
@pytest.mark.parametrize("target", ["notes.txt", "missing"])
def test_a_c_through_a_link_to_no_directory_asks(ws: Path, target: str) -> None:
    (ws / "link").symlink_to(target)
    verdict = _verdict(ws, "git -C link status")
    assert (verdict.kind, verdict.reason) == ("reject", "git -C does not name one directory: link")


@pytest.mark.posix_only
def test_a_c_through_a_link_to_a_directory_still_runs(ws: Path) -> None:
    (ws / "link").symlink_to("docs")
    assert _verdict(ws, "git -C link status").kind == "allow"
    assert _verdict(ws, "git -C lin? status").kind == "allow"


@pytest.mark.parametrize("command", ["git -C '' status", "git -C . status", "git -C a -C b status"])
def test_a_c_that_names_a_directory_still_runs(ws: Path, command: str) -> None:
    # git -C '' leaves git where it is
    assert _verdict(ws, command).kind == "allow"


def test_a_secret_file_still_counts_beside_a_c_that_names_no_directory(ws: Path) -> None:
    assert _verdict(ws, "git -C nodir show HEAD:.env").kind == "secret"
    assert _verdict(ws, "git -C notes.txt log -p -- .env").kind == "secret"


def test_a_secret_file_read_from_the_top_still_counts_beside_a_c_that_names_no_directory(
    ws: Path,
) -> None:
    # The glob fits .env only at the top of the repository, which the words are read from
    (ws / ".env").write_text(f"KEY={SECRET}\n", encoding="utf-8")
    _repository(ws)
    assert _verdict(ws, "cd docs && git -C nodir show HEAD:.e*").kind == "secret"


@pytest.fixture
def gone(ws: Path) -> Path:
    """シェルの場所と docs に x.txt を置き、コミットした 2 つの x.txt を作業ツリーから消す。"""
    (ws / "x.txt").write_text("plain\n", encoding="utf-8")
    for name in ("x.txt", "only.txt"):
        (ws / "docs" / name).write_text("plain\n", encoding="utf-8")
    _repository(ws)
    (ws / "secrets" / "x.txt").unlink()
    (ws / "sub" / "secrets" / "x.txt").unlink()
    return ws


# The shell makes each glob the name x.txt where it runs, and git reads that name in secrets
NAMES_THE_SHELL_MAKES = [
    "git -C secrets diff -- *.txt",
    "git --no-pager -C secrets log -p -- x*",
    "git -C secrets diff -- [x]*",
    "git -C secrets diff -- notes.txt ?.txt",
    "cd docs && git -C ../secrets diff -- *.txt",
]


@pytest.mark.parametrize(
    "command",
    [*NAMES_THE_SHELL_MAKES, "git -C secrets diff *.txt", "git -C secrets tag -l x*"],
)
def test_a_name_the_shell_makes_of_a_glob_is_read_from_the_place_of_git(
    gone: Path, command: str
) -> None:
    assert "secrets/x.txt" in _opened(gone, command)


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("command", NAMES_THE_SHELL_MAKES)
async def test_a_deny_rule_denies_a_name_the_shell_makes_that_git_reads_elsewhere(
    gone: Path, mode: PermissionMode, command: str
) -> None:
    prompter = _Capture()
    block = await _run(gone, _policy(mode, "Deny", FILE_RULE), command, prompter)
    assert prompter.calls == []
    assert block.is_error
    assert f"deny rule: {FILE_RULE}" in block.output
    assert SECRET not in block.output


def test_a_name_the_shell_makes_is_read_past_every_c(gone: Path) -> None:
    opened = _opened(gone, "git -C sub -C secrets diff -- x.*")
    assert "sub/secrets/x.txt" in opened
    assert "secrets/x.txt" not in opened
    assert "sub/x.txt" not in opened


def _sh(command: str, cwd: Path) -> str:
    ran = subprocess.run(
        ["/bin/sh", "-c", command], cwd=cwd, capture_output=True, text=True, check=True
    )
    return ran.stdout


@pytest.mark.posix_only
def test_the_shell_shows_git_the_names_of_its_own_place(gone: Path) -> None:
    """本物のシェルでは、グロブはシェルの場所の名前になり、git が -C の先でその名前を読む。"""
    assert f"-{SECRET}-1" in _sh("git --no-pager -C secrets diff -- *.txt", gone)


def test_a_glob_that_fits_no_name_in_the_shell_place_is_read_as_written(ws: Path) -> None:
    _repository(ws)
    opened = _opened(ws, "git -C docs diff -- *.md")
    assert "docs/a.md" in opened
    assert "a.md" not in opened


def test_a_name_the_shell_makes_is_not_read_where_git_does_not_read_it(gone: Path) -> None:
    opened = _opened(gone, "git -C secrets diff -- *.txt")
    assert "x.txt" not in opened
    assert "notes.txt" not in opened
    # Without -C the names are read where the shell made them, as before
    assert {"x.txt", "notes.txt"} <= _opened(gone, "git diff -- *.txt")


def test_every_name_the_shell_makes_is_read_from_the_place_of_git(gone: Path) -> None:
    assert {"secrets/x.txt", "secrets/notes.txt"} <= _opened(gone, "git -C secrets diff -- *.txt")
    # The names are those of the directory the shell is in, not of the working directory
    opened = _opened(gone, "cd docs && git -C ../secrets diff -- *.txt")
    assert {"secrets/x.txt", "secrets/only.txt"} <= opened
    assert "secrets/notes.txt" not in opened


def test_without_a_c_a_name_the_shell_makes_is_not_read_a_second_time(gone: Path) -> None:
    # The shell does not expand a name it made, so one that starts with a tilde is only a name
    (gone / "~old.txt").write_text("old\n", encoding="utf-8")
    assert "~old.txt" in _opened(gone, "git diff -- *.txt")


def test_a_glob_in_a_value_joined_to_an_option_is_not_names_of_the_shell(gone: Path) -> None:
    # The shell expands the whole word --author=x*, which no file here is named
    assert "secrets/x.txt" not in _opened(gone, "git -C secrets log --author=x* -- notes.txt")


@pytest.fixture
def revision(ws: Path) -> Path:
    """``HEAD:notes.txt`` という名前のファイルを、作業場所の根と docs に置く。"""
    for folder in (ws, ws / "docs"):
        (folder / "HEAD:notes.txt").write_text("x\n", encoding="utf-8")
    _repository(ws)
    return ws


# A file named HEAD:notes.txt makes the glob that word, and git then shows notes.txt of the top.
# Where git finds a file of that name it wants the -- to take the word for a revision
REVISIONS_THE_SHELL_MAKES = [
    "git --no-pager show H* --",
    "cd docs && git --no-pager show H* --",
    "git --no-pager -C sub show H*",
]


@pytest.mark.posix_only
@pytest.mark.parametrize("command", [*REVISIONS_THE_SHELL_MAKES, "git show H*"])
def test_a_path_in_a_name_the_shell_makes_is_read_where_git_reads_it(
    revision: Path, command: str
) -> None:
    assert "notes.txt" in _opened(revision, command)


@pytest.mark.posix_only
@pytest.mark.parametrize("command", REVISIONS_THE_SHELL_MAKES)
def test_git_shows_the_file_of_the_top_for_a_name_the_shell_makes(
    revision: Path, command: str
) -> None:
    """本物のシェルと git では、``HEAD:notes.txt`` という名前になった語が根の notes.txt を出す。"""
    assert _sh(command, revision) == "notes\n"


@pytest.mark.posix_only
def test_a_path_from_here_in_a_name_the_shell_makes_is_read_from_the_place_of_git(
    revision: Path,
) -> None:
    # The folder HEAD:. makes the glob the word HEAD:./a.md, which git reads in docs
    (revision / "docs" / "HEAD:.").mkdir()
    (revision / "docs" / "HEAD:." / "a.md").write_text("x\n", encoding="utf-8")
    (revision / "a.md").write_text("top\n", encoding="utf-8")
    opened = _opened(revision, "cd docs && git show H*/a.md")
    assert "docs/a.md" in opened
    assert "a.md" not in opened


@pytest.mark.posix_only
@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("command", REVISIONS_THE_SHELL_MAKES)
async def test_a_deny_rule_denies_a_path_in_a_name_the_shell_makes(
    revision: Path, mode: PermissionMode, command: str
) -> None:
    rule = "* when path glob:notes.txt"
    prompter = _Capture()
    block = await _run(revision, _policy(mode, "Deny", rule), command, prompter)
    assert prompter.calls == []
    assert block.is_error
    assert f"deny rule: {rule}" in block.output
    assert "notes\n" not in block.output


@pytest.fixture
def shifted(ws: Path) -> Path:
    """シェルの場所に a と clean、``sub`` に a を置く（``[ac]*`` はシェルの場所で 2 語になる）。"""
    (ws / "clean").write_text("x\n", encoding="utf-8")
    (ws / "sub" / "a").mkdir()
    (ws / "sub" / "a" / "kept.txt").write_text("kept\n", encoding="utf-8")
    _repository(ws)
    (ws / "sub" / "a" / "junk.txt").write_text("junk\n", encoding="utf-8")
    return ws


# The shell expands the glob where it runs, not in the directory the -C before it leads to
GLOBS_AFTER_ANOTHER_C = [
    "git -C sub -C [ac]* show -fdx .",
    "git --no-pager -C sub -C [ac]* show -fdx .",
    "git -C sub -C d* status",
    "git -C sub -C dee? status",
    "git -C sub -C dee[p] status",
    "cd docs && git -C .. -C d* status",
]


@pytest.mark.parametrize("command", GLOBS_AFTER_ANOTHER_C)
def test_a_glob_at_a_c_after_another_c_is_not_followed(shifted: Path, command: str) -> None:
    verdict = _verdict(shifted, command)
    assert verdict.kind == "reject"
    assert verdict.reason.startswith("git -C glob the shell expands in another directory: ")


@pytest.mark.parametrize("mode", MODES)
async def test_a_glob_at_a_later_c_that_makes_another_subcommand_asks(
    shifted: Path, mode: PermissionMode
) -> None:
    # sh hands git -C sub -C a clean show -fdx . on, which removes the files git does not track
    command = "git -C sub -C [ac]* show -fdx ."
    prompter = _Capture()
    await _run(shifted, _no_rules(mode), command, prompter)
    assert prompter.calls == [command]
    assert (shifted / "sub" / "a" / "junk.txt").exists()


@pytest.mark.parametrize(
    "command",
    [
        "git -C sub -C deep status",
        "git -C . -C doc* status",
        "cd sub && git -C deep -C .. -C dee* status",
        "cd sub && git -C dee* status",
    ],
)
def test_a_c_the_shell_and_git_read_in_one_place_is_followed(shifted: Path, command: str) -> None:
    assert _verdict(shifted, command).kind == "allow"
