"""The names a shell glob may match, read as globs that Python's fnmatch and glob read alike."""

from __future__ import annotations

import fnmatch

# The most globs one pattern is widened to before its brackets widen to the rest of the name
MAX_GLOBS = 64


def _bracket_end(pat: str, start: int, end: int) -> int:
    """``pat[start]`` の ``[`` を Python の glob が閉じる ``]`` の位置（閉じなければ -1）。"""
    k = start + 1
    if pat[k : k + 1] == "!":
        k += 1
    if pat[k : k + 1] == "]":
        k += 1
    return pat.find("]", k, end)


def _bracket_reads(pat: str, start: int, close: int, end: int) -> list[tuple[str, int]] | None:
    """シェルがこの ``[`` を読みうる形（1 字の glob と続きの位置。Python と同じなら None）。"""
    body = pat[start + 1 : close]
    # A leading ^ or a quoted !; a [ that opens a class like [:alpha:], or a [ * ? that works as a
    # glob when the [ before it was quoted; a later ] that a quoted ] leaves the bracket open to.
    # The shell keeps such a [ as it is or closes it at a ], and either way it is one character
    if body[0] in "!^]" or any(c in body for c in "[*?") or "]" in pat[close + 1 : end]:
        return [
            ("?", stop) for stop in (start, *(k for k in range(start + 1, end) if pat[k] == "]"))
        ]
    if "-" in body[1:-1]:
        # A quoted - stands for itself, between the two ends of what looked like a range
        return [("[-" + body.replace("-", "") + body + "]", close), ("?", start)]
    return None


def wide_globs(pat: str) -> list[str] | None:
    """シェルが ``pat`` を展開しうる名前をすべて拾う glob の一覧（多すぎれば None）。"""
    calls = 0

    def wide(pat: str) -> list[str] | None:
        nonlocal calls
        found: list[str] | None = [pat]
        i = pat.find("[")
        while i >= 0:
            end = pat.find("/", i)
            end = len(pat) if end < 0 else end
            close = _bracket_end(pat, i, end)
            reads = None if close < 0 else _bracket_reads(pat, i, close, end)
            if reads is None:
                i = pat.find("[", i + 1 if close < 0 else close + 1)
                continue
            found = []
            for one, stop in reads:
                # Each widened bracket has two readings or more, so a list of MAX_GLOBS globs
                # takes fewer calls than twice that, and more calls only end in too many
                calls += 1
                rest = None if calls > 2 * MAX_GLOBS else wide(pat[stop + 1 :])
                if rest is None or len(found) + len(rest) > MAX_GLOBS:
                    found = None
                    break
                found.extend(pat[:i] + one + r for r in rest)
            break
        return found

    return wide(pat)


def may_match(name: str, pattern: str) -> bool:
    """シェルの型 ``pattern``（/ を含まない）が、名前 ``name`` に合いうるか。"""
    globs = wide_globs(pattern)
    if globs is None:
        # Past the limit, the brackets stand for any rest of the name
        globs = [pattern[: pattern.index("[")] + "*"]
    return any(fnmatch.fnmatchcase(name, glob) for glob in globs)
