"""ファイルとディレクトリの消し方（リンク・Windows のジャンクション・読み取り専用の印）。"""

from __future__ import annotations

import os
import shutil
import stat
from collections.abc import Callable
from pathlib import Path
from typing import Any

from satsumaestro.osdep.host import Host, current_host

# stat.FILE_ATTRIBUTE_READONLY（定義は Windows の stat にだけある）
_FILE_ATTRIBUTE_READONLY = 0x1


def is_link(path: Path) -> bool:
    """``path`` がリンク（symlink・Windows のジャンクション）か（リンク先は辿らない）。"""
    return path.is_symlink() or path.is_junction()


def count_entries(directory: Path, limit: int = 100_000) -> int:
    """ディレクトリの中のエントリ数（リンクの中は数えない。``limit`` で打ち切る）。"""
    n = 0
    for root, dirs, names in os.walk(directory):
        n += len(dirs) + len(names)
        if n >= limit:
            break
        # os.walk は symlink には入らないが、ジャンクションには入る
        dirs[:] = [d for d in dirs if not os.path.isjunction(os.path.join(root, d))]
    return n


def remove_tree(path: Path, host: Host | None = None) -> None:
    """ディレクトリ ``path`` を中身ごと消す（中のリンクはリンクだけを消す）。"""
    if (host or current_host()).is_windows:
        shutil.rmtree(path, onexc=_clear_read_only_and_retry)
    else:
        shutil.rmtree(path)


def remove_file(path: Path, host: Host | None = None) -> None:
    """ファイルかリンク（ジャンクションも。リンクだけ）を消す。"""
    try:
        path.unlink()
    except PermissionError:
        # Windows の読み取り専用の印は外して消す（POSIX の rm と同じく消せるように）
        if not (host or current_host()).is_windows or not _read_only(path):
            raise
        os.chmod(path, stat.S_IWRITE)
        path.unlink()


def _clear_read_only_and_retry(
    func: Callable[[Any], object], path: str, exc: BaseException
) -> None:
    # shutil.rmtree の onexc。読み取り専用の印で断られたときだけ、印を外してやり直す
    if not isinstance(exc, PermissionError) or not _read_only(path):
        raise exc
    os.chmod(path, stat.S_IWRITE)
    func(path)


def _read_only(path: str | Path) -> bool:
    """Windows の読み取り専用の印が付いているか（ディレクトリも。リンクは辿らない）。"""
    try:
        attributes = getattr(os.lstat(path), "st_file_attributes", 0)
    except OSError:
        return False
    return bool(attributes & _FILE_ATTRIBUTE_READONLY)
