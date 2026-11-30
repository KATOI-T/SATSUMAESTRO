"""動かしている OS の種類と CPU。"""

from __future__ import annotations

import os
import platform
from dataclasses import dataclass
from functools import cache
from typing import Literal

HostKind = Literal["posix", "windows"]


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
