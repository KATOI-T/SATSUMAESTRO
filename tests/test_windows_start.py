"""Windows で起動できること（import・入力の解析器・出力の UTF-8・使うシェルの探し方）。

Windows の実機ではなく、POSIX の上で確かめられる所だけを見る。
- import と収集: Windows の Python に無いモジュールと関数を使えなくした子の Python で、製品の
  全モジュールを import し、pytest の収集を流す（``tests/windows_like.py``）
- 分岐: 部品に ``Host("windows", "AMD64")`` を渡し、ファイルの有無とレジストリは差し替える
"""

from __future__ import annotations

import io
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from importlib.util import find_spec
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from prompt_toolkit.data_structures import Size
from prompt_toolkit.input import DummyInput, create_pipe_input
from prompt_toolkit.input.vt100_parser import Vt100Parser
from prompt_toolkit.keys import Keys
from prompt_toolkit.output.vt100 import Vt100_Output
from rich.console import Console
from typer.testing import CliRunner

from satsumaestro.cli import app as cli_app
from satsumaestro.cli import key_protocol, startup
from satsumaestro.cli.input_box import InputBox
from satsumaestro.cli.key_protocol import NEWLINE_KEY, LegacyKeyParser, install
from satsumaestro.i18n.text import pinned_ui_language
from satsumaestro.osdep import host as host_mod
from satsumaestro.osdep import shell as shell_mod
from satsumaestro.osdep.host import Host
from satsumaestro.osdep.proctext import use_utf8_streams
from satsumaestro.osdep.shell import (
    GIT_BASH_ENV,
    GitBashLookup,
    WindowsShellLookup,
    find_git_bash,
    find_windows_shell,
)
from satsumaestro.util import environ

REPO = Path(__file__).resolve().parents[1]
WINDOWS = Host("windows", "AMD64")
POSIX = Host("posix", "arm64")


@pytest.mark.posix_only  # POSIX の上で Windows に見せかける検査（Windows では実物が動く）
@pytest.mark.parametrize(
    "mode",
    [
        "imports",
        # 収集で 1 つでも落ちると、pytest は全体を止める。飾り（skipif など）の中の呼び出しも通る。
        "collect",
    ],
)
def test_runs_without_posix_only_modules_and_functions(mode: str) -> None:
    done = subprocess.run(
        [sys.executable, "-m", "tests.windows_like", mode],
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert done.returncode == 0, (done.stdout + done.stderr)[-1500:]


def test_utf8_streams_are_set_before_arguments_are_parsed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # --help と引数の誤りの案内は、ルートの callback より前に出る。入口で先にそろえる。
    order: list[str] = []
    monkeypatch.setattr(startup, "prepare_streams", lambda: order.append("streams"))
    monkeypatch.setattr(cli_app, "app", lambda **_: order.append("app"))
    cli_app.main()
    assert order == ["streams", "app"]


# ── 入力の解析器 ──


def _win32_input(parser: object) -> SimpleNamespace:
    """Windows の ``Win32Input`` と同じ持ち方（VT の読み手の ``_vt100_parser``）。"""
    return SimpleNamespace(console_input_reader=SimpleNamespace(_vt100_parser=parser))


def test_install_reports_the_posix_input() -> None:
    with create_pipe_input() as inp:
        assert install(inp) is True
        assert isinstance(inp.vt100_parser, LegacyKeyParser)


def test_install_replaces_the_windows_vt_reader_parser_once() -> None:
    keys: list[object] = []
    inp = _win32_input(Vt100Parser(keys.append))
    assert install(inp) is True  # type: ignore[arg-type]
    parser = inp.console_input_reader._vt100_parser
    assert isinstance(parser, LegacyKeyParser)
    assert install(inp) is True  # type: ignore[arg-type]
    assert inp.console_input_reader._vt100_parser is parser
    parser.feed("\x1b[13;2u")  # Shift+Enter → 入力欄の改行のキー
    parser.flush()
    assert [k.key for k in keys] == [NEWLINE_KEY]  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    ("sequence", "expected"),
    [
        ("\x1b[13;2u", [NEWLINE_KEY]),  # Shift+Enter
        ("\x1b[99;5u", [Keys.ControlC]),
        ("\x1b[27u", [Keys.Escape]),
        ("\x1b[9;2u", [Keys.BackTab]),
        ("\r", [Keys.ControlM]),
        ("日本", ["日", "本"]),
    ],
)
def test_keys_fed_one_character_at_a_time(sequence: str, expected: list[object]) -> None:
    # Windows の VT の読み手は、届いた列を 1 文字ずつ解析器に渡す（POSIX はまとめて渡す）。
    keys: list[object] = []
    parser = LegacyKeyParser(keys.append)
    for char in sequence:
        parser.feed(char)
    parser.flush()
    assert [k.key for k in keys] == expected  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    "inp",
    [
        pytest.param(DummyInput(), id="no-parser"),
        # 旧いコンソールの読み手（キーのイベントを直接読む）は、VT の解析器を持たない。
        pytest.param(SimpleNamespace(console_input_reader=SimpleNamespace()), id="legacy-reader"),
    ],
)
def test_install_leaves_inputs_without_a_vt_parser(inp: object) -> None:
    assert install(inp) is False  # type: ignore[arg-type]


def test_prompt_toolkit_keeps_the_windows_parser_where_install_looks() -> None:
    # 解析器を替える所は prompt_toolkit の内部の属性。版を上げて名前が変わったら、ここで気づく。
    spec = find_spec("prompt_toolkit")
    assert spec is not None and spec.submodule_search_locations
    source = (Path(spec.submodule_search_locations[0]) / "input" / "win32.py").read_text("utf-8")
    assert "self.console_input_reader = Vt100ConsoleInputReader()" in source
    assert "self._vt100_parser = Vt100Parser(" in source
    assert "self._vt100_parser.feed(key_data)" in source


async def test_box_does_not_ask_to_distinguish_keys_it_cannot_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 旧いコンソールの読み手（解析器を替えられない）では、区別して送らせると読めない列が届く。
    monkeypatch.setattr(key_protocol, "install", lambda inp: False)
    raw = io.StringIO()
    output = Vt100_Output(raw, lambda: Size(rows=20, columns=60), enable_cpr=False)
    with create_pipe_input() as inp:
        box = InputBox(
            console=Console(file=io.StringIO(), width=80),
            hint=lambda: [],
            status=lambda: "mock-model",
            fallback_prompt=lambda: "> ",
            input=inp,
            output=output,
        )
        inp.send_text("hi\r")
        assert await box.prompt_async() == "hi"
    assert key_protocol.ENABLE not in raw.getvalue()
    assert key_protocol.DISABLE not in raw.getvalue()


# ── 自分の出力の文字コード ──


class _Stream:
    def __init__(self, errors: str) -> None:
        self.errors = errors
        self.calls: list[dict[str, str]] = []

    def reconfigure(self, **kwargs: str) -> None:
        self.calls.append(kwargs)


def test_windows_writes_stdout_and_stderr_in_utf8() -> None:
    out, err = _Stream("strict"), _Stream("backslashreplace")
    use_utf8_streams(WINDOWS, streams=(out, err, io.BytesIO()))
    assert out.calls == [{"encoding": "utf-8", "errors": "strict"}]
    assert err.calls == [{"encoding": "utf-8", "errors": "backslashreplace"}]


def test_posix_leaves_the_streams_alone() -> None:
    out = _Stream("strict")
    use_utf8_streams(POSIX, streams=(out,))
    assert out.calls == []


# ── Git Bash の探し方 ──

GIT = r"C:\Program Files\Git"
BASH = GIT + r"\bin\bash.exe"
# bin\bash.exe が起こす実体
INNER = GIT + r"\usr\bin\bash.exe"
GIT_CMD = GIT + r"\cmd\git.exe"
POWERSHELL = r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"


def _inner(bash: str) -> str:
    """``<入れ先>\\bin\\bash.exe`` の入れ先の ``usr\\bin\\bash.exe``。"""
    return bash.rsplit("\\", 2)[0] + r"\usr\bin\bash.exe"


def _find(
    files: set[str], environ: dict[str, str] | None = None, registry: list[str] | None = None
) -> GitBashLookup:
    return find_git_bash(
        WINDOWS,
        environ or {},
        exists=lambda p: p.casefold() in {f.casefold() for f in files},
        registry=lambda: registry or [],
    )


@pytest.mark.parametrize(
    ("root", "bash"),
    [
        (r"D:\tools\Git", r"D:\tools\Git\bin\bash.exe"),
        # 共有の上の入れ先と、大小の違う書き方
        (r"\\nas\tools\Git", r"\\nas\tools\Git\BIN\Bash.exe"),
    ],
)
@pytest.mark.parametrize("marker", [r"\cmd\git.exe", r"\git-bash.exe"])
def test_env_points_to_git_bash(root: str, bash: str, marker: str) -> None:
    found = _find({bash, _inner(bash), root + marker}, {GIT_BASH_ENV: bash})
    assert (found.path, found.source) == (bash, "env")


@pytest.mark.parametrize(
    ("configured", "present"),
    [
        (r"D:\nowhere\bash.exe", False),
        # WSL の入口。Git Bash ではない（パスの読み方が違う）。
        (r"C:\Windows\System32\bash.exe", True),
        (r"C:\Users\me\AppData\Local\Microsoft\WindowsApps\bash.exe", True),
        # あるファイルでも、Git for Windows の bin\bash.exe でなければ使わない。
        (r"D:\notes.txt", True),
        (GIT + r"\usr\bin\bash.exe", True),
        (GIT + r"\bin\sh.exe", True),
        (r"C:\msys64\usr\bin\bash.exe", True),
        (r"C:\cygwin64\bin\bash.exe", True),
    ],
)
def test_env_that_cannot_be_used_does_not_fall_back(configured: str, present: bool) -> None:
    # 指した場所が使えないとき、黙って既定の場所に落とさない（利用者が気づけない）。
    files = {BASH, INNER, GIT_CMD} | ({configured} if present else set())
    found = _find(files, {GIT_BASH_ENV: configured, "ProgramFiles": r"C:\Program Files"})
    assert (found.path, found.rejected) == (None, configured)


@pytest.mark.parametrize(
    "configured", [r"Git\bin\bash.exe", r"\Git\bin\bash.exe", r"D:Git\bin\bash.exe"]
)
def test_env_with_a_relative_path_is_not_used(configured: str) -> None:
    # 相対パス（根相対・ドライブ相対も）は作業場所から読まれ得る。Git の形をしていても使わない。
    marker = configured.replace(r"bin\bash.exe", r"cmd\git.exe")
    found = _find({configured, marker}, {GIT_BASH_ENV: configured})
    assert (found.path, found.rejected) == (None, configured)


@pytest.mark.parametrize(
    "git_exe",
    [GIT_CMD, GIT + r"\mingw64\bin\git.exe", GIT + r"\bin\git.exe"],
)
@pytest.mark.parametrize("marker", [GIT_CMD, GIT + r"\git-bash.exe"])
def test_git_on_path_leads_to_its_bash(git_exe: str, marker: str) -> None:
    path = r"C:\Windows\System32;" + git_exe.rsplit("\\", 1)[0]
    found = _find({git_exe, BASH, INNER, marker}, {"PATH": path, "PATHEXT": ".COM;.EXE"})
    assert (found.path, found.source) == (BASH, "path")


@pytest.mark.parametrize(
    ("git_exe", "bash"),
    [
        # 同じ並びに bash.exe があっても Git for Windows ではない。Cygwin はパスの読み方が違い
        # （/cygdrive/c）、MSYS2 の usr\bin\bash.exe は入口の準備（PATH）を通らない。
        (r"C:\cygwin64\bin\git.exe", r"C:\cygwin64\bin\bash.exe"),
        (r"C:\msys64\usr\bin\git.exe", r"C:\msys64\usr\bin\bash.exe"),
    ],
)
def test_another_bash_next_to_git_is_not_git_bash(git_exe: str, bash: str) -> None:
    directory = git_exe.rsplit("\\", 1)[0]
    assert _find({git_exe, bash}, {"PATH": directory}).path is None
    # PATH の後ろに Git for Windows があれば、そちらを使う。
    files = {git_exe, bash, GIT_CMD, BASH, INNER}
    found = _find(files, {"PATH": directory + ";" + GIT + r"\cmd"})
    assert (found.path, found.source) == (BASH, "path")
    # Git Bash が無ければ、次の PowerShell に落ちる（別の bash を Git Bash として出さない）。
    shell = find_windows_shell(
        WINDOWS,
        {"PATH": directory, "SystemRoot": r"C:\Windows"},
        exists=lambda p: p in {git_exe, bash, POWERSHELL},
        registry=lambda: [],
    )
    assert (shell.kind, shell.path) == ("powershell", POWERSHELL)


def test_scoop_shim_leads_to_the_scoop_git() -> None:
    # scoop は PATH に shim だけを置く。実体は <scoop>\apps\git\current の下。
    scoop = r"C:\Users\me\scoop"
    root = scoop + r"\apps\git\current"
    files = {scoop + r"\shims\git.exe", root + r"\bin\bash.exe", root + r"\cmd\git.exe"}
    files.add(root + r"\usr\bin\bash.exe")
    found = _find(files, {"PATH": scoop + r"\shims"})
    assert (found.path, found.source) == (root + r"\bin\bash.exe", "path")


def test_git_in_the_current_directory_is_not_followed() -> None:
    # PATH の相対の項目（.）は探さない。作業ディレクトリに置かれた git.exe から辿らない。
    found = _find({r".\git.exe", r".\bin\bash.exe"}, {"PATH": ".", "PATHEXT": ".EXE"})
    assert found.path is None


def test_registry_install_path() -> None:
    found = _find({r"E:\Git\bin\bash.exe", r"E:\Git\usr\bin\bash.exe"}, registry=[r"E:\Git"])
    assert (found.path, found.source) == (r"E:\Git\bin\bash.exe", "registry")


class _FakeWinreg:
    """``winreg`` の代わり。``table`` は（ハイブ・見え方）→ ``InstallPath``。"""

    HKEY_LOCAL_MACHINE, HKEY_CURRENT_USER = "HKLM", "HKCU"
    KEY_READ, KEY_WOW64_64KEY, KEY_WOW64_32KEY = 0x1, 0x100, 0x200

    def __init__(self, table: dict[tuple[str, int], str]) -> None:
        self.table = table

    @contextmanager
    def OpenKey(self, hive: str, sub_key: str, _reserved: int, access: int) -> Iterator[object]:
        assert sub_key == r"SOFTWARE\GitForWindows" and access & self.KEY_READ
        view = access & (self.KEY_WOW64_64KEY | self.KEY_WOW64_32KEY)
        if (hive, view) not in self.table:
            raise FileNotFoundError(sub_key)
        yield (hive, view)

    def QueryValueEx(self, key: tuple[str, int], name: str) -> tuple[str, int]:
        assert name == "InstallPath"
        return self.table[key], 1


@pytest.mark.parametrize(
    "where",
    [
        ("HKLM", _FakeWinreg.KEY_WOW64_64KEY),
        # 32 ビット版の Git の鍵は、64 ビットの Python の既定の見え方では読めない。
        ("HKLM", _FakeWinreg.KEY_WOW64_32KEY),
        ("HKCU", _FakeWinreg.KEY_WOW64_64KEY),
    ],
)
def test_registry_is_read_in_both_views(
    monkeypatch: pytest.MonkeyPatch, where: tuple[str, int]
) -> None:
    monkeypatch.setitem(sys.modules, "winreg", _FakeWinreg({where: r"E:\Git"}))
    files = {r"E:\Git\bin\bash.exe", r"E:\Git\usr\bin\bash.exe"}
    found = find_git_bash(WINDOWS, {}, exists=lambda p: p in files)
    assert (found.path, found.source) == (r"E:\Git\bin\bash.exe", "registry")


@pytest.mark.parametrize(
    ("environ", "bash"),
    [
        ({"ProgramFiles": r"C:\Program Files"}, BASH),
        # 32 ビットの Python では ProgramFiles が (x86) を指す。64 ビットの入れ先は ProgramW6432。
        ({"ProgramW6432": r"C:\Program Files"}, BASH),
        (
            {"ProgramFiles(x86)": r"C:\Program Files (x86)"},
            r"C:\Program Files (x86)\Git\bin\bash.exe",
        ),
        (
            {"LOCALAPPDATA": r"C:\Users\me\AppData\Local"},
            r"C:\Users\me\AppData\Local\Programs\Git\bin\bash.exe",
        ),
    ],
)
def test_default_install_places(environ: dict[str, str], bash: str) -> None:
    found = _find({bash, _inner(bash)}, environ)
    assert (found.path, found.source) == (bash, "default")


def test_the_setting_is_read_from_the_environment_with_dotenv(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 呼び元が環境を渡さないときは、.env を重ねた環境（os.environ に書かない値も）から読む。
    bash = r"D:\tools\Git\bin\bash.exe"
    files = {bash, _inner(bash), r"D:\tools\Git\cmd\git.exe"}
    monkeypatch.setattr(host_mod, "_settings", {GIT_BASH_ENV: bash})
    monkeypatch.delenv(GIT_BASH_ENV, raising=False)
    found = find_git_bash(WINDOWS, exists=lambda p: p in files, registry=lambda: [])
    assert (found.path, found.source) == (bash, "env")


def test_settings_are_read_through_the_dotenv_view() -> None:
    assert host_mod._settings is environ.ENVIRON


def test_nothing_found() -> None:
    found = _find(set(), {"PATH": r"C:\Windows\System32", "ProgramFiles": r"C:\Program Files"})
    assert (found.path, found.source, found.rejected) == (None, None, None)


def test_an_install_without_its_inner_bash_is_not_used() -> None:
    # bin\bash.exe は usr\bin\bash.exe を起こすだけ。実体が無いと、起こせない失敗に見えない
    files = {BASH, GIT_CMD}
    assert _find(files, {GIT_BASH_ENV: BASH}).rejected == BASH
    assert _find(files, {"PATH": GIT + r"\cmd"}).path is None
    assert _find(files, registry=[GIT]).path is None
    assert _find(files, {"ProgramFiles": r"C:\Program Files"}).path is None
    assert _find(files | {INNER}, {GIT_BASH_ENV: BASH}).path == BASH


def test_a_remembered_git_bash_is_checked_like_a_new_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 覚えた入れ先から Git for Windows の目印が消えたら、覚えたものを使わずに探し直す
    monkeypatch.setattr(shell_mod, "_found_git_bash", {})
    monkeypatch.setattr(shell_mod, "setting", lambda name: BASH)
    files = {BASH, INNER, GIT_CMD}
    assert shell_mod._git_bash(exists=lambda p: p in files).path == BASH
    files.discard(GIT_CMD)
    found = shell_mod._git_bash(exists=lambda p: p in files)
    assert (found.path, found.rejected) == (None, BASH)


def test_a_git_bash_found_in_the_registry_is_remembered_without_markers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # レジストリは目印を求めない。覚えた物にだけ求めると、呼ぶたびに探し直す
    monkeypatch.setattr(shell_mod, "_found_git_bash", {})
    monkeypatch.setattr(shell_mod, "setting", lambda name: "")
    monkeypatch.setenv("PATH", "")
    lookups: list[GitBashLookup] = []
    find = shell_mod.find_git_bash

    def counted(*args: Any, **kwargs: Any) -> GitBashLookup:
        lookups.append(found := find(*args, registry=lambda: [GIT], **kwargs))
        return found

    monkeypatch.setattr(shell_mod, "find_git_bash", counted)
    files = {BASH, INNER}
    for _ in range(3):
        found = shell_mod._git_bash(exists=lambda p: p in files)
        assert (found.path, found.source) == (BASH, "registry")
    assert len(lookups) == 1
    # 入れ先が欠けたら探し直す
    files.discard(INNER)
    assert shell_mod._git_bash(exists=lambda p: p in files).path is None
    assert len(lookups) == 2


# ── 使うシェルの順（Git Bash → PowerShell → cmd → WSL） ──

SYSTEM = r"C:\Windows\System32"
PWSH = r"C:\Program Files\PowerShell\7\pwsh.exe"
CMD = SYSTEM + r"\cmd.exe"
WSL = SYSTEM + r"\wsl.exe"
WINDOWS_ENV = {
    "PATH": SYSTEM + ";" + SYSTEM + r"\WindowsPowerShell\v1.0;" + r"C:\Program Files\PowerShell\7",
    "SystemRoot": r"C:\Windows",
    "ComSpec": CMD,
    "ProgramFiles": r"C:\Program Files",
}


def _shell(files: set[str], environ: dict[str, str] | None = None) -> WindowsShellLookup:
    return find_windows_shell(
        WINDOWS,
        WINDOWS_ENV if environ is None else environ,
        exists=lambda p: p.casefold() in {f.casefold() for f in files},
        registry=lambda: [],
    )


@pytest.mark.parametrize(
    ("files", "kind", "path"),
    [
        pytest.param(
            {BASH, INNER, PWSH, POWERSHELL, CMD, WSL}, "git-bash", BASH, id="git-bash-first"
        ),
        pytest.param({PWSH, POWERSHELL, CMD, WSL}, "powershell", PWSH, id="pwsh-before-5.1"),
        pytest.param({POWERSHELL, CMD, WSL}, "powershell", POWERSHELL, id="powershell-5.1"),
        pytest.param({CMD, WSL}, "cmd", CMD, id="cmd"),
        pytest.param({WSL}, "wsl", WSL, id="wsl-when-nothing-else"),
        pytest.param(set(), None, None, id="nothing"),
    ],
)
def test_windows_shell_order(files: set[str], kind: str | None, path: str | None) -> None:
    found = _shell(files)
    assert (found.kind, found.path, found.rejected) == (kind, path, None)
    assert found.supported is (kind == "git-bash")


def test_windows_shell_without_path_uses_system_root() -> None:
    # PATH が空でも、Windows に標準で入っている場所から探す。ComSpec が相対パスなら使わない。
    env = {"SystemRoot": r"C:\Windows", "ComSpec": "cmd.exe"}
    assert _shell({POWERSHELL, CMD}, env).path == POWERSHELL
    assert _shell({CMD, "cmd.exe"}, env).path == CMD


def test_rejected_git_bash_does_not_fall_back_to_powershell() -> None:
    env = {**WINDOWS_ENV, GIT_BASH_ENV: r"D:\nowhere\bash.exe"}
    found = _shell({BASH, PWSH, CMD}, env)
    assert (found.kind, found.path, found.rejected) == (None, None, r"D:\nowhere\bash.exe")


def test_posix_does_not_look_for_a_windows_shell() -> None:
    def fail(path: str) -> bool:
        raise AssertionError("POSIX does not look for a Windows shell")

    assert find_windows_shell(POSIX, {}, exists=fail) == WindowsShellLookup(None, None)


# ── doctor のシェルの行 ──

runner = CliRunner()


@pytest.fixture
def on_windows(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(startup, "current_host", lambda: WINDOWS)
    with pinned_ui_language("en"):
        yield


def _found(monkeypatch: pytest.MonkeyPatch, lookup: WindowsShellLookup) -> None:
    monkeypatch.setattr(startup, "find_windows_shell", lambda *a, **k: lookup)


@pytest.mark.usefixtures("on_windows")
@pytest.mark.parametrize(
    ("lookup", "status", "words"),
    [
        (WindowsShellLookup("git-bash", BASH), "ok", ["Git Bash", BASH]),
        # 見つけても、まだコマンドを渡さない種類。止めずに、Git Bash の入れ方を添える。
        (WindowsShellLookup("powershell", PWSH), "warn", ["PowerShell", PWSH, "git-scm.com"]),
        (WindowsShellLookup("cmd", CMD), "warn", ["cmd", CMD, "git-scm.com"]),
        (WindowsShellLookup("wsl", WSL), "warn", ["WSL", WSL, "git-scm.com"]),
        (WindowsShellLookup(None, None), "ERROR", ["git-scm.com", GIT_BASH_ENV]),
        (WindowsShellLookup(None, None, r"D:\x\bash.exe"), "ERROR", [r"D:\x\bash.exe"]),
    ],
)
def test_windows_shell_row(
    monkeypatch: pytest.MonkeyPatch, lookup: WindowsShellLookup, status: str, words: list[str]
) -> None:
    _found(monkeypatch, lookup)
    got_status, detail = startup.shell_row()
    assert got_status == status
    assert all(word in detail for word in words), detail


@pytest.mark.usefixtures("on_windows")
def test_windows_without_git_bash_still_starts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Git Bash は必須ではない。起動は止めず、doctor に足りない物を出す。
    _found(monkeypatch, WindowsShellLookup("powershell", PWSH))
    assert runner.invoke(cli_app.app, ["models", "--help"]).exit_code == 0
    result = runner.invoke(cli_app.app, ["doctor", "--cwd", str(tmp_path)])
    shell_rows = [line for line in result.output.splitlines() if "shell" in line]
    assert shell_rows and "warn" in shell_rows[0] and "PowerShell" in shell_rows[0]


def test_posix_doctor_shows_the_shell(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # Windows の実機でも POSIX の行を見る。
    monkeypatch.setattr(startup, "current_host", lambda: POSIX)
    result = runner.invoke(cli_app.app, ["doctor", "--cwd", str(tmp_path)])
    shell_rows = [line for line in result.output.splitlines() if "shell" in line]
    assert shell_rows and "/bin/sh" in shell_rows[0]


def test_posix_doctor_does_not_look_for_a_windows_shell(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*args: object, **kwargs: object) -> None:
        raise AssertionError("POSIX does not look for a Windows shell")

    monkeypatch.setattr(startup, "find_windows_shell", fail)
    assert startup.shell_row(POSIX) == ("ok", "sh (/bin/sh)")
