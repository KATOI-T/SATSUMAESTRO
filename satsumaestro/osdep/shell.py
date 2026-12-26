"""bash ツールとフックがコマンドを渡すシェルと、起動の引数。Windows で使えるシェルの探し方。"""

from __future__ import annotations

import ctypes
import importlib
import ntpath
import os
import posixpath
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import PureWindowsPath
from typing import Any, Literal

from satsumaestro.osdep.host import Host, current_host, setting
from satsumaestro.osdep.paths import msys_to_windows
from satsumaestro.osdep.process import path_candidates

Dialect = Literal["posix"]

# Git for Windows を既定でない場所に入れたときに、bash.exe を指す設定
GIT_BASH_ENV = "SATSUMA_GIT_BASH_PATH"
GIT_FOR_WINDOWS_URL = "https://git-scm.com/download/win"
WINDOWS_HOST = Host("windows")
GitBashSource = Literal["env", "path", "registry", "default"]
# 引数に載せると、Git Bash がコマンドラインを分け直すときに逆斜線の並びが縮み、長い文は切れる
COMMAND_ENV = "SATSUMA_BASH_COMMAND"
# 本文を位置引数に移して変数を消してから動かす。外側は --posix で BASH_ENV を読ませない
_RUN_COMMAND_ENV = f'set -- "${COMMAND_ENV}"; unset {COMMAND_ENV}; exec "$BASH" -c "$1"'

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
    """``executable`` は絶対パス、``name`` は画面の名前、``root`` はシェルが ``/`` と読む場所。"""

    executable: str
    dialect: Dialect
    name: str
    root: str = "/"
    # 本文を引数でなく環境変数 COMMAND_ENV で渡すか
    command_in_env: bool = False

    def launch(self, command: str, env: Mapping[str, str]) -> tuple[list[str], Mapping[str, str]]:
        """``command`` をこのシェルで実行する引数の列と、子に渡す環境。"""
        if not self.command_in_env:
            return [self.executable, "-c", command], env
        # Windows の環境は名前の大小を区別しないので、同じ名前の別の書き方を残さない
        child = {k: v for k, v in env.items() if k.upper() != COMMAND_ENV}
        child[COMMAND_ENV] = command
        return [self.executable, "--posix", "-c", _RUN_COMMAND_ENV], child


POSIX_SHELL = Shell("/bin/sh", "posix", "sh")

# 見つけた Git Bash（設定と PATH の組ごと）。呼び出しのたびにファイルとレジストリを探さない
_found_git_bash: dict[tuple[str, str], GitBashLookup] = {}
# GetWindowsDirectoryW に渡す枠の文字数
_MAX_PATH = 260


def current_shell(host: Host | None = None) -> Shell:
    """``host`` でコマンドを渡すシェル（POSIX は ``/bin/sh``、Windows は Git Bash）。"""
    if not (host or current_host()).is_windows:
        return POSIX_SHELL
    found = _git_bash()
    if found.path is None:
        raise ShellNotFoundError(_no_git_bash_reason(found))
    return git_bash_shell(found.path)


def _git_bash(exists: Callable[[str], bool] = os.path.isfile) -> GitBashLookup:
    """Windows の Git Bash（見つけたものは覚え、入れ先が欠けたら探し直す）。"""
    key = (setting(GIT_BASH_ENV), os.environ.get("PATH", ""))
    known = _found_git_bash.get(key)
    if known is not None and _still_found(known, exists):
        return known
    found = find_git_bash(WINDOWS_HOST, exists=exists)
    if found.path is not None:
        _found_git_bash[key] = found
    return found


def _still_found(found: GitBashLookup, exists: Callable[[str], bool]) -> bool:
    """覚えた ``found`` が、見つけた所で求めた確かめを今も通るか。"""
    path = found.path or ""
    # レジストリと既定の入れ先は Git for Windows の物と分かっているので、目印を求めない
    if found.source in ("registry", "default"):
        return _usable(path, exists)
    return _git_for_windows_bash(_install_root(path), exists) is not None


def git_bash_shell(path: str) -> Shell:
    """``path``（Git for Windows の ``bin\\bash.exe``）で動かす Git Bash（根は Git の入れ先）。"""
    return Shell(path, "posix", "Git Bash", _install_root(path), command_in_env=True)


def _install_root(bash: str) -> str:
    """``<入れ先>\\bin\\bash.exe`` の入れ先。"""
    return ntpath.dirname(ntpath.dirname(bash))


def shell_root(host: Host | None = None) -> str | None:
    """シェルが ``/`` と読む場所（POSIX は ``/``、Windows は Git の入れ先。無ければ None）。"""
    if not (host or current_host()).is_windows:
        return POSIX_SHELL.root
    path = _git_bash().path
    return None if path is None else git_bash_shell(path).root


def host_path(word: str, host: Host | None = None) -> str:
    """シェルの引数に書かれたパスを OS が読む形にする（Windows は Git Bash の読み方で写す）。"""
    # Git Bash が無いときは /c/x の形だけを写す（コマンドは動かないので、ほかは書かれたまま）
    if not (host or current_host()).is_windows or not word.startswith("/"):
        return word
    return msys_to_windows(word, root=shell_root(WINDOWS_HOST), temp=shell_temp(WINDOWS_HOST))


def shell_temp(host: Host | None = None) -> str | None:
    """シェルが ``/tmp`` と読む場所（Windows の Git Bash だけ。ほかは None）。"""
    if not (host or current_host()).is_windows:
        return None
    # Git Bash の /tmp は GetTempPathW の場所（TMP → TEMP → USERPROFILE → Windows のフォルダ）
    names = ("TMP", "TEMP", "USERPROFILE")
    temp = next((value for name in names if (value := os.environ.get(name))), None)
    return temp or _windows_directory()


def child_homes(env: Mapping[str, str], host: Host | None = None) -> list[str] | None:
    """``env`` のシェルのコマンドが ``HOME`` として読みうる値（決められなければ ``None``）。"""
    if "HOME" in env:
        return [env["HOME"]]
    if not (host or current_host()).is_windows:
        return []
    # Git Bash sets a missing HOME from HOMEDRIVE with HOMEPATH, if both are set, or USERPROFILE
    both = "HOMEDRIVE" in env and "HOMEPATH" in env
    drive_home = env["HOMEDRIVE"] + env["HOMEPATH"] if both else ""
    homes = [home for home in (drive_home, env.get("USERPROFILE", "")) if home]
    # With none named it takes the home of the user's account, which is not known here
    return homes or None


# Git Bash が名前だけで起こせる実行ファイルの拡張子（rm と rm.exe は同じ物）
_EXECUTABLE_SUFFIXES = (".exe", ".com", ".bat", ".cmd")
# Windows でだけ、後ろの引数をコマンドとして起こす包み（winpty は Git for Windows に付く）
_WINDOWS_WRAPPERS = frozenset({"winpty"})


def command_name(word: str, host: Host | None = None) -> str:
    """コマンドの語のプログラム名（POSIX は basename のまま。Windows は ``\\`` でも切る）。"""
    host = host or current_host()
    if not host.is_windows:
        return posixpath.basename(word)
    return program_name(ntpath.basename(word), host)


def program_name(name: str, host: Host | None = None) -> str:
    """ディレクトリを外した ``name`` が起こすプログラムの名前（POSIX はそのまま）。"""
    if not (host or current_host()).is_windows:
        return name
    # Git Bash は大小を区別せず、拡張子が無くても同じ実行ファイルを起こす（RM.exe も rm）
    name = ntpath.splitdrive(name)[1].lower()
    for suffix in _EXECUTABLE_SUFFIXES:
        if name.endswith(suffix) and len(name) > len(suffix):
            return name[: -len(suffix)]
    return name


def name_separators(host: Host | None = None) -> str:
    """コマンドの語の中でディレクトリを区切る字（Windows は ``\\`` も）。"""
    return "/\\" if (host or current_host()).is_windows else "/"


def extra_wrappers(host: Host | None = None) -> frozenset[str]:
    """この OS でだけ、後ろの引数をコマンドとして起こす包みの名前。"""
    return _WINDOWS_WRAPPERS if (host or current_host()).is_windows else frozenset()


def expands_like_shell(host: Host | None = None) -> bool:
    """``~`` と型をこちらで展開した字が、シェルの展開と同じか。"""
    # Git Bash は自分の形（/c/Users/…）で展開するので、Windows のパスの字とは違う
    return not (host or current_host()).is_windows


def _windows_directory() -> str | None:
    """GetWindowsDirectoryW の答え（Windows でないか取れなければ None）。"""
    windll = getattr(ctypes, "windll", None)
    if windll is None:
        return None
    buffer = ctypes.create_unicode_buffer(_MAX_PATH)
    size = int(windll.kernel32.GetWindowsDirectoryW(buffer, _MAX_PATH))
    return buffer.value if 0 < size < _MAX_PATH else None


def _no_git_bash_reason(found: GitBashLookup) -> str:
    """Git Bash が使えない理由（ツールの結果としてモデルにも渡るので英語）。"""
    install = (
        f"Install Git for Windows ({GIT_FOR_WINDOWS_URL}), or set {GIT_BASH_ENV} to the full "
        "path of its bin\\bash.exe."
    )
    if found.rejected is not None:
        return (
            f"{GIT_BASH_ENV} points to {found.rejected}, which is not bin\\bash.exe in a Git "
            "for Windows install (or the file does not exist). Set it to the full path of that "
            "bash.exe."
        )
    other = find_windows_shell(WINDOWS_HOST)
    # 探し直す間に Git Bash が入っても、使えないシェルとしては出さない
    if other.kind is not None and other.kind != "git-bash":
        name = WINDOWS_SHELL_NAMES[other.kind]
        return (
            f"Commands run only in Git Bash on Windows for now; found {name} ({other.path}) but "
            f"no Git Bash. {install}"
        )
    return f"No shell to run commands: Git Bash was not found. {install}"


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
    """入れ先の ``bin\\bash.exe`` が使えるか（WSL の入口でなく、中で起こす実体もある）。"""
    # bin\bash.exe は usr\bin\bash.exe を起こすだけなので、実体が無いと起動の失敗に見えない
    inner = ntpath.join(_install_root(bash), "usr", "bin", "bash.exe")
    return exists(bash) and not _is_wsl_launcher(bash) and exists(inner)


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
