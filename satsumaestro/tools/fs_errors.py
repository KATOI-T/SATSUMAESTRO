"""ファイル系ツールの失敗文。"""

from __future__ import annotations

import os

from satsumaestro.osdep.host import current_host
from satsumaestro.osdep.textio import ReadOnlyFileError
from satsumaestro.tools.base import ToolResult

DIRECTORY_HINT = "pass a file path, or use list_directory to list its contents"


def describe(e: OSError | UnicodeDecodeError, path: str) -> str:
    """OS の例外を、モデルが指定した ``path`` で短く言い直す。"""
    if isinstance(e, FileNotFoundError):
        return f"file not found: {path}"
    if isinstance(e, IsADirectoryError) or _directory_on_windows(e):
        return f"path is a directory: {path} — {DIRECTORY_HINT}"
    if isinstance(e, NotADirectoryError):
        return f"not a directory in the path: {path}"
    if isinstance(e, ReadOnlyFileError):
        # 理由として伝え、bash で印を外しに行かせない
        return (
            f"read-only file: {path} (the file is not writable, so it was not changed; tell the "
            "user instead of changing its permissions)"
        )
    if isinstance(e, PermissionError):
        return f"permission denied: {path}"
    if isinstance(e, UnicodeDecodeError):
        return f"not a UTF-8 text file: {path} (binary or another encoding)"
    reason = e.strerror or type(e).__name__
    return f"{reason}: {path}"


def _directory_on_windows(e: OSError | UnicodeDecodeError) -> bool:
    # Windows はディレクトリを開くと IsADirectoryError でなく PermissionError を返す
    return (
        isinstance(e, PermissionError)
        and current_host().is_windows
        and bool(e.filename)
        and os.path.isdir(e.filename)
    )


def error_result(e: OSError | UnicodeDecodeError, path: str) -> ToolResult:
    """:func:`describe` の文面を ``is_error`` のツール結果にする。"""
    return ToolResult(output=describe(e, path), is_error=True)
