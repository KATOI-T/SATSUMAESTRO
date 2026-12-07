"""``satsumaestro install-launcher`` と doctor の Smart App Control の行（Windows だけ）。"""

from __future__ import annotations

import ntpath
import os
import sys
from collections.abc import Callable, Mapping, Sequence

from rich.console import Console
from rich.text import Text

from satsumaestro.i18n.text import ui
from satsumaestro.osdep.host import Host, current_host
from satsumaestro.osdep.launcher import (
    LauncherError,
    RegistryUserPath,
    SignatureState,
    SmartAppControl,
    UserPath,
    install_launchers,
    is_launcher_file,
    remove_launchers,
    shadowing_files,
    short_path_name,
    signature_state,
    smart_app_control_state,
    started_files,
    system_path,
)
from satsumaestro.util.environ import ENVIRON


def run_install_launcher(
    console: Console,
    *,
    remove: bool,
    host: Host | None = None,
    env: Mapping[str, str] = ENVIRON,
    user_path: UserPath | None = None,
    python: str | None = None,
    short_name: Callable[[str], str | None] = short_path_name,
    machine_path: Callable[[], str] = system_path,
    exists: Callable[[str], bool] = os.path.isfile,
) -> int:
    """.cmd を置く（``remove`` なら外す）。終了コードを返す。"""
    if not (host or current_host()).is_windows:
        console.print(Text(ui("cli.launcher.windows_only"), style="red"))
        return 1
    user_path = user_path or RegistryUserPath()
    try:
        if remove:
            return _remove(console, env, user_path)
        python = python or sys.executable
        result = install_launchers(python, env, user_path, short_name)
    except LauncherError as exc:
        if exc.reason == "not_ascii":
            reason = ui("cli.launcher.not_ascii", path=exc.path)
        elif exc.reason == "not_ours":
            reason = ui("cli.launcher.not_ours_kept", path=exc.path)
        else:
            reason = ui("cli.launcher.no_localappdata")
        console.print(Text(reason, style="red"))
        return 1
    except OSError as exc:
        console.print(Text(ui("cli.launcher.could_not_write", error=str(exc)), style="red"))
        return 1
    names = ", ".join(p.name for p in result.files)
    console.print(Text(ui("cli.launcher.wrote", names=names, folder=str(result.folder))))
    console.print(Text(ui("cli.launcher.each_runs", python=python)))
    if result.path_changed:
        console.print(Text(ui("cli.launcher.path_added", entry=result.entry)))
    else:
        console.print(Text(ui("cli.launcher.path_present", entry=result.entry)))
    console.print(Text(ui("cli.launcher.open_a_new_terminal")))
    shadowing = shadowing_files(result.folder, env, machine_path(), user_path.read(), exists)
    for name, path in shadowing:
        console.print(Text(ui("cli.launcher.still_runs", name=name, path=path), style="yellow"))
    return 0


def _remove(console: Console, env: Mapping[str, str], user_path: UserPath) -> int:
    result = remove_launchers(env, user_path)
    if result.files:
        names = ", ".join(p.name for p in result.files)
        console.print(Text(ui("cli.launcher.removed", names=names, folder=str(result.folder))))
    for path in result.kept:
        console.print(Text(ui("cli.launcher.not_ours", path=str(path)), style="yellow"))
    if result.path_changed:
        console.print(Text(ui("cli.launcher.path_removed", entry=result.entry)))
    else:
        console.print(Text(ui("cli.launcher.path_absent", entry=result.entry)))
    return 0


_BLOCKABLE = ("unsigned", "untrusted")


def windows_start_rows(
    host: Host | None = None,
    *,
    env: Mapping[str, str] = ENVIRON,
    sac: Callable[[], SmartAppControl | None] = smart_app_control_state,
    signature: Callable[[str], SignatureState] = signature_state,
    exists: Callable[[str], bool] = os.path.isfile,
    pythons: Sequence[str] | None = None,
) -> list[tuple[str, str, str]]:
    """doctor の smart app control・launcher・python の行（Windows でなければ空）。"""
    if not (host or current_host()).is_windows:
        return []
    state = sac()
    if pythons is None:
        pythons = (sys.executable, getattr(sys, "_base_executable", sys.executable))
    signs: dict[str, SignatureState] = {}
    for path in pythons:
        if path and not any(ntpath.normcase(path) == ntpath.normcase(p) for p in signs):
            signs[path] = signature(path)
    python = next(iter(signs), sys.executable)
    launcher, launcher_blocked = _launcher_row(env, state, signature, exists, python)
    # 強制のときは、この Python が動いていること自体が通った証になる
    python_blocked = state == "evaluation" and any(s in _BLOCKABLE for s in signs.values())
    lines = [ui("cli.launcher.python_file", path=p, label=_label(s)) for p, s in signs.items()]
    if python_blocked:
        lines.append(ui("cli.launcher.python_blocked"))
    return [
        ("smart app control", *_sac_row(state, launcher_blocked or python_blocked)),
        ("launcher", *launcher),
        ("python", "warn" if python_blocked else "ok", "\n".join(lines)),
    ]


def _sac_row(state: SmartAppControl | None, blocked: bool) -> tuple[str, str]:
    if state is None:
        return "-", ui("cli.launcher.sac_not_available")
    if state == "off":
        return "ok", ui("cli.launcher.sac_off")
    if state == "enforce":
        if blocked:
            return "warn", ui("cli.launcher.sac_on_blocked")
        return "ok", ui("cli.launcher.sac_on")
    if blocked:
        return "warn", ui("cli.launcher.sac_evaluation_blocked")
    return "ok", ui("cli.launcher.sac_evaluation")


def _launcher_row(
    env: Mapping[str, str],
    state: SmartAppControl | None,
    signature: Callable[[str], SignatureState],
    exists: Callable[[str], bool],
    python: str,
) -> tuple[tuple[str, str], bool]:
    groups: dict[tuple[str, str], list[str]] = {}
    blocked = False
    for path in started_files(env, exists).values():
        if path is None:
            continue
        if is_launcher_file(path, env):
            label = ui("cli.launcher.from_install_launcher")
        elif ntpath.splitext(path)[1].lower() in (".exe", ".com"):
            sign = signature(path)
            blocked = blocked or sign in _BLOCKABLE
            label = _label(sign)
        else:
            label = ui("cli.launcher.script")
        folder, name = ntpath.split(path)
        groups.setdefault((folder, label), []).append(name)
    if not groups:
        return ("-", ui("cli.launcher.launcher_none")), False
    lines = [
        ui("cli.launcher.launcher_files", files=", ".join(names), folder=folder, label=label)
        for (folder, label), names in groups.items()
    ]
    blocked = blocked and state in ("enforce", "evaluation")
    if blocked:
        # PowerShell の単引用符の中では $ も ` もそのまま（' だけ重ねる）
        lines.append(ui("cli.launcher.launcher_blocked", python=python.replace("'", "''")))
    return ("warn" if blocked else "ok", "\n".join(lines)), blocked


def _label(state: SignatureState) -> str:
    if state == "signed":
        return ui("cli.launcher.signed")
    if state == "unsigned":
        return ui("cli.launcher.unsigned")
    if state == "untrusted":
        return ui("cli.launcher.untrusted")
    return ui("cli.launcher.signature_unknown")


__all__ = ["run_install_launcher", "windows_start_rows"]
