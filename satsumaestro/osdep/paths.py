"""パスの表し方と照らし方（モデルに見せる形・名前の同値・policy と照らす形・LSP の URI）。"""

from __future__ import annotations

import os
from pathlib import Path, PurePath, PureWindowsPath
from urllib.parse import unquote, urlparse

from satsumaestro.osdep.host import Host, current_host


def display(rel: PurePath) -> str:
    """モデルに見せるパス（どの OS でも ``/`` で区切る）。"""
    return rel.as_posix()


def names_component(relative: PurePath, name: str, root: Path | None = None) -> bool:
    """``relative`` の成分が ``name`` か（大小は区別せず、``root`` があれば同じ実体かも見る）。"""
    folded = name.casefold()
    if any(part.casefold() == folded for part in relative.parts):
        return True
    if root is None:
        return False
    here = str(root)
    for part in relative.parts:
        sibling = os.path.join(here, name)
        here = os.path.join(here, part)
        try:
            # たいていの親には ``name`` が無いので、先にそちらを見て 1 回の stat で次へ進む
            target = os.stat(sibling)
            if os.path.samestat(os.stat(here), target):
                return True
        except (OSError, ValueError):
            continue
    return False


def resolve_from(path: str, root: Path) -> Path | None:
    """``path`` を ``root`` 起点で解決した絶対パス（リンクも辿る。解決できなければ ``None``）。"""
    try:
        candidate = Path(path)
        return (candidate if candidate.is_absolute() else root / candidate).resolve()
    except (OSError, ValueError, RuntimeError):
        return None


def rule_form(path: str, root: Path) -> str:
    """policy のパスの規則と照らす形（``root`` からの相対パス。外は絶対パス・区切りは ``/``）。"""
    resolved = resolve_from(path, root)
    if resolved is None:
        return path
    if resolved == root:
        return "."
    if resolved.is_relative_to(root):
        return resolved.relative_to(root).as_posix()
    head = _root_written_otherwise(resolved, root)
    if head is not None:
        return resolved.relative_to(head).as_posix()
    return resolved.as_posix()


def _root_written_otherwise(resolved: Path, root: Path) -> Path | None:
    """``resolved`` の先頭が ``root`` と同じ実体（大小などの書き方だけ違う）ならその先頭。"""
    if len(resolved.parts) < len(root.parts):
        return None
    head = Path(*resolved.parts[: len(root.parts)])
    try:
        return head if os.path.samestat(os.stat(head), os.stat(root)) else None
    except (OSError, ValueError):
        return None


def uri_to_path(uri: str, host: Host | None = None) -> str:
    """LSP の ``file:`` URI をパスにする（ほかのスキームは URI のまま）。"""
    parsed = urlparse(uri)
    if parsed.scheme != "file":
        return uri
    path = unquote(parsed.path)
    if not (host or current_host()).is_windows:
        return path
    # サーバによってはドライブ文字を小文字で送る。ホスト名つきは UNC パスにする
    if parsed.netloc and parsed.netloc != "localhost":
        return str(PureWindowsPath(f"//{parsed.netloc}{path}"))
    if len(path) >= 3 and path[0] == "/" and path[1].isalpha() and path[2] == ":":
        path = path[1].upper() + path[2:]
    return str(PureWindowsPath(path))
