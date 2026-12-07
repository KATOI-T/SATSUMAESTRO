"""``satsumaestro install-launcher``: Smart App Control が止める .exe の代わりに .cmd を置く。"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable, Mapping

from rich.console import Console
from rich.text import Text

from satsumaestro.i18n.text import ui
from satsumaestro.osdep.host import Host, current_host
from satsumaestro.osdep.launcher import (
    LAUNCHER_ENTRY,
    LauncherError,
    RegistryUserPath,
    UserPath,
    install_launchers,
    remove_launchers,
    shadowing_files,
    short_path_name,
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
        console.print(Text(ui("cli.launcher.path_added", entry=LAUNCHER_ENTRY)))
    else:
        console.print(Text(ui("cli.launcher.path_present", entry=LAUNCHER_ENTRY)))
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
        console.print(Text(ui("cli.launcher.path_removed", entry=LAUNCHER_ENTRY)))
    else:
        console.print(Text(ui("cli.launcher.path_absent", entry=LAUNCHER_ENTRY)))
    return 0


__all__ = ["run_install_launcher"]
