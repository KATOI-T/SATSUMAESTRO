"""子プロセスへ渡す環境変数から、ハーネスが使う秘密を外す純関数。"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from fnmatch import fnmatchcase

from satsumaestro.osdep.host import Host, current_host

PROVIDER_KEY_VARS: tuple[str, ...] = (
    "ANTHROPIC_API_KEY",
    "OPENAI_API_KEY",
    "XAI_API_KEY",
    "SATSUMA_EMBED_API_KEY",
    "LM_API_TOKEN",
    "LLAMA_API_KEY",
)

DEFAULT_STRIP_GLOBS: tuple[str, ...] = ("*_API_KEY",)

DEFAULT_ALLOW_NAMES: tuple[str, ...] = (
    "PATH",
    "HOME",
    "USER",
    "LOGNAME",
    "SHELL",
    "TERM",
    "COLORTERM",
    "LANG",
    "LANGUAGE",
    "LC_*",
    "TZ",
    "TMPDIR",
    "TMP",
    "TEMP",
    "XDG_*",
    "SYSTEMROOT",
    "SYSTEMDRIVE",
    "COMSPEC",
    "PATHEXT",
    "WINDIR",
    "USERPROFILE",
    "APPDATA",
    "LOCALAPPDATA",
)

# Windows で Git Bash と Windows のプログラムが動くのに要る名前
WINDOWS_ALLOW_NAMES: tuple[str, ...] = (
    "PROGRAMFILES*",
    "PROGRAMW6432",
    "COMMONPROGRAMFILES*",
    "COMMONPROGRAMW6432",
    "PROGRAMDATA",
    "ALLUSERSPROFILE",
    "PUBLIC",
    "HOMEDRIVE",
    "HOMEPATH",
    "USERNAME",
    "USERDOMAIN",
    "COMPUTERNAME",
    "OS",
    "PROCESSOR_ARCHITECTURE",
    "NUMBER_OF_PROCESSORS",
)


def _matches(name: str, patterns: Iterable[str], fold: bool) -> bool:
    if fold:
        name = name.upper()
        return any(fnmatchcase(name, pattern.upper()) for pattern in patterns)
    return any(fnmatchcase(name, pattern) for pattern in patterns)


def strip_secret_env(
    env: Mapping[str, str],
    *,
    extra_strip: Iterable[str] = (),
    keep: Iterable[str] = (),
    allow_list: bool = False,
    host: Host | None = None,
) -> dict[str, str]:
    """``env`` から秘密の名前を外した写し（``allow_list`` では既定の名前と ``keep`` だけ）。"""
    # Windows の環境は名前の大小を区別しないので、照らすときも区別しない
    windows = (host or current_host()).is_windows
    allowed = (*DEFAULT_ALLOW_NAMES, *WINDOWS_ALLOW_NAMES) if windows else DEFAULT_ALLOW_NAMES
    strip_patterns = (*PROVIDER_KEY_VARS, *DEFAULT_STRIP_GLOBS, *extra_strip)
    keep_patterns = tuple(keep)
    out: dict[str, str] = {}
    for name, value in env.items():
        if not _matches(name, keep_patterns, windows) and (
            _matches(name, strip_patterns, windows)
            or (allow_list and not _matches(name, allowed, windows))
        ):
            continue
        out[name] = value
    return out
