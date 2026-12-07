"""Smart App Control が止める .exe の代わりの .cmd と、利用者の PATH（偽の登録簿で回す）。"""

from __future__ import annotations

import io
from pathlib import Path

import pytest
from rich.console import Console
from typer.testing import CliRunner

from satsumaestro.cli import app as cli_app
from satsumaestro.cli.launcher import run_install_launcher
from satsumaestro.i18n.text import pinned_ui_language
from satsumaestro.osdep.host import Host
from satsumaestro.osdep.launcher import (
    LAUNCHER_ENTRY,
    LauncherError,
    first_on_path,
    install_launchers,
    is_ours,
    launcher_line,
    remove_launchers,
    shadowing_files,
    with_launcher_first,
    without_launcher,
)

WINDOWS = Host("windows", "AMD64")
POSIX = Host("posix", "arm64")
ENV = {
    "USERPROFILE": r"C:\Users\me",
    "APPDATA": r"C:\Users\me\AppData\Roaming",
    "LOCALAPPDATA": r"C:\Users\me\AppData\Local",
}
TOOL_PYTHON = r"C:\Users\me\AppData\Roaming\uv\tools\satsumaestro\Scripts\python.exe"


def no_short_name(path: str) -> str | None:
    return None


class FakeUserPath:
    def __init__(self, value: str | None) -> None:
        self.value = value
        self.writes = 0

    def read(self) -> str | None:
        return self.value

    def write(self, value: str) -> None:
        self.value = value
        self.writes += 1


# --- .cmd の中身


def test_the_line_names_the_tool_python_through_the_longest_variable() -> None:
    line = launcher_line(TOOL_PYTHON, ENV, no_short_name)
    assert (
        line == '@"%APPDATA%\\uv\\tools\\satsumaestro\\Scripts\\python.exe" -m satsumaestro %*\r\n'
    )
    assert is_ours(line)


def test_the_variable_must_end_at_a_folder_boundary() -> None:
    line = launcher_line(
        r"C:\Users\me2\py\python.exe", {"USERPROFILE": r"C:\Users\me"}, no_short_name
    )
    assert line.startswith('@"C:\\Users\\me2\\py\\python.exe"')


def test_the_prefix_is_matched_without_case() -> None:
    line = launcher_line(
        r"c:\users\ME\py\python.exe", {"userprofile": r"C:\Users\me\\"}, no_short_name
    )
    assert line.startswith('@"%USERPROFILE%\\py\\python.exe"')


def test_a_percent_in_the_path_is_doubled() -> None:
    line = launcher_line(r"D:\100%\python.exe", ENV, no_short_name)
    assert line.startswith('@"D:\\100%%\\python.exe"')
    line = launcher_line(r"C:\Users\me\a%b\python.exe", ENV, no_short_name)
    assert line.startswith('@"%USERPROFILE%\\a%%b\\python.exe"')


def test_a_user_name_outside_ascii_stays_in_the_variable() -> None:
    env = {"USERPROFILE": "C:\\Users\\加藤", "APPDATA": "C:\\Users\\加藤\\AppData\\Roaming"}
    line = launcher_line("C:\\Users\\加藤\\AppData\\Roaming\\uv\\python.exe", env, no_short_name)
    assert line.isascii() and line.startswith('@"%APPDATA%\\uv\\python.exe"')


def test_other_non_ascii_paths_use_the_short_name() -> None:
    line = launcher_line("D:\\道具\\python.exe", ENV, lambda p: "D:\\9C8D~1\\python.exe")
    assert line.startswith('@"D:\\9C8D~1\\python.exe"')


@pytest.mark.parametrize("short", [None, "D:\\道具\\python.exe"])
def test_without_an_ascii_short_name_there_is_no_line(short: str | None) -> None:
    with pytest.raises(LauncherError) as caught:
        launcher_line("D:\\道具\\python.exe", ENV, lambda p: short)
    assert caught.value.reason == "not_ascii"
    assert caught.value.path == "D:\\道具\\python.exe"


@pytest.mark.parametrize(
    "text",
    [
        "@echo off\r\n",
        '@"C:\\py.exe" -m other %*\r\n',
        '@"C:\\py.exe" -m satsumaestro %*\r\nrem x\r\n',
    ],
)
def test_other_files_are_not_ours(text: str) -> None:
    assert not is_ours(text)


# --- 利用者の PATH


def test_the_folder_goes_first() -> None:
    value = r"C:\Users\me\.local\bin;C:\tools"
    assert with_launcher_first(value, ENV) == LAUNCHER_ENTRY + ";" + value
    assert with_launcher_first(None, ENV) == LAUNCHER_ENTRY
    assert with_launcher_first("", ENV) == LAUNCHER_ENTRY


def test_an_existing_entry_in_any_form_moves_to_the_front() -> None:
    value = r"C:\Users\me\.local\bin;c:\users\me\appdata\local\SATSUMAESTRO\bin\;C:\tools"
    assert with_launcher_first(value, ENV) == LAUNCHER_ENTRY + r";C:\Users\me\.local\bin;C:\tools"


def test_a_path_with_the_folder_first_is_left_as_it_is() -> None:
    value = LAUNCHER_ENTRY + r";;C:\tools;"
    assert with_launcher_first(value, ENV) == value
    expanded = r"C:\Users\me\AppData\Local\satsumaestro\bin;C:\tools"
    assert with_launcher_first(expanded, ENV) == expanded


def test_a_second_copy_after_the_first_is_dropped() -> None:
    value = LAUNCHER_ENTRY + r";C:\tools;" + LAUNCHER_ENTRY
    assert with_launcher_first(value, ENV) == LAUNCHER_ENTRY + r";C:\tools"


def test_removing_drops_every_copy_and_keeps_a_path_without_it() -> None:
    value = r"C:\a;" + LAUNCHER_ENTRY + r";C:\Users\me\AppData\Local\satsumaestro\bin"
    assert without_launcher(value, ENV) == r"C:\a"
    assert without_launcher(r"C:\a;;C:\b", ENV) == r"C:\a;;C:\b"
    assert without_launcher(None, ENV) == ""


def test_the_folder_order_comes_before_pathext() -> None:
    files = {r"C:\first\stro.cmd", r"C:\second\stro.exe", r"C:\first\stro.bat"}
    found = first_on_path("stro", [r"C:\second", r"C:\first"], ".EXE;.BAT;.CMD", files.__contains__)
    assert found == r"C:\second\stro.exe"
    found = first_on_path("stro", [r"C:\first"], ".COM;.EXE;.BAT;.CMD", files.__contains__)
    assert found == r"C:\first\stro.bat"
    assert first_on_path("stro", [r"C:\none"], ".EXE", files.__contains__) is None


# --- 置く・外す（一時のディレクトリ）


def _env(tmp_path: Path) -> dict[str, str]:
    return {**ENV, "LOCALAPPDATA": str(tmp_path)}


def test_installing_writes_three_ascii_files_and_puts_the_folder_first(tmp_path: Path) -> None:
    user = FakeUserPath(r"C:\Users\me\.local\bin")
    result = install_launchers(TOOL_PYTHON, _env(tmp_path), user, no_short_name)
    folder = tmp_path / "satsumaestro" / "bin"
    assert result.folder == folder and result.path_changed
    assert sorted(p.name for p in result.files) == ["satsuma.cmd", "satsumaestro.cmd", "stro.cmd"]
    for path in result.files:
        data = path.read_bytes()
        assert data.endswith(b" -m satsumaestro %*\r\n") and data.isascii()
    assert user.value == LAUNCHER_ENTRY + r";C:\Users\me\.local\bin"


def test_installing_again_rewrites_the_files_but_not_the_path(tmp_path: Path) -> None:
    user = FakeUserPath(None)
    install_launchers(TOOL_PYTHON, _env(tmp_path), user, no_short_name)
    again = install_launchers(r"D:\py\python.exe", _env(tmp_path), user, no_short_name)
    assert not again.path_changed and user.writes == 1
    assert (again.folder / "stro.cmd").read_bytes().startswith(b'@"D:\\py\\python.exe"')


def test_removing_leaves_files_it_did_not_write(tmp_path: Path) -> None:
    user = FakeUserPath(r"C:\a")
    installed = install_launchers(TOOL_PYTHON, _env(tmp_path), user, no_short_name)
    (installed.folder / "stro.cmd").write_text("@echo mine\r\n")
    removed = remove_launchers(_env(tmp_path), user)
    assert sorted(p.name for p in removed.files) == ["satsuma.cmd", "satsumaestro.cmd"]
    assert [p.name for p in removed.kept] == ["stro.cmd"]
    assert removed.path_changed and user.value == r"C:\a"
    assert (installed.folder / "stro.cmd").exists()


def test_removing_everything_removes_the_empty_folder(tmp_path: Path) -> None:
    user = FakeUserPath(None)
    installed = install_launchers(TOOL_PYTHON, _env(tmp_path), user, no_short_name)
    removed = remove_launchers(_env(tmp_path), user)
    assert len(removed.files) == 3 and not installed.folder.exists()
    again = remove_launchers(_env(tmp_path), user)
    assert again.files == () and not again.path_changed


def test_without_localappdata_there_is_no_folder() -> None:
    with pytest.raises(LauncherError) as caught:
        install_launchers(
            TOOL_PYTHON, {"USERPROFILE": r"C:\Users\me"}, FakeUserPath(None), no_short_name
        )
    assert caught.value.reason == "no_localappdata"


def test_an_exe_earlier_on_the_system_path_is_reported() -> None:
    folder = Path(r"C:\L\satsumaestro\bin")
    files = {r"C:\uvbin\stro.exe", rf"{folder}\stro.cmd", rf"{folder}\satsuma.cmd"}
    env = {**ENV, "LOCALAPPDATA": r"C:\L"}
    found = shadowing_files(folder, env, r"C:\uvbin", LAUNCHER_ENTRY, files.__contains__)
    assert found == [("stro", r"C:\uvbin\stro.exe")]


# --- コマンド


def _run(
    tmp_path: Path, *, remove: bool = False, system: str = "", host: Host = WINDOWS
) -> tuple[int, str, FakeUserPath]:
    out = io.StringIO()
    user = FakeUserPath(r"C:\Users\me\.local\bin")
    env = _env(tmp_path)
    files = {r"C:\Users\me\.local\bin\stro.exe", r"C:\uvbin\satsuma.exe"}
    files |= {
        f"{tmp_path}\\satsumaestro\\bin\\{n}.cmd" for n in ("satsumaestro", "satsuma", "stro")
    }
    with pinned_ui_language("en"):
        code = run_install_launcher(
            Console(file=out, width=300),
            remove=remove,
            host=host,
            env=env,
            user_path=user,
            python=TOOL_PYTHON,
            short_name=no_short_name,
            machine_path=lambda: system,
            exists=files.__contains__,
        )
    return code, out.getvalue(), user


def test_the_command_reports_what_it_did(tmp_path: Path) -> None:
    code, out, user = _run(tmp_path)
    assert code == 0
    assert "Wrote satsumaestro.cmd, satsuma.cmd, stro.cmd to" in out
    assert f"Each runs {TOOL_PYTHON} -m satsumaestro" in out
    assert f"Put {LAUNCHER_ENTRY} first on your user PATH." in out
    assert "Open a new terminal" in out and "still starts" not in out
    assert user.value is not None and user.value.startswith(LAUNCHER_ENTRY + ";")


def test_the_command_warns_when_the_system_path_wins(tmp_path: Path) -> None:
    code, out, _user = _run(tmp_path, system=r"C:\uvbin")
    assert code == 0
    assert r"satsuma still starts C:\uvbin\satsuma.exe" in out
    assert "stro still starts" not in out


def test_the_command_removes(tmp_path: Path) -> None:
    _run(tmp_path)
    code, out, _user = _run(tmp_path, remove=True)
    assert code == 0 and "Removed satsumaestro.cmd, satsuma.cmd, stro.cmd from" in out
    assert f"{LAUNCHER_ENTRY} was not on your user PATH." in out


def test_the_command_is_only_for_windows(tmp_path: Path) -> None:
    code, out, user = _run(tmp_path, host=POSIX)
    assert code == 1 and "only for Windows" in out
    assert user.writes == 0 and not (tmp_path / "satsumaestro").exists()


def test_the_command_reports_a_path_it_cannot_write(tmp_path: Path) -> None:
    out = io.StringIO()
    with pinned_ui_language("en"):
        code = run_install_launcher(
            Console(file=out, width=300),
            remove=False,
            host=WINDOWS,
            env=_env(tmp_path),
            user_path=FakeUserPath(None),
            python="D:\\道具\\python.exe",
            short_name=no_short_name,
            machine_path=lambda: "",
            exists=lambda p: False,
        )
    assert code == 1 and "has characters that a .cmd file cannot hold" in out.getvalue()


def test_the_cli_has_the_command(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, bool] = {}

    def fake(console: Console, *, remove: bool) -> int:
        seen["remove"] = remove
        return 0

    monkeypatch.setattr(cli_app, "run_install_launcher", fake)
    result = CliRunner().invoke(cli_app.app, ["install-launcher", "--remove"])
    assert result.exit_code == 0 and seen == {"remove": True}
