"""在るのに読めない設定ファイルでは、生の例外でなく、ファイルと理由を添えて止まる。"""

from __future__ import annotations

import io
import json
import os
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from rich.console import Console
from typer.testing import CliRunner

import satsumaestro.cli.app as cli_app
from satsumaestro.config.loader import ConfigLoader, save_screen_language
from satsumaestro.i18n.state import LanguageState
from satsumaestro.util.errors import ConfigError

_CANNOT_READ = "設定ファイルを読めない"
_NOT_UTF8 = "設定ファイルが UTF-8 のテキストでない"
_PROJECT_FILES = [".satsuma.json", ".satsuma/settings.json", ".satsuma/settings.local.json"]
_real_permissions = pytest.mark.skipif(
    sys.platform == "win32" or getattr(os, "geteuid", lambda: 1)() == 0,
    reason="権限で読めなくできる OS と利用者で確かめる",
)


def _user_settings() -> Path:
    return Path(os.environ["SATSUMA_CONFIG_HOME"]) / "settings.json"


def _write(path: Path, data: dict[str, Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def _refuse(monkeypatch: pytest.MonkeyPatch, method: str, target: Path) -> None:
    """``target`` への ``Path`` の ``method`` を、OS に拒まれたときと同じ例外にする。"""
    real = getattr(Path, method)

    def refused(self: Path, *args: Any, **kwargs: Any) -> Any:
        if self == target:
            raise PermissionError(13, "Permission denied", str(self))
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, method, refused)


@pytest.fixture
def lock() -> Iterator[Callable[[Path], Path]]:
    """パスの権限をすべて外す関数（テストの後で権限を戻す）。"""
    locked: list[tuple[Path, int]] = []

    def apply(path: Path) -> Path:
        locked.append((path, path.stat().st_mode))
        path.chmod(0)
        return path

    yield apply
    for path, mode in reversed(locked):
        path.chmod(mode)


def _error(cwd: Path, *, trusted: bool) -> str:
    with pytest.raises(ConfigError) as caught:
        ConfigLoader(cwd, trusted=trusted).load()
    return str(caught.value)


def test_a_user_settings_file_that_cannot_be_read_is_named_with_the_reason(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    path = _write(_user_settings(), {"language": {"ui": "ja"}})
    _refuse(monkeypatch, "read_text", path)

    error = _error(tmp_path, trusted=False)

    assert _CANNOT_READ in error
    assert str(path) in error and "Permission denied" in error


@pytest.mark.parametrize("relative", _PROJECT_FILES)
def test_a_project_settings_file_that_cannot_be_read_stops_a_trusted_directory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, relative: str
) -> None:
    path = _write(tmp_path / relative, {"language": {"ui": "ja"}})
    _refuse(monkeypatch, "read_text", path)

    error = _error(tmp_path, trusted=True)

    assert _CANNOT_READ in error and str(path) in error
    assert ConfigLoader(tmp_path, trusted=False).load().language.ui is None


def test_a_settings_folder_that_cannot_be_entered_is_not_taken_as_no_settings(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    path = _write(tmp_path / ".satsuma" / "settings.json", {"language": {"ui": "ja"}})
    _refuse(monkeypatch, "stat", path)

    error = _error(tmp_path, trusted=True)

    assert _CANNOT_READ in error
    assert str(path) in error and "Permission denied" in error


@pytest.mark.parametrize("relative", ["", *_PROJECT_FILES])
def test_a_settings_file_that_is_not_utf8_is_named(tmp_path: Path, relative: str) -> None:
    path = tmp_path / relative if relative else _user_settings()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes('{"language": {"ui": "ja"}}'.encode("utf-16"))

    error = _error(tmp_path, trusted=True)

    assert _NOT_UTF8 in error and str(path) in error


@pytest.mark.parametrize("into_environ", [True, False])
def test_a_dotenv_that_is_not_utf8_stops_a_trusted_directory(
    tmp_path: Path, into_environ: bool
) -> None:
    _write(_user_settings(), {"dotenv": {"into_environ": into_environ}})
    dotenv = tmp_path / ".env"
    dotenv.write_bytes("OLLAMA_MODEL=x\n".encode("utf-16"))

    error = _error(tmp_path, trusted=True)

    assert _NOT_UTF8 in error and str(dotenv) in error
    assert ConfigLoader(tmp_path, trusted=False).load().provider.default_model == ""


@_real_permissions
@pytest.mark.parametrize("relative", ["", *_PROJECT_FILES, ".env"])
def test_a_file_without_read_permission_is_named_with_the_reason(
    tmp_path: Path, lock: Callable[[Path], Path], relative: str
) -> None:
    path = tmp_path / relative if relative else _user_settings()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{}" if path.suffix == ".json" else "OLLAMA_MODEL=x\n", encoding="utf-8")
    lock(path)

    error = _error(tmp_path, trusted=True)

    assert _CANNOT_READ in error
    assert str(path) in error and "Permission denied" in error


@_real_permissions
@pytest.mark.parametrize("project", [True, False])
def test_a_folder_without_permission_is_named_with_the_reason(
    tmp_path: Path, lock: Callable[[Path], Path], project: bool
) -> None:
    path = tmp_path / ".satsuma" / "settings.json" if project else _user_settings()
    _write(path, {"language": {"ui": "ja"}})
    lock(path.parent)

    error = _error(tmp_path, trusted=True)

    assert _CANNOT_READ in error
    assert str(path) in error and "Permission denied" in error


@pytest.mark.parametrize(
    "args",
    [
        ["config", "show"],
        ["doctor"],
        ["prompt", "1+1"],
        ["repl"],
        ["mcp", "list"],
        ["rag", "stats"],
    ],
)
def test_the_commands_stop_with_the_file_and_the_reason(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, args: list[str]
) -> None:
    path = _write(_user_settings(), {})
    _refuse(monkeypatch, "read_text", path)
    console = Console(record=True, width=400, file=io.StringIO())
    monkeypatch.setattr(cli_app, "_console", console)

    result = CliRunner().invoke(cli_app.app, [*args, "--cwd", str(tmp_path), "--trust"])

    shown = result.output + console.export_text()
    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)
    assert _CANNOT_READ in shown
    assert str(path) in shown and "Permission denied" in shown


def test_a_turn_starts_when_the_settings_can_no_longer_be_read(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    path = _write(_user_settings(), {"language": {"mode": "fixed", "fixed": "ja"}})
    loader = ConfigLoader(tmp_path, trusted=False)
    language = LanguageState.from_config(loader.load().language)
    language.watch(loader.load_language)
    _refuse(monkeypatch, "read_text", path)

    assert language.begin_turn("hello") == "ja"


def test_a_settings_file_that_cannot_be_read_is_not_written_over(tmp_path: Path) -> None:
    path = _user_settings()
    before = '{"provider": {"default_model": "m"}}'.encode("utf-16")
    path.write_bytes(before)

    with pytest.raises(ConfigError, match=_NOT_UTF8):
        save_screen_language("ja")

    assert path.read_bytes() == before


def test_the_loader_does_not_look_for_files_with_is_file(repo_root: Path) -> None:
    """``Path.is_file`` は入れないフォルダの中を、Python の版によって例外にも偽にもする。"""
    source = (repo_root / "satsumaestro" / "config" / "loader.py").read_text(encoding="utf-8")

    assert ".is_file()" not in source
