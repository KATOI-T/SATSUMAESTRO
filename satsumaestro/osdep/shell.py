"""bash ツールとフックがコマンドを渡すシェルと、起動の引数。Windows で使えるシェルの探し方。"""

from __future__ import annotations

import importlib
import ntpath
import os
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import PureWindowsPath
from typing import Any, Literal

from satsumaestro.osdep.host import Host, current_host, setting
from satsumaestro.osdep.process import path_candidates

Dialect = Literal["posix"]

# Git for Windows を既定でない場所に入れたときに、bash.exe を指す設定
GIT_BASH_ENV = "SATSUMA_GIT_BASH_PATH"
GIT_FOR_WINDOWS_URL = "https://git-scm.com/download/win"
GitBashSource = Literal["env", "path", "registry", "default"]

WindowsShellKind = Literal["git-bash", "powershell", "cmd", "wsl"]
# 見つけてもコマンドを渡さない種類は doctor に出すだけ
SUPPORTED_WINDOWS_SHELLS: frozenset[WindowsShellKind] = frozenset({"git-bash"})
WINDOWS_SHELL_NAMES: Mapping[WindowsShellKind, str] = {
    "git-bash": "Git Bash",
    "powershell": "PowerShell",
    "cmd": "cmd",
    "wsl": "WSL",
}


class ShellNotFoundError(FileNotFoundError):
    """コマンドを渡すシェルが見つからない。"""


@dataclass(frozen=True)
class Shell:
    """``executable`` は絶対パス、``name`` はモデルと画面に出す名前。"""

    executable: str
    dialect: Dialect
    name: str

    def argv(self, command: str) -> list[str]:
        """``command`` をこのシェルで実行する引数の列。"""
        return [self.executable, "-c", command]


POSIX_SHELL = Shell("/bin/sh", "posix", "sh")


def current_shell(host: Host | None = None) -> Shell:
    """``host`` でコマンドを渡すシェル（Windows はまだ返さない）。"""
    if (host or current_host()).is_windows:
        raise ShellNotFoundError("Git Bash was not found")
    return POSIX_SHELL


@dataclass(frozen=True)
class GitBashLookup:
    """見つけた ``bin\\bash.exe`` と見つけた所。``rejected`` は設定で指したが使えないパス。"""

    path: str | None
    source: GitBashSource | None
    rejected: str | None = None


def find_git_bash(
    host: Host | None = None,
    environ: Mapping[str, str] | None = None,
    *,
    exists: Callable[[str], bool] = os.path.isfile,
    registry: Callable[[], Iterable[str]] | None = None,
) -> GitBashLookup:
    """Windows の Git Bash を、設定 → PATH の git.exe → レジストリ → 既定の入れ先の順に探す。"""
    if not (host or current_host()).is_windows:
        return GitBashLookup(None, None)
    env = os.environ if environ is None else environ
    written = setting(GIT_BASH_ENV) if environ is None else env.get(GIT_BASH_ENV, "")
    configured = written.strip().strip('"')
    if configured:
        # 指した場所が使えなければ、ほかに落とさずに返す（指定の誤りに気づけるように）
        if _configured_git_bash(configured, exists):
            return GitBashLookup(configured, "env")
        return GitBashLookup(None, "env", configured)
    # PATH の絶対パスの項目だけを見る（作業場所に置かれた git.exe から辿らない）
    for git in path_candidates("git.exe", env.get("PATH", ""), ""):
        if exists(git) and (bash := _bash_for_git(ntpath.dirname(git), exists)):
            return GitBashLookup(bash, "path")
    for root in (registry or _registry_install_paths)():
        if _usable(bash := ntpath.join(root, "bin", "bash.exe"), exists):
            return GitBashLookup(bash, "registry")
    # ProgramW6432 は 64 ビットの入れ先（32 ビットの Python では ProgramFiles が (x86) を指す）
    places: tuple[tuple[str, tuple[str, ...]], ...] = (
        ("ProgramFiles", ()),
        ("ProgramW6432", ()),
        ("ProgramFiles(x86)", ()),
        ("LOCALAPPDATA", ("Programs",)),
    )
    for name, tail in places:
        base = env.get(name, "")
        if base and _usable(bash := ntpath.join(base, *tail, "Git", "bin", "bash.exe"), exists):
            return GitBashLookup(bash, "default")
    return GitBashLookup(None, None)


@dataclass(frozen=True)
class WindowsShellLookup:
    """使える順で最初に見つかったシェル。``rejected`` は設定で指したが使えない Git Bash。"""

    kind: WindowsShellKind | None
    path: str | None
    rejected: str | None = None

    @property
    def supported(self) -> bool:
        return self.kind in SUPPORTED_WINDOWS_SHELLS


def find_windows_shell(
    host: Host | None = None,
    environ: Mapping[str, str] | None = None,
    *,
    exists: Callable[[str], bool] = os.path.isfile,
    registry: Callable[[], Iterable[str]] | None = None,
) -> WindowsShellLookup:
    """Windows のシェルを Git Bash → PowerShell → cmd → WSL の順に探す（POSIX は空の結果）。"""
    host = host or current_host()
    if not host.is_windows:
        return WindowsShellLookup(None, None)
    git = find_git_bash(host, environ, exists=exists, registry=registry)
    if git.path is not None:
        return WindowsShellLookup("git-bash", git.path)
    if git.rejected is not None:
        return WindowsShellLookup(None, None, git.rejected)
    env = os.environ if environ is None else environ
    path = env.get("PATH", "")
    comspec = env.get("ComSpec", "").strip().strip('"')
    given_cmd = [comspec] if comspec and PureWindowsPath(comspec).is_absolute() else []
    order: tuple[tuple[WindowsShellKind, list[str]], ...] = (
        # PowerShell 7（pwsh）を先に。5.1 は Windows に標準で入っている
        (
            "powershell",
            path_candidates("pwsh.exe", path, "")
            + path_candidates("powershell.exe", path, "")
            + _system_root(env, "WindowsPowerShell", "v1.0", "powershell.exe"),
        ),
        ("cmd", given_cmd + _system_root(env, "cmd.exe")),
        ("wsl", path_candidates("wsl.exe", path, "") + _system_root(env, "wsl.exe")),
    )
    for kind, candidates in order:
        for candidate in candidates:
            if exists(candidate):
                return WindowsShellLookup(kind, candidate)
    return WindowsShellLookup(None, None)


def _system_root(env: Mapping[str, str], *parts: str) -> list[str]:
    """``%SystemRoot%\\System32`` の下のパス（SystemRoot が絶対パスのときだけ）。"""
    root = env.get("SystemRoot", "")
    if not root or not PureWindowsPath(root).is_absolute():
        return []
    return [ntpath.join(root, "System32", *parts)]


def _configured_git_bash(path: str, exists: Callable[[str], bool]) -> bool:
    """設定で指した ``path`` が、Git for Windows の入れ先の ``bin\\bash.exe`` か。"""
    # 相対パス（ドライブ相対・根相対も）は作業場所から読まれ得るので受けない
    if not PureWindowsPath(path).is_absolute():
        return False
    bin_dir = ntpath.dirname(path)
    names = ntpath.basename(path).casefold(), ntpath.basename(bin_dir).casefold()
    if names != ("bash.exe", "bin"):
        return False
    return _git_for_windows_bash(ntpath.dirname(bin_dir), exists) is not None


def _bash_for_git(directory: str, exists: Callable[[str], bool]) -> str | None:
    """PATH の ``git.exe`` がある ``directory`` から、同じ Git for Windows の bash を探す。"""
    # <Git>\cmd からも <Git>\mingw64\bin からも、上へ 3 段までで <Git> に着く
    here = directory
    for _ in range(4):
        if bash := _git_for_windows_bash(here, exists):
            return bash
        parent = ntpath.dirname(here)
        if parent == here:
            break
        here = parent
    # scoop は PATH に shim だけを置く。実体は <scoop>\apps\git\current
    if ntpath.basename(directory).casefold() == "shims":
        scoop_git = ntpath.join(ntpath.dirname(directory), "apps", "git", "current")
        return _git_for_windows_bash(scoop_git, exists)
    return None


def _git_for_windows_bash(root: str, exists: Callable[[str], bool]) -> str | None:
    """``root`` が Git for Windows の入れ先なら、その ``bin\\bash.exe``。"""
    bash = ntpath.join(root, "bin", "bash.exe")
    if not _usable(bash, exists):
        return None
    # Cygwin・MSYS2 の bash とは、Git for Windows だけが持つ物で見分ける
    markers = (ntpath.join(root, "cmd", "git.exe"), ntpath.join(root, "git-bash.exe"))
    return bash if any(exists(marker) for marker in markers) else None


def _usable(bash: str, exists: Callable[[str], bool]) -> bool:
    return exists(bash) and not _is_wsl_launcher(bash)


def _is_wsl_launcher(path: str) -> bool:
    # System32・WindowsApps の bash.exe は WSL の入口で、パスの読み方が Git Bash と違う
    return ntpath.basename(ntpath.dirname(path)).casefold() in {
        "system32",
        "sysnative",
        "windowsapps",
    }


def _registry_install_paths() -> list[str]:
    """レジストリの Git for Windows の入れ先（64 ビットと 32 ビットの両方の見え方で読む）。"""
    try:
        winreg: Any = importlib.import_module("winreg")
    except ImportError:
        return []
    paths: list[str] = []
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            access = winreg.KEY_READ | view
            try:
                with winreg.OpenKey(hive, r"SOFTWARE\GitForWindows", 0, access) as key:
                    value, _kind = winreg.QueryValueEx(key, "InstallPath")
            except OSError:
                continue
            if isinstance(value, str) and value and value not in paths:
                paths.append(value)
    return paths
