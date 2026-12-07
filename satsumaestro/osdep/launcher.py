"""Windows で、止められた起動の .exe の代わりに置く .cmd と、利用者の PATH の項目。"""

from __future__ import annotations

import ctypes
import importlib
import ntpath
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from satsumaestro.osdep._win_signature import (
    SignatureState,
    SmartAppControl,
    signature_state,
    smart_app_control_state,
)

LAUNCHER_NAMES = ("satsumaestro", "satsuma", "stro")
LAUNCHER_ENTRY = r"%LOCALAPPDATA%\satsumaestro\bin"
DEFAULT_PATHEXT = ".COM;.EXE;.BAT;.CMD"
# 長い値を先に比べる（LOCALAPPDATA と APPDATA は USERPROFILE の中にある）
_PREFIX_VARIABLES = ("LOCALAPPDATA", "APPDATA", "USERPROFILE")
_VARIABLE = re.compile(r"%([^%]+)%")
_OURS = re.compile(r'@"[^"\r\n]+" -m satsumaestro %\*\r?\n?')
_SYSTEM_ENVIRONMENT = r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"
_HWND_BROADCAST = 0xFFFF
_WM_SETTINGCHANGE = 0x001A
_SMTO_ABORTIFHUNG = 0x0002
_BROADCAST_TIMEOUT_MS = 5000


class LauncherError(Exception):
    """.cmd を置けない理由（``reason`` は ``not_ascii``・``no_localappdata``・``not_ours``）。"""

    def __init__(self, reason: str, path: str = "") -> None:
        super().__init__(reason)
        self.reason = reason
        self.path = path


class UserPath(Protocol):
    """利用者の PATH の値（登録簿の ``HKCU\\Environment`` の ``Path``）。"""

    # 読んだ値が ``%名前%`` を展開する型か（無ければ真）。書くときもこの型を保つ
    expands: bool

    def read(self) -> str | None: ...

    def write(self, value: str) -> None: ...


@dataclass(frozen=True)
class LauncherResult:
    """置いた（外した）.cmd と、PATH を変えたか。"""

    folder: Path
    files: tuple[Path, ...]
    path_changed: bool
    kept: tuple[Path, ...] = ()
    entry: str = LAUNCHER_ENTRY


def expand(text: str, env: Mapping[str, str]) -> str:
    """``%名前%`` を ``env`` の値にする（名前の大小は区別しない・無い名前はそのまま）。"""
    upper = {k.upper(): v for k, v in env.items()}
    return _VARIABLE.sub(lambda m: upper.get(m.group(1).upper(), m.group(0)), text)


def launcher_line(
    python: str, env: Mapping[str, str], short_name: Callable[[str], str | None]
) -> str:
    """.cmd の中身（1 行と CRLF）。cmd は .cmd をコードページで読むので ASCII だけにする。"""
    shown = _with_variables(python, env)
    if not shown.isascii():
        short = short_name(python)
        if not short or not short.isascii():
            raise LauncherError("not_ascii", python)
        shown = short.replace("%", "%%")
    return f'@"{shown}" -m satsumaestro %*\r\n'


def _with_variables(path: str, env: Mapping[str, str]) -> str:
    folded = ntpath.normcase(path)
    upper = {k.upper(): v for k, v in env.items()}
    for name in _PREFIX_VARIABLES:
        value = upper.get(name, "").rstrip("\\/")
        if not value:
            continue
        head = ntpath.normcase(value)
        if folded == head or folded.startswith(head + "\\"):
            return f"%{name}%" + path[len(value) :].replace("%", "%%")
    return path.replace("%", "%%")


def is_ours(text: str) -> bool:
    """``install-launcher`` が書いた .cmd の中身か。"""
    return _OURS.fullmatch(text) is not None


def path_entries(value: str | None) -> list[str]:
    """PATH の値の項目（空の項目は外す）。"""
    return [part for part in (value or "").split(";") if part.strip()]


def launcher_entry(env: Mapping[str, str], *, expands: bool = True) -> str:
    """PATH に足す項目（展開しない型の値には、展開したフォルダのパスを書く）。"""
    return LAUNCHER_ENTRY if expands else expand(LAUNCHER_ENTRY, env)


def _ours(entries: list[str], env: Mapping[str, str], expands: bool) -> list[bool]:
    def norm(text: str) -> str:
        text = text.strip().strip('"')
        return ntpath.normcase(ntpath.normpath(expand(text, env) if expands else text))

    mine = norm(launcher_entry(env, expands=expands))
    return [norm(e) == mine for e in entries]


def with_launcher_first(value: str | None, env: Mapping[str, str], *, expands: bool = True) -> str:
    """利用者の PATH の先頭に .cmd のフォルダを置いた値（ほかの同じ項目は外す）。"""
    entries = path_entries(value)
    ours = _ours(entries, env, expands)
    if ours[:1] == [True] and not any(ours[1:]):
        return value or ""
    rest = [e for e, mine in zip(entries, ours, strict=True) if not mine]
    return ";".join([launcher_entry(env, expands=expands), *rest])


def without_launcher(value: str | None, env: Mapping[str, str], *, expands: bool = True) -> str:
    """利用者の PATH から .cmd のフォルダを外した値。"""
    entries = path_entries(value)
    rest = [e for e, mine in zip(entries, _ours(entries, env, expands), strict=True) if not mine]
    return (value or "") if len(rest) == len(entries) else ";".join(rest)


def launcher_folder(env: Mapping[str, str]) -> Path:
    """.cmd を置くフォルダ。"""
    local = {k.upper(): v for k, v in env.items()}.get("LOCALAPPDATA", "")
    if not local:
        raise LauncherError("no_localappdata")
    return Path(local, "satsumaestro", "bin")


def first_on_path(
    name: str,
    folders: Iterable[str],
    pathext: str,
    exists: Callable[[str], bool],
) -> str | None:
    """PowerShell と cmd が ``name`` で起こすファイル（フォルダの順が先で、中は PATHEXT の順）。"""
    suffixes = [s for s in pathext.split(";") if s]
    for folder in folders:
        for suffix in suffixes:
            candidate = ntpath.join(folder, name + suffix.lower())
            if exists(candidate):
                return candidate
    return None


def _search(env: Mapping[str, str], path_value: str | None) -> tuple[list[str], str]:
    folders = [expand(e, env).strip('"') for e in path_entries(path_value)]
    pathext = {k.upper(): v for k, v in env.items()}.get("PATHEXT") or DEFAULT_PATHEXT
    return folders, pathext


def started_files(env: Mapping[str, str], exists: Callable[[str], bool]) -> dict[str, str | None]:
    """今の PATH で、3 つの名前それぞれが起動するファイル（無ければ ``None``）。"""
    path_value = {k.upper(): v for k, v in env.items()}.get("PATH")
    folders, pathext = _search(env, path_value)
    return {name: first_on_path(name, folders, pathext, exists) for name in LAUNCHER_NAMES}


def is_launcher_file(path: str, env: Mapping[str, str]) -> bool:
    """``install-launcher`` が置き場に書いた .cmd のパスか。"""
    try:
        folder = launcher_folder(env)
    except LauncherError:
        return False
    head, name = ntpath.split(path)
    same = ntpath.normcase(head) == ntpath.normcase(str(folder))
    return same and name.lower().endswith(".cmd")


def shadowing_files(
    folder: Path,
    env: Mapping[str, str],
    machine_path: str,
    user_path: str | None,
    exists: Callable[[str], bool],
) -> list[tuple[str, str]]:
    """新しい端末で、``folder`` の .cmd より先に起こされるファイル（名前と、そのパス）。"""
    joined = ";".join(part for part in (machine_path, user_path or "") if part)
    folders, pathext = _search(env, joined)
    found = []
    for name in LAUNCHER_NAMES:
        first = first_on_path(name, folders, pathext, exists)
        ours = ntpath.normcase(ntpath.join(str(folder), f"{name}.cmd"))
        if first is not None and ntpath.normcase(first) != ours:
            found.append((name, first))
    return found


def install_launchers(
    python: str,
    env: Mapping[str, str],
    user_path: UserPath,
    short_name: Callable[[str], str | None],
) -> LauncherResult:
    """3 つの .cmd を書き、利用者の PATH の先頭にそのフォルダを置く（何度回しても同じ）。"""
    line = launcher_line(python, env, short_name)
    folder = launcher_folder(env)
    files = [folder / f"{name}.cmd" for name in LAUNCHER_NAMES]
    for target in files:
        text = _launcher_text(target)
        if text is not None and not is_ours(text):
            raise LauncherError("not_ours", path=str(target))
    # 書く前に読む（読めなければ何も変えずに止める）
    before = user_path.read()
    entry = launcher_entry(env, expands=user_path.expands)
    folder.mkdir(parents=True, exist_ok=True)
    for target in files:
        target.write_bytes(line.encode("ascii"))
    after = with_launcher_first(before, env, expands=user_path.expands)
    changed = after != (before or "")
    if changed:
        user_path.write(after)
    return LauncherResult(folder, tuple(files), changed, entry=entry)


def _launcher_text(target: Path) -> str | None:
    try:
        return target.read_bytes().decode("ascii", errors="replace")
    except FileNotFoundError:
        return None


def remove_launchers(env: Mapping[str, str], user_path: UserPath) -> LauncherResult:
    """PATH の項目と、自分が書いた .cmd を外す（フォルダが空になれば消す）。"""
    folder = launcher_folder(env)
    before = user_path.read()
    removed, kept = [], []
    for name in LAUNCHER_NAMES:
        target = folder / f"{name}.cmd"
        text = _launcher_text(target)
        if text is None:
            continue
        if is_ours(text):
            target.unlink()
            removed.append(target)
        else:
            kept.append(target)
    for empty in (folder, folder.parent):
        try:
            empty.rmdir()
        except OSError:
            break
    after = without_launcher(before, env, expands=user_path.expands)
    changed = after != (before or "")
    if changed:
        user_path.write(after)
    entry = launcher_entry(env, expands=user_path.expands)
    return LauncherResult(folder, tuple(removed), changed, tuple(kept), entry)


class RegistryUserPath:
    """登録簿の ``HKCU\\Environment`` の ``Path``（書いたら開いている窓に知らせる）。"""

    expands = True

    def read(self) -> str | None:
        winreg = _winreg()
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
                value, kind = winreg.QueryValueEx(key, "Path")
        except FileNotFoundError:
            return None
        if not isinstance(value, str):
            raise OSError(f"Path in HKCU\\Environment is not a text value (type {kind})")
        self.expands = kind == winreg.REG_EXPAND_SZ
        return value

    def write(self, value: str) -> None:
        winreg = _winreg()
        kind = winreg.REG_EXPAND_SZ if self.expands else winreg.REG_SZ
        access = winreg.KEY_SET_VALUE
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, "Environment", 0, access) as key:
            winreg.SetValueEx(key, "Path", 0, kind, value)
        _announce_environment()


def system_path() -> str:
    """システムの PATH の値（読めなければ空）。"""
    winreg = _winreg()
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, _SYSTEM_ENVIRONMENT) as key:
            value, _kind = winreg.QueryValueEx(key, "Path")
    except OSError:
        return ""
    return value if isinstance(value, str) else ""


def short_path_name(path: str) -> str | None:
    """8.3 形式の短いパス（無ければ ``None``）。"""
    kernel32: Any = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    kernel32.GetShortPathNameW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint32]
    kernel32.GetShortPathNameW.restype = ctypes.c_uint32
    size = kernel32.GetShortPathNameW(path, None, 0)
    if not size:
        return None
    buffer = ctypes.create_unicode_buffer(size)
    if not kernel32.GetShortPathNameW(path, buffer, size):
        return None
    return buffer.value or None


def _announce_environment() -> None:
    # 送らないと、新しく開く端末にも古い PATH が渡ることがある
    user32: Any = ctypes.WinDLL("user32", use_last_error=True)  # type: ignore[attr-defined]
    user32.SendMessageTimeoutW.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_size_t,
        ctypes.c_wchar_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.POINTER(ctypes.c_size_t),
    ]
    user32.SendMessageTimeoutW.restype = ctypes.c_size_t
    result = ctypes.c_size_t()
    user32.SendMessageTimeoutW(
        _HWND_BROADCAST,
        _WM_SETTINGCHANGE,
        0,
        "Environment",
        _SMTO_ABORTIFHUNG,
        _BROADCAST_TIMEOUT_MS,
        ctypes.byref(result),
    )


def _winreg() -> Any:
    return importlib.import_module("winreg")


__all__ = [
    "DEFAULT_PATHEXT",
    "SignatureState",
    "SmartAppControl",
    "LAUNCHER_ENTRY",
    "LAUNCHER_NAMES",
    "LauncherError",
    "LauncherResult",
    "RegistryUserPath",
    "UserPath",
    "expand",
    "first_on_path",
    "install_launchers",
    "is_launcher_file",
    "is_ours",
    "launcher_entry",
    "launcher_folder",
    "launcher_line",
    "path_entries",
    "remove_launchers",
    "shadowing_files",
    "short_path_name",
    "signature_state",
    "smart_app_control_state",
    "started_files",
    "system_path",
    "with_launcher_first",
    "without_launcher",
]
