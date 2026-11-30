"""起動の入口の準備と、doctor のシェルの行（Windows では自分の出力の UTF-8 と使うシェル）。"""

from __future__ import annotations

from satsumaestro.i18n.text import ui
from satsumaestro.osdep.host import Host, current_host
from satsumaestro.osdep.proctext import use_utf8_streams
from satsumaestro.osdep.shell import (
    GIT_BASH_ENV,
    GIT_FOR_WINDOWS_URL,
    POSIX_SHELL,
    WINDOWS_SHELL_NAMES,
    find_windows_shell,
)


def prepare_streams() -> None:
    """自分の標準出力と標準エラーの文字コードをそろえる（ほかの出力より先に呼ぶ）。"""
    use_utf8_streams(current_host())


def shell_row(host: Host | None = None) -> tuple[str, str]:
    """doctor のシェルの行（状態・中身）。Windows でシェルが無くても起動は止めない。"""
    host = host or current_host()
    if not host.is_windows:
        return "ok", f"{POSIX_SHELL.name} ({POSIX_SHELL.executable})"
    found = find_windows_shell(host)
    if found.rejected is not None:
        return "ERROR", ui("cli.startup.git_bash_rejected", env=GIT_BASH_ENV, path=found.rejected)
    if found.kind is None:
        return "ERROR", ui("cli.startup.no_shell", env=GIT_BASH_ENV, url=GIT_FOR_WINDOWS_URL)
    shell = f"{WINDOWS_SHELL_NAMES[found.kind]} ({found.path})"
    if found.supported:
        return "ok", shell
    return "warn", ui(
        "cli.startup.shell_not_supported", shell=shell, env=GIT_BASH_ENV, url=GIT_FOR_WINDOWS_URL
    )
