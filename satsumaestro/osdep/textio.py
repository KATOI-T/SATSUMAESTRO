"""テキストファイルの読み書き（改行・UTF-8 の BOM・モードを保つ、原子的な置き換え）。"""

from __future__ import annotations

import errno
import os
from dataclasses import dataclass
from pathlib import Path

from satsumaestro.osdep.host import Host, current_host

_BOM = b"\xef\xbb\xbf"


@dataclass(frozen=True)
class TextFile:
    """改行を ``\\n`` にそろえ BOM を外した本文と、書き戻すときの改行と BOM。"""

    text: str
    newline: str = "\n"
    bom: bool = False


def to_lf(text: str) -> str:
    """``\\r\\n`` と単独の ``\\r`` を ``\\n`` にする。"""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def read_text_file(path: Path, errors: str = "strict") -> TextFile:
    """``path`` を UTF-8 で読む。改行はすべて CRLF のときだけ CRLF で書き戻す。"""
    data = path.read_bytes()
    bom = data.startswith(_BOM)
    if bom:
        data = data[len(_BOM) :]
    crlf = data.count(b"\r\n")
    all_crlf = crlf > 0 and crlf == data.count(b"\n") == data.count(b"\r")
    return TextFile(to_lf(data.decode("utf-8", errors)), "\r\n" if all_crlf else "\n", bom)


def read_existing(path: Path) -> TextFile | None:
    """``path`` がファイルなら :func:`read_text_file`、無ければ None。"""
    return read_text_file(path) if path.is_file() else None


def write_text_file(path: Path, text: str, newline: str = "\n", bom: bool = False) -> None:
    """``text`` を ``newline`` の改行で、原子的に書く。"""
    body = text if newline == "\n" else text.replace("\r\n", "\n").replace("\n", newline)
    replace_atomic(path, (_BOM if bom else b"") + body.encode("utf-8"))


def replace_atomic(path: Path, data: bytes, host: Host | None = None) -> None:
    """``data`` を同じディレクトリの一時ファイルに書いてから ``path`` に置き換える。"""
    if path.is_dir():
        raise IsADirectoryError(errno.EISDIR, os.strerror(errno.EISDIR), str(path))
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}.tmp"
    try:
        tmp.write_bytes(data)
        # Windows のモードは読み取り専用の印だけ。写すと、置き換えに失敗した tmp を消せない。
        if not (host or current_host()).is_windows:
            _copy_permissions(path, tmp)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _copy_permissions(source: Path, target: Path) -> None:
    # setuid・setgid・sticky は、中身を書き換えたファイルに引き継がない。
    try:
        os.chmod(target, os.stat(source).st_mode & 0o777)
    except OSError:
        pass
