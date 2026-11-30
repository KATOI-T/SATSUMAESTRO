"""bash ツールとフックがコマンドを渡すシェルと、起動の引数。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from satsumaestro.osdep.host import Host, current_host

Dialect = Literal["posix"]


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
    """``host`` でコマンドを渡すシェル。"""
    if (host or current_host()).is_windows:
        raise ShellNotFoundError("Git Bash was not found")
    return POSIX_SHELL
