"""子プロセスの出力の復号と、子へ渡す環境。自分の標準出力の文字コード。"""

from __future__ import annotations

import codecs
import ctypes
import locale
import sys
from collections.abc import Iterable, Mapping
from typing import Any

from satsumaestro.osdep.host import Host, current_host


def decode_output(data: bytes, host: Host | None = None, codepage: str | None = None) -> str:
    """子の出力のバイトを文字列にする。"""
    if not (host or current_host()).is_windows:
        return data.decode(errors="replace")
    # UTF-8（git・node）とコードページ（cmd の組み込み）が混ざるので、行ごとに決める。
    cp = codepage or console_codepage()
    lines: list[str] = []
    for raw in data.split(b"\n"):
        try:
            line = raw.decode("utf-8")
        except UnicodeDecodeError:
            line = raw.decode(cp, errors="replace")
        lines.append(line.removesuffix("\r"))
    return "\n".join(lines)


def console_codepage() -> str:
    """コンソールの出力のコードページ。取れないか Python に無い名前なら locale の文字コード。"""
    windll = getattr(ctypes, "windll", None)
    if windll is not None:
        name = f"cp{int(windll.kernel32.GetConsoleOutputCP())}"
        if _is_codec(name):
            return name
    return locale.getencoding()


def _is_codec(name: str) -> bool:
    try:
        codecs.lookup(name)
    except LookupError:
        return False
    return True


def child_env(env: Mapping[str, str], host: Host | None = None) -> dict[str, str]:
    """子へ渡す環境。Windows では子の Python がパイプへ UTF-8 で書くようにする。"""
    out = dict(env)
    if (host or current_host()).is_windows:
        out.setdefault("PYTHONIOENCODING", "utf-8")
    return out


def use_utf8_streams(host: Host | None = None, streams: Iterable[Any] | None = None) -> None:
    """Windows では自分の標準出力と標準エラーを UTF-8 で書く（読めない字の扱いは変えない）。"""
    if not (host or current_host()).is_windows:
        return
    for stream in (sys.stdout, sys.stderr) if streams is None else streams:
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors=stream.errors)
