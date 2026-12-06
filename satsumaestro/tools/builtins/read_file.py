"""read_file 組み込みツール。"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Sequence
from pathlib import Path
from typing import ClassVar

from pydantic import BaseModel, Field

from satsumaestro.osdep.textio import to_lf
from satsumaestro.security.enforcer import PermissionMode
from satsumaestro.tools import fs_errors
from satsumaestro.tools.base import Tool, ToolContext, ToolResult, ToolSpec
from satsumaestro.tools.schema import model_tool_schema

_BYTE_CAP = 2_000_000
# 番号を付けた行の頭。桁を絞るのは、数字の長い列を int() に渡すと ValueError になるため。
_NUMBER = re.compile(r" *(\d{1,9})\t")
# 末尾の 1 行。ファイルの行数が分からないときは「of N」が無い。
_FOOTER = re.compile(r"\n\[read_file: showing lines \d+-\d+(?: of (\d{1,9}))?")


def _slice(text: str, offset: int, limit: int) -> str:
    """1 始まりの ``offset`` 行から ``limit`` 行を取り出す。"""
    if offset <= 1 and limit <= 0:
        return text
    lines = text.splitlines(keepends=True)
    start = max(offset - 1, 0)
    end = (start + limit) if limit > 0 else None
    return "".join(lines[start:end])


def _read_range(path: Path, offset: int, limit: int) -> tuple[list[str], int, bool, bool]:
    """範囲の行・読み進めた行数・末尾まで数えたか・``_BYTE_CAP`` で切ったか。"""
    start = max(offset - 1, 0)
    out: list[str] = []
    seen = 0
    size = 0
    rest = 0
    with path.open(encoding="utf-8-sig") as f:
        try:
            for i, line in enumerate(f):
                seen = i + 1
                if i < start:
                    continue
                if limit > 0 and len(out) >= limit:
                    rest += len(line)
                    if rest > _BYTE_CAP:
                        return out, seen, False, False
                    continue
                size += len(line)
                if size > _BYTE_CAP:
                    if not out:  # 1 行目から上限を超える行は、頭だけ見せる
                        out.append(line[:_BYTE_CAP])
                    return out, seen, False, True
                out.append(line)
        except UnicodeDecodeError:
            # 範囲の後ろに読めない字があっても、範囲は見せる（行数を数えるのをやめるだけ）。
            if limit > 0 and len(out) >= limit:
                return out, seen, False, False
            raise
    return out, seen, True, False


def past_end_message(path: str, offset: int, total: int) -> str:
    """範囲に 1 行も入らなかったときの文。"""
    if total == 0:
        return f"read_file: {path} is empty (0 lines)."
    return (
        f"read_file: {path} has {total} lines; nothing to read from line {offset}. "
        f"Use offset 1-{total}."
    )


def _whole_text(path: Path) -> tuple[str, bool]:
    """全文読取。2 つ目は ``_BYTE_CAP`` で切ったか。"""
    with path.open("rb") as f:
        data = f.read(_BYTE_CAP + 1)
    # 範囲読みと同じく、BOM を外し改行を \n にそろえる。
    if len(data) <= _BYTE_CAP:
        return to_lf(data.decode("utf-8").removeprefix("\ufeff")), False
    text = data[:_BYTE_CAP].decode("utf-8", errors="ignore")
    if not text:  # 上限までに読める字が 1 つも無い（テキストでない）
        raise UnicodeDecodeError("utf-8", data[:1], 0, 1, "no UTF-8 text before the cap")
    return to_lf(text.removeprefix("\ufeff")), True


def _split(text: str) -> list[str]:
    """``\\n`` だけで行に分ける（``splitlines`` は ``\\f`` でも分ける）。"""
    parts = text.split("\n")
    lines = [part + "\n" for part in parts[:-1]]
    if parts[-1]:
        lines.append(parts[-1])
    return lines


def number_lines(lines: Sequence[str], first: int) -> str:
    """``first`` 行目から始まる行に、``cat -n`` の形で番号を付ける。"""
    return "".join(f"{n:>6}\t{line}" for n, line in enumerate(lines, first))


def line_number(line: str) -> int | None:
    """番号を付けた行の番号。番号が無ければ ``None``。"""
    m = _NUMBER.match(line)
    return int(m.group(1)) if m else None


def shown_range(text: str) -> tuple[int, int] | None:
    """番号を付けた行が並ぶ本文の、最初と最後の行の番号。番号が無ければ ``None``。"""
    body = text.rstrip("\n")
    first, last = line_number(body), line_number(body[body.rfind("\n") + 1 :])
    return (first, last) if first is not None and last is not None else None


def file_line_count(output: str) -> int | None:
    """read_file の結果から分かるファイルの行数。読み切っていないときは ``None``。"""
    m = _FOOTER.match(output[output.rfind("\n") :])
    if m is not None:
        return int(m.group(1)) if m.group(1) else None
    span = shown_range(output)
    return span[1] if span is not None else None


def _footer(first: int, last: int, total: int | None, why: str = "") -> str:
    if total is not None and last >= total:
        return f"[read_file: showing lines {first}-{last} of {total} (end of file).]"
    of = f" of {total}" if total is not None else ""
    return f"[read_file: showing lines {first}-{last}{of}{why}. To read on, use offset={last + 1}.]"


def _with_footer(body: str, footer: str) -> str:
    return body + ("" if body.endswith("\n") else "\n") + footer


def _read(real: Path, path: str, offset: int, limit: int) -> str:
    """番号を付けた結果の本文。"""
    if offset > 1 or limit > 0:
        lines, seen, complete, capped = _read_range(real, offset, limit)
        if not lines:
            # 範囲が末尾より後ろ。空で返すとファイルが縮んだことが伝わらない。
            return past_end_message(path, offset, seen) if offset > 1 else ""
        first = max(offset, 1)
        last = first + len(lines) - 1
        if capped and len(lines) == 1 and not lines[0].endswith("\n"):
            note = (
                f"[read_file: line {first} is longer than {_BYTE_CAP} bytes; "
                "only its start is shown.]"
            )
            return _with_footer(number_lines(lines, first), note)
        why = f"; a read stops at {_BYTE_CAP} bytes" if capped else ""
        return _with_footer(
            number_lines(lines, first), _footer(first, last, seen if complete else None, why)
        )
    text, capped = _whole_text(real)
    lines = _split(text)
    if not capped:
        return number_lines(lines, 1)
    if len(lines) == 1 and not lines[0].endswith("\n"):
        note = f"[read_file: line 1 is longer than {_BYTE_CAP} bytes; only its start is shown.]"
        return _with_footer(number_lines(lines, 1), note)
    if not lines[-1].endswith("\n"):
        lines.pop()  # 上限で割れた行は見せず、続きの offset から読み直させる
    why = f"; a full read stops at {_BYTE_CAP} bytes"
    return _with_footer(number_lines(lines, 1), _footer(1, len(lines), None, why))


class ReadFile(Tool):
    """jail 内ファイルの読み取り。"""

    class Input(BaseModel):
        path: str = Field(description="Workspace-relative path of the UTF-8 text file to read.")
        offset: int = Field(
            default=1,
            ge=0,
            description="1-based line number to start reading from. Omit to start at the top.",
        )
        limit: int = Field(
            default=0,
            ge=0,
            description="Maximum number of lines to read. Omit or 0 to read to the end.",
        )

    spec: ClassVar[ToolSpec] = ToolSpec(
        name="read_file",
        # 小さな範囲を当て推量で読み重ねるのを、1 回で大きく読む形に寄せる。
        description=(
            "Read a UTF-8 text file within the workspace. Each line of the result starts with "
            "its line number and a tab, which are not part of the file. Read the whole file in "
            "one call (omit offset and limit); reading it in small pieces costs extra round "
            "trips. For a large file, find the lines you need with grep_search first, then read "
            "a generous range around them with offset (1-based line) and limit (line count). "
            "A range read ends with the file's line count and the offset to continue from. "
            "Full reads are truncated after 2000000 bytes with a note."
        ),
        input_schema=model_tool_schema(Input),
        required_mode=PermissionMode.READ_ONLY,
        parallel_safe=True,
    )

    async def run(self, inp: BaseModel, ctx: ToolContext) -> ToolResult:
        assert isinstance(inp, ReadFile.Input)
        real = ctx.jail.resolve(inp.path)
        try:
            text = await asyncio.to_thread(_read, real, inp.path, inp.offset, inp.limit)
        except (OSError, UnicodeDecodeError) as e:
            return fs_errors.error_result(e, inp.path)
        if ctx.reads is not None:
            await asyncio.to_thread(ctx.reads.note_read, real)
        return ToolResult(output=text)
