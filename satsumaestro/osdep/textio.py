"""テキストファイルの読み書き（改行・UTF-8 の BOM・モードを保つ、原子的な置き換え）。"""

from __future__ import annotations

import errno
import logging
import os
import secrets
from dataclasses import dataclass
from pathlib import Path

from satsumaestro.osdep.host import Host, current_host

_log = logging.getLogger(__name__)

_BOM = b"\xef\xbb\xbf"
_TMP_NAME_CHARS = 40
_TMP_TRIES = 100


@dataclass(frozen=True)
class TextFile:
    """改行をそろえ BOM を外した本文と、書き戻すときの改行（None は本文のまま）と BOM。"""

    text: str
    newline: str | None = None
    bom: bool = False


def to_lf(text: str) -> str:
    """``\\r\\n`` と単独の ``\\r`` を ``\\n`` にする。"""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def read_text_file(path: Path, errors: str = "strict") -> TextFile:
    """``path`` を UTF-8 で読む。改行はすべて CRLF のときだけ CRLF、改行が無ければ None。"""
    data = path.read_bytes()
    bom = data.startswith(_BOM)
    if bom:
        data = data[len(_BOM) :]
    lf, cr, crlf = data.count(b"\n"), data.count(b"\r"), data.count(b"\r\n")
    newline = None if lf + cr == 0 else "\r\n" if crlf == lf == cr else "\n"
    return TextFile(to_lf(data.decode("utf-8", errors)), newline, bom)


def read_existing(path: Path) -> TextFile | None:
    """``path`` がファイルなら :func:`read_text_file`、無ければ None。"""
    return read_text_file(path) if path.is_file() else None


def write_text_file(path: Path, text: str, newline: str | None = None, bom: bool = False) -> None:
    """``text`` を ``newline`` の改行にそろえて（None なら本文のまま）、原子的に書く。"""
    body = text if newline is None else to_lf(text).replace("\n", newline)
    replace_atomic(path, (_BOM if bom else b"") + body.encode("utf-8"))


def replace_atomic(path: Path, data: bytes, host: Host | None = None) -> None:
    """``data`` を同じディレクトリの一時ファイルに書いてから ``path`` に置き換える。"""
    if path.is_dir():
        raise IsADirectoryError(errno.EISDIR, os.strerror(errno.EISDIR), str(path))
    path.parent.mkdir(parents=True, exist_ok=True)
    # Windows のモードは読み取り専用の印だけ。写すと、置き換えに失敗した tmp を消せない。
    mode = None if (host or current_host()).is_windows else _permission_bits(path)
    # 書き換える中身は、元のモードを写すまで持ち主だけが読める一時ファイルに置く。
    fd, tmp = _create_tmp(path, 0o666 if mode is None else 0o600)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        if mode is not None:
            _copy_mode(tmp, mode, path)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _create_tmp(path: Path, mode: int) -> tuple[int, Path]:
    # 既にあるファイル（利用者の .tmp やリンク）は開かず、毎回新しい名前で作る。
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    for _ in range(_TMP_TRIES):
        tmp = path.parent / f".{path.name[:_TMP_NAME_CHARS]}.{secrets.token_hex(4)}.tmp"
        try:
            return os.open(tmp, flags, mode), tmp
        except FileExistsError:
            continue
    raise FileExistsError(errno.EEXIST, "no free temporary file name", str(path.parent))


def _permission_bits(path: Path) -> int | None:
    # setuid・setgid・sticky は、中身を書き換えたファイルに引き継がない。
    try:
        return os.stat(path).st_mode & 0o777
    except OSError:
        return None


def _copy_mode(tmp: Path, mode: int, path: Path) -> None:
    """``tmp`` に ``mode`` を写す（写せずに権限が変わるならログに残し、書き込みは通す）。"""
    try:
        os.chmod(tmp, mode)
    except OSError as e:
        now = _permission_bits(tmp)
        if now != mode:
            shown = "unknown" if now is None else f"{now:03o}"
            _log.warning("%s is written with mode %s, not %03o: %s", path, shown, mode, e)
