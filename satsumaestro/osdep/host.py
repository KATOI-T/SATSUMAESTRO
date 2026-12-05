"""動かしている OS の種類と CPU、``SATSUMA_*`` の設定を読む環境。"""

from __future__ import annotations

import os
import platform
from collections.abc import Mapping
from dataclasses import dataclass
from functools import cache
from typing import Literal

HostKind = Literal["posix", "windows"]

_settings: Mapping[str, str] = os.environ


@dataclass(frozen=True)
class Host:
    """OS の種類と CPU（``platform.machine()`` の値）。"""

    kind: HostKind
    machine: str = ""

    @property
    def is_windows(self) -> bool:
        return self.kind == "windows"


@cache
def current_host() -> Host:
    """今動いている OS。"""
    return Host("windows" if os.name == "nt" else "posix", platform.machine())


def effective_uid(host: Host | None = None) -> int | None:
    """実効ユーザーの番号（Windows には無いので ``None``）。"""
    if (host or current_host()).is_windows:
        return None
    return os.geteuid()


def setting(name: str) -> str:
    """``SATSUMA_*`` の設定の値（``.env`` を重ねた環境から読む。無ければ空）。"""
    return _settings.get(name, "")


def read_settings_from(environ: Mapping[str, str]) -> None:
    """:func:`setting` が読む環境を替える。"""
    global _settings
    _settings = environ
