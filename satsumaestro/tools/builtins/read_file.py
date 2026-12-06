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
# 末尾の 1 行。ファイルの行数が分からないときは「of N」が無い。
_FOOTER = re.compile(r"\n\[read_file: showing lines \d+-\d+(?: of (\d{1,9}))?")
# 本文に写された末尾の 1 行（範囲読みや切り詰めた結果を丸ごと写したとき）。
_FOOTER_LINE = re.compile(
    r"\[read_file: (?:showing lines |line \d+ is longer |this result was cut ).*\]"
)
_CUT_NOTE = "[read_file: this result was cut "
# 編集・書き込みの本文に写された行番号。番号だけの行は、空行の後ろのタブが落ちた形。
_COPIED = re.compile(r"( *)(\d{1,9})(\t|$)")
# 本文から行番号を外した（ToolResult.flags。runtime が数える）。
FLAG_LINE_NUMBERS = "line-numbers-removed"


def _slice(text: str, offset: int, limit: int) -> str:
    """1 始まりの ``offset`` 行から ``limit`` 行を取り出す。"""
    if offset <= 1 and limit <= 0:
        return text
    lines = text.splitlines(keepends=True)
    start = max(offset - 1, 0)
    end = (start + limit) if limit > 0 else None
    return "".join(lines[start:end])


def _utf8_len(text: str) -> int:
    """UTF-8 にしたときのバイト数（上限はバイトで数える）。"""
    return len(text.encode("utf-8"))


def _utf8_head(line: str) -> str:
    """``_BYTE_CAP`` に収まる先頭。切れ目が字の途中なら、その字は落とす。"""
    return line.encode("utf-8")[:_BYTE_CAP].decode("utf-8", errors="ignore")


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
                    rest += _utf8_len(line)
                    if rest > _BYTE_CAP:
                        return out, seen, False, False
                    continue
                size += _utf8_len(line)
                if size > _BYTE_CAP:
                    if not out:  # 1 行目から上限を超える行は、頭だけ見せる
                        out.append(_utf8_head(line))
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


def shown_range(text: str) -> tuple[int, int] | None:
    """自分が付けた番号が並ぶ本文の、最初と最後の行の番号。その形でなければ ``None``。"""
    # 右詰め 6 桁で 1 つずつ続く番号だけを自分の出力と見る（タブ区切りの id の列は番号でない）。
    # 空行だけの範囲（空行のファイル）も自分の出力なので ``blank``。
    found = _strip_copied(text, exact=True, blank=True)
    return (found[1], found[2]) if found is not None else None


# 末尾まで読めていない結果の末尾の 1 行（頭だけ見せた行・文脈の切り詰めの注記）。
_UNFINISHED = re.compile(r"\n\[read_file: (?:line \d+ is longer |this result was cut )")


def file_line_count(output: str) -> int | None:
    """read_file の結果から分かるファイルの行数。読み切っていないときは ``None``。"""
    last = output[output.rfind("\n") :]
    m = _FOOTER.match(last)
    if m is not None:
        return int(m.group(1)) if m.group(1) else None
    if _UNFINISHED.match(last):
        return None
    span = shown_range(output)
    return span[1] if span is not None else None


def _read_file_shape(m: re.Match[str]) -> bool:
    """番号が read_file と同じ右詰め 6 桁の形か。"""
    return m.group(1) + m.group(2) == f"{int(m.group(2)):>6}"


def _strip_copied(text: str, *, exact: bool, blank: bool = False) -> tuple[str, int, int] | None:
    """番号を外した本文と、最初・最後の番号。行番号の写しに見えなければ ``None``。"""
    body = text.rstrip("\n")
    end = text[len(body) :]  # 末尾の改行（空行）は番号が無くてもそのまま残す
    lines = body.split("\n")
    if len(lines) > 1 and _FOOTER_LINE.fullmatch(lines[-1]):
        # 写した末尾の案内。その前の改行は最後の行のもの（無いと書いてあれば無い）
        note = lines.pop()
        end = "" if "no final newline" in note else "\n"
        if note.startswith(_CUT_NOTE) and lines and not lines[-1]:
            lines.pop()  # 文脈の切り詰めの注記は空行を挟んで付く
    kept: list[str] = []
    first = 0
    tabbed = False
    for i, line in enumerate(lines):
        m = _COPIED.match(line)
        if m is None:
            return None
        n = int(m.group(2))
        first = n if i == 0 else first
        if n != first + i or (exact and not _read_file_shape(m)):
            return None
        tabbed = tabbed or bool(m.group(3))
        kept.append(line[m.end() :])
    # 番号だけが並ぶ本文（数字の行のファイル）は写しと見ない。外すと空行しか残らない本文も、
    # ``blank`` でなければ写しと見ない（空の ``old`` がどこにでも一致するのを防ぐ）。
    if not tabbed or (not blank and not any(line.strip() for line in kept)):
        return None
    return "\n".join(kept) + end, first, first + len(kept) - 1


def strip_line_numbers(text: str, *, exact: bool, blank: bool = False) -> str | None:
    """read_file の行番号を写した本文から番号を外す。そう見えなければ ``None``。"""
    # すべての行が番号で始まり、番号が 1 ずつ続くときだけ外す。``exact`` なら番号の形も
    # read_file と同じ右詰め 6 桁に限る（タブ区切りで連番の列を持つデータを外さないため）。
    found = _strip_copied(text, exact=exact, blank=blank)
    return found[0] if found is not None else None


def _line_start(text: str, n: int) -> int | None:
    """``\\n`` で数えた ``n`` 行目の頭の位置。ファイルがそれより短ければ ``None``。"""
    pos = 0
    for _ in range(n - 1):
        pos = text.find("\n", pos) + 1
        if pos == 0:
            return None
    return pos


def _strip_new(new: str, *, exact: bool, first: int, last: int) -> str:
    """``old`` が番号の写しだったときの ``new``。モデルが足した行の頭の数字は残す。"""
    # 全体が番号の写しならすべて外す。そうでなければ ``exact`` は read_file の形の番号だけ、
    # そうでなければ ``old`` に出てきた範囲の番号だけを外す（タブ区切りの id の列を残すため）。
    whole = _strip_copied(new, exact=exact)
    if whole is not None and (exact or whole[1] == first):
        return whole[0]
    out: list[str] = []
    for line in new.split("\n"):
        if _FOOTER_LINE.fullmatch(line):
            if line.startswith(_CUT_NOTE) and out and not out[-1]:
                out.pop()  # 切り詰めの注記の前の空の区切りも入れない
            continue
        m = _COPIED.match(line)
        if m is not None and (_read_file_shape(m) if exact else first <= int(m.group(2)) <= last):
            line = line[m.end() :]
        out.append(line)
    return "\n".join(out)


def unnumbered_pair(old: str, new: str) -> tuple[str, str] | None:
    """``old`` がファイルを見ずに外せる形なら、外した ``old`` と ``new``。"""
    found = _strip_copied(old, exact=True)
    if found is None:
        return None
    stripped, first, last = found
    return stripped, _strip_new(new, exact=True, first=first, last=last)


def unnumbered_edit(text: str, old: str, new: str) -> tuple[str, str] | None:
    """``old`` が read_file の行番号の写しなら、外した ``old`` と ``new``。"""
    # read_file の形の番号はそのまま外す。形の違う番号（字下げを詰めた写しなど）は、外した本文が
    # その番号の行の頭から一致するときだけ外す（タブ区切りの id の列と取り違えないため）。
    pair = unnumbered_pair(old, new)
    if pair is not None:
        return pair
    found = _strip_copied(old, exact=False)
    if found is None:
        return None
    stripped, first, last = found
    start = _line_start(text, first)
    if start is None or not text.startswith(stripped, start):
        return None
    return stripped, _strip_new(new, exact=False, first=first, last=last)


def unnumbered_for(text: str | None, old: str, new: str) -> tuple[str, str] | None:
    """edit_file と同じ判断。``text`` が無ければ（読めなければ）ファイルを見ずに決める。"""
    if text is None:
        return unnumbered_pair(old, new)
    return None if old in text else unnumbered_edit(text, old, new)


def line_numbers_note(field: str) -> str:
    """番号を外したことを結果に添える（次からタブの後ろだけを写させる）。"""
    return (
        f"\nnote: each line of `{field}` started with a read_file line number and a tab. "
        "They were removed (they are not part of the file); copy only the text after the tab."
    )


def unnumbered_content(content: str) -> tuple[str, str, list[str]]:
    """write_file・append_file の本文。番号ごと写していれば、外した本文・注記・印を返す。"""
    # 空行だけの結果（空行のファイルの読み取り）を写したときも番号を外す。
    stripped = strip_line_numbers(content, exact=True, blank=True)
    if stripped is None:
        return content, "", []
    return stripped, line_numbers_note("content"), [FLAG_LINE_NUMBERS]


def _footer(
    first: int, last: int, total: int | None, why: str = "", *, final_newline: bool = True
) -> str:
    if total is not None and last >= total:
        end = "end of file" if final_newline else "end of file; no final newline"
        return f"[read_file: showing lines {first}-{last} of {total} ({end}).]"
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
            number_lines(lines, first),
            _footer(
                first,
                last,
                seen if complete else None,
                why,
                final_newline=lines[-1].endswith("\n"),
            ),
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
