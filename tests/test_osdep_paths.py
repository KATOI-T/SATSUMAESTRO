"""osdep/paths: モデルに見せるパスと、LSP の URI をパスに直す処理。"""

from __future__ import annotations

from pathlib import PurePosixPath, PureWindowsPath
from types import SimpleNamespace
from urllib.parse import unquote, urlparse

import pytest

from satsumaestro.osdep.host import Host
from satsumaestro.osdep.paths import display, uri_to_path
from satsumaestro.tools.lsp.registry import LanguageServers

WINDOWS = Host("windows", "AMD64")
POSIX = Host("posix", "arm64")


@pytest.mark.parametrize(
    "rel",
    [PurePosixPath("src/a/b.py"), PureWindowsPath(r"src\a\b.py"), PureWindowsPath("src/a/b.py")],
)
def test_display_separates_with_slash_on_every_os(rel: PurePosixPath | PureWindowsPath) -> None:
    assert display(rel) == "src/a/b.py"


def test_display_is_unchanged_on_posix() -> None:
    rel = PurePosixPath("pkg") / "sub dir" / "m.py"
    assert display(rel) == str(rel)


@pytest.mark.parametrize(
    "uri",
    [
        "file:///tmp/a%20b.py",
        "file:///Users/me/proj/%E6%97%A5%E6%9C%AC.py",
        "file://server/share/x.py",
        "file:///C:/x.py",
    ],
)
def test_uri_to_path_is_unchanged_on_posix(uri: str) -> None:
    assert uri_to_path(uri, POSIX) == unquote(urlparse(uri).path)


@pytest.mark.parametrize("host", [POSIX, WINDOWS])
def test_uri_to_path_keeps_other_schemes(host: Host) -> None:
    assert uri_to_path("untitled:Untitled-1", host) == "untitled:Untitled-1"


@pytest.mark.parametrize(
    ("uri", "path"),
    [
        ("file:///C:/proj/a.py", r"C:\proj\a.py"),
        ("file:///c%3A/Users/me/a%20b.py", r"C:\Users\me\a b.py"),
        ("file://localhost/D:/x.py", r"D:\x.py"),
        ("file://server/share/x.py", r"\\server\share\x.py"),
    ],
)
def test_uri_to_path_on_windows(uri: str, path: str) -> None:
    assert uri_to_path(uri, WINDOWS) == path


def test_lsp_shows_paths_with_slashes_inside_and_outside_the_root() -> None:
    servers = SimpleNamespace(root=PureWindowsPath("C:/proj"))
    assert LanguageServers._rel(servers, PureWindowsPath(r"C:\proj\src\a.py")) == "src/a.py"
    assert LanguageServers._rel(servers, PureWindowsPath(r"C:\other\x.py")) == "C:/other/x.py"
