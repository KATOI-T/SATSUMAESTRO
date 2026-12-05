"""子プロセスの出力の復号と、子へ渡す環境。自分の標準出力の文字コード。"""

from __future__ import annotations

import codecs
import ctypes
import locale
import sys
from collections.abc import Iterable, Mapping
from typing import Any

from satsumaestro.osdep.host import Host, current_host


def decode_output(
    data: bytes,
    host: Host | None = None,
    codepage: str | None = None,
    *,
    before: bytes = b"",
    after: bytes = b"",
) -> str:
    """子の出力のバイトを文字列にする（``before``・``after`` は前後の、読まないバイト）。"""
    if not (host or current_host()).is_windows:
        return data.decode(errors="replace")
    # UTF-8（git・node）とコードページ（cmd の組み込み）が混ざるので、行ごとに決める。
    # 最初と最後の行は、読まない分（省いた頭・持ち越す末尾）も合わせた行で決める
    cp = codepage or console_codepage()
    raws = data.split(b"\n")
    lines: list[str] = []
    for index, raw in enumerate(raws):
        head = before[before.rfind(b"\n") + 1 :] if index == 0 else b""
        rest = after.partition(b"\n")[0] if index == len(raws) - 1 else b""
        if head or rest:
            encoding = _line_encoding(head + raw + rest, cp, final=not rest)
            line = raw.decode(encoding, errors="replace")
        else:
            try:
                line = raw.decode("utf-8")
            except UnicodeDecodeError:
                line = raw.decode(cp, errors="replace")
        lines.append(line.removesuffix("\r"))
    return "\n".join(lines)


# 改行の無い出力（進み具合の表示など）を、これ以上は持ち越さずに読む長さ
_MAX_HELD_BYTES = 4096


def readable_length(
    data: bytes,
    *,
    shell_running: bool,
    finished: bool,
    host: Host | None = None,
    codepage: str | None = None,
) -> int:
    """途中の出力の ``data`` のうち、今読んでよいバイト数（残りは次の読みへ持ち越す）。"""
    if finished or not (host or current_host()).is_windows:
        return len(data)
    # Windows は行ごとに文字コードを決めるので、シェルが動く間は書きかけの行を切らない。
    # シェルが終わった後（孫が残る）と長すぎる行は、その行の文字コードで書きかけの字だけを残す
    if shell_running:
        cut = max(data.rfind(b"\n"), data.rfind(b"\r")) + 1
        if cut or len(data) <= _MAX_HELD_BYTES:
            return cut
    line = data[data.rfind(b"\n") + 1 :]
    encoding = _line_encoding(line, codepage or console_codepage(), final=False)
    return len(data) - len(_line_decoder(line, encoding).getstate()[0])


def _line_encoding(line: bytes, codepage: str, *, final: bool) -> str:
    """行の見えている分すべて ``line`` で決めた文字コード（``final`` は行が終わっているか）。"""
    # 切る位置と読み方を同じ文字コードにするため、1 回の読みでは行ごとにここで 1 回だけ決める
    try:
        codecs.getincrementaldecoder("utf-8")().decode(line, final=final)
    except UnicodeDecodeError:
        return codepage
    return "utf-8"


def _line_decoder(part: bytes, encoding: str) -> codecs.IncrementalDecoder:
    """行の頭からの ``part`` を ``encoding`` で読んだデコーダ。"""
    # getstate() の先頭は、まだ字になっていない末尾のバイト
    decoder = codecs.getincrementaldecoder(encoding)(errors="replace")
    decoder.decode(part, final=False)
    return decoder


def tail_start(
    data: bytes,
    size: int,
    host: Host | None = None,
    codepage: str | None = None,
    *,
    after: bytes = b"",
) -> int:
    """``data`` の末尾 ``size`` バイトを読むときの読み始め（``after`` は持ち越すバイト）。"""
    start = max(len(data) - size, 0)
    if start == 0 or not (host or current_host()).is_windows:
        return start
    # 読み始めがすでに行の頭なら、その行から読む
    if data[start - 1 : start] == b"\n":
        return start
    cut = data.find(b"\n", start)
    if cut != -1 and cut + 1 < len(data):
        return cut + 1
    # 最後の 1 行が長くて何も残らないときは、行の途中（その行の文字コードで次の字の頭）から読む
    head = data.rfind(b"\n", 0, start) + 1
    rest = after.partition(b"\n")[0] if cut == -1 else b""
    line = data[head : len(data) if cut == -1 else cut] + rest
    encoding = _line_encoding(line, codepage or console_codepage(), final=not rest)
    decoder = _line_decoder(data[head:start], encoding)
    end = min(start + 3, len(data))
    while start < end and decoder.getstate()[0]:
        decoder.decode(data[start : start + 1])
        start += 1
    return start


def console_codepage() -> str:
    """子の出力のコードページ。取れないか Python に無い名前なら locale の文字コード。"""
    windll = getattr(ctypes, "windll", None)
    if windll is not None:
        cp = int(windll.kernel32.GetConsoleOutputCP())
        # コンソールの無い親の子は、新しいコンソールで OEM のコードページで書く
        name = f"cp{cp or int(windll.kernel32.GetOEMCP())}"
        if _is_codec(name):
            return name
    return locale.getencoding()


def has_console() -> bool:
    """自分にコンソールがあるか（Windows のほかは常に真）。"""
    windll = getattr(ctypes, "windll", None)
    return windll is None or bool(windll.kernel32.GetConsoleOutputCP())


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
