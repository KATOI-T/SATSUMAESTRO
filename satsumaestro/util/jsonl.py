"""JSONL 読み書き・原子的保存。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from satsumaestro.osdep.textio import replace_atomic


def read(path: Path) -> list[dict[str, Any]]:
    """JSONL を 1 行 1 dict として読み込む。"""
    lines: list[dict[str, Any]] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        if raw.strip():
            lines.append(json.loads(raw))
    return lines


def write_atomic(path: Path, lines: list[dict[str, Any]]) -> None:
    """JSONL を原子的に書き出す。"""
    payload = "\n".join(json.dumps(line, ensure_ascii=False) for line in lines)
    write_text_atomic(path, payload + "\n")


def write_text_atomic(path: Path, text: str) -> None:
    """設定・記録のテキストを、改行を変えずに UTF-8 で原子的に書き出す。"""
    replace_atomic(path, text.encode("utf-8"))
