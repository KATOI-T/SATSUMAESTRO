"""Windows の Python に無いモジュールと関数を使えなくしてから、import と pytest の収集を流す。

呼び方（リポジトリの根で）:
  python -m tests.windows_like imports   satsumaestro の全モジュールを import する
  python -m tests.windows_like collect   pytest --collect-only -m "not smoke"

Windows の実機の代わりにはならない（``sys.platform`` は変えない）。import と収集の時点で POSIX
専用の物に触る所を、POSIX の上で見つけるためのもの。
"""

from __future__ import annotations

# 標準ライブラリの POSIX 版は、import の時点で下の関数を使う物がある。使えなくする前に読んでおく。
import asyncio  # noqa: F401
import ctypes  # noqa: F401
import getpass  # noqa: F401
import importlib
import importlib.abc
import multiprocessing  # noqa: F401
import os
import pkgutil
import platform  # noqa: F401
import shutil  # noqa: F401
import signal
import socket  # noqa: F401
import sqlite3  # noqa: F401
import ssl  # noqa: F401
import subprocess  # noqa: F401
import sys
import tempfile  # noqa: F401
import traceback
import uuid  # noqa: F401
from importlib.machinery import ModuleSpec
from types import ModuleType

import pytest

MODULES = frozenset(
    {
        "termios",
        "tty",
        "fcntl",
        "pty",
        "pwd",
        "grp",
        "resource",
        "syslog",
        "curses",
        "readline",
        "prompt_toolkit.input.vt100",
        "prompt_toolkit.input.posix_utils",
        "prompt_toolkit.input.posix_pipe",
    }
)
# 標準ライブラリの POSIX 版が実行時に使う物（os.uname・os.O_NONBLOCK）は残す。
OS_ATTRS = (
    "geteuid getuid getegid getgid getgroups getpgid getpgrp killpg setsid setpgid fork mkfifo "
    "chown lchown nice sysconf getsid ttyname openpty O_NOCTTY WNOHANG getloadavg chroot"
).split()
SIGNAL_ATTRS = (
    "SIGKILL SIGWINCH SIGTSTP SIGCONT SIGHUP SIGQUIT SIGUSR1 SIGUSR2 SIGPIPE SIGALRM SIGCHLD "
    "SIGSTOP SIGTTIN SIGTTOU pause alarm setitimer getitimer pthread_kill sigwait"
).split()


class _Blocker(importlib.abc.MetaPathFinder):
    def find_spec(
        self, name: str, path: object = None, target: ModuleType | None = None
    ) -> ModuleSpec | None:
        if name in MODULES:
            raise ImportError(f"not on Windows: {name}")
        return None


def make_windows_like() -> None:
    for name in MODULES:
        sys.modules.pop(name, None)
    sys.meta_path.insert(0, _Blocker())
    for module, attrs in ((os, OS_ATTRS), (signal, SIGNAL_ATTRS)):
        for attr in attrs:
            if hasattr(module, attr):
                delattr(module, attr)


def import_all() -> int:
    import satsumaestro

    # __main__ は読み込むと CLI が動くので外す
    names = [
        m.name
        for m in pkgutil.walk_packages(satsumaestro.__path__, "satsumaestro.")
        if not m.name.endswith(".__main__")
    ]
    failed = 0
    for name in names:
        try:
            importlib.import_module(name)
        except Exception:
            failed += 1
            print(f"FAILED {name}: {traceback.format_exc().strip().splitlines()[-1]}")
    print(f"modules={len(names)} failed={failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    mode = sys.argv[1]
    make_windows_like()
    if mode == "imports":
        sys.exit(import_all())
    sys.exit(pytest.main(["--collect-only", "-q", "-m", "not smoke", "-p", "no:cacheprovider"]))
