"""The names a shell glob may match, read as globs that Python's fnmatch and glob read alike."""

from __future__ import annotations

import fnmatch
import itertools
import string
from collections.abc import Iterator

# The most globs one pattern is widened to before its brackets widen to the rest of the name
MAX_GLOBS = 64

_ALNUM = frozenset(string.ascii_letters + string.digits)
# In some locale a range between two ASCII letters or digits also takes characters outside ASCII,
# such as letters with accents and the digits of other scripts
_OTHER = "\x80-\U0010ffff"
# A range with a letter at an end may take any letter of either case, as many locales order
# a A b B; from @ to ` adds what ASCII has between the cases, which a caller that folds case
# takes out of the range, and stays whole when Python lowers the glob on Windows
_LETTERS = "@-`a-z"
# A range from a letter to a digit takes digits where the locale orders them after the letters
_DIGITS = "0-9"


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
        ends = [body[k - 1] + body[k + 1] for k in range(1, len(body) - 1) if body[k] == "-"]
        if not _ALNUM.issuperset("".join(ends)):
            # No telling where a locale orders an end that is no ASCII letter or digit
            return [("?", close), ("?", start)]
        letters = _LETTERS if any(not pair.isdigit() for pair in ends) else ""
        digits = _DIGITS if any(not pair.isdigit() and not pair.isalpha() for pair in ends) else ""
        spans = "".join(f"{pair[0]}-{pair[1]}" for pair in ends if pair[0] <= pair[1])
        # A quoted - stands for itself, between the two ends of what looked like a range
        wide = "[-" + _OTHER + letters + digits + spans + body.replace("-", "") + "]"
        return [(wide, close), ("?", start)]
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
                # No [ that is left open closes later in the same part
                i = pat.find("[", end if close < 0 else close + 1)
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


def _wide_or_any(pat: str) -> list[str]:
    """:func:`wide_globs`。多すぎれば、各段の最初の ``[`` から後ろを ``*`` にした glob。"""
    globs = wide_globs(pat)
    if globs is None:
        # Past the limit, the brackets of each part stand for any rest of that part
        globs = ["/".join(p[: p.index("[")] + "*" if "[" in p else p for p in pat.split("/"))]
    return globs


def _closed(glob: str) -> str:
    """``glob`` の閉じない ``[`` を ``[[]`` と書いた形（Python は同じに読み、速く読める）。"""
    # fnmatch reads on to the end of the pattern from each [ that does not close
    out, i = [], 0
    while (k := glob.find("[", i)) >= 0:
        end = glob.find("/", k)
        end = len(glob) if end < 0 else end
        close = _bracket_end(glob, k, end)
        out.append(glob[i:k])
        if close < 0:
            out.append(glob[k:end].replace("[", "[[]"))
            i = end
        else:
            out.append(glob[k : close + 1])
            i = close + 1
    return "".join(out) + glob[i:]


def written_glob(pat: str) -> str:
    """``pat`` を書かれたとおりに読む glob（読みを広げず、``.`` と ``..`` も足さない）。"""
    return _closed(pat)


def bracket_globs(pat: str) -> list[str]:
    """シェルが ``pat`` のブラケットを読みうる形を拾う glob（``.`` と ``..`` の段は足さない）。"""
    return [_closed(glob) for glob in _wide_or_any(pat)]


def _dot_globs(pat: str) -> list[str] | None:
    """``pat`` と、``.`` で始まる段を、その段が合いうる ``.`` か ``..`` に替えた glob。"""
    parts = pat.split("/")
    slots: list[tuple[int, list[str]]] = []
    count = 1
    for k, part in enumerate(parts):
        # sh and dash match a glob that starts with a dot to . and .., which Python's glob skips
        if part[:1] == "." and any(c in part for c in "*?["):
            dots = [dot for dot in (".", "..") if fnmatch.fnmatchcase(dot, part)]
            if dots:
                slots.append((k, [part, *dots]))
                count *= 1 + len(dots)
                if count > MAX_GLOBS:
                    return None
    found = []
    # Only the parts that may be . or .. change, so each glob is joined once
    for names in itertools.product(*(names for _, names in slots)):
        for (k, _), name in zip(slots, names, strict=True):
            parts[k] = name
        found.append("/".join(parts))
    return found


def path_globs(pat: str) -> list[str] | None:
    """シェルが ``pat`` を展開しうるパスを拾う glob（``.`` と ``..`` も。多すぎれば None）。"""
    found: list[str] = []
    for glob in _wide_or_any(pat):
        dotted = _dot_globs(_closed(glob))
        if dotted is None or len(found) + len(dotted) > MAX_GLOBS:
            return None
        found.extend(dotted)
    return list(dict.fromkeys(found))


def may_match(name: str, pattern: str) -> bool:
    """シェルの型 ``pattern``（/ を含まない）が、名前 ``name`` に合いうるか。"""
    return any(fnmatch.fnmatchcase(name, _closed(glob)) for glob in _wide_or_any(pattern))


def may_begin(start: str, pattern: str) -> bool:
    """シェルの型 ``pattern``（/ を含まない）が、``start`` で始まる名前に合いうるか。"""
    for glob in _wide_or_any(pattern):
        # The glob matches such a name when the part before one of its items matches start;
        # each item but * takes one character, so no part with more of them than start can
        items = _items(glob)
        part, chars = "", 0
        while chars <= len(start):
            if fnmatch.fnmatchcase(start, part):
                return True
            item = next(items, None)
            if item is None:
                break
            chars += item != "*"
            part += item
    return False


def _items(glob: str) -> Iterator[str]:
    """``glob``（/ を含まない）の要素（1 字・ブラケット・``*``。続く ``*`` は 1 つに数える）。"""
    cut = 0
    while cut < len(glob):
        close = _bracket_end(glob, cut, len(glob)) if glob[cut] == "[" else -1
        item = glob[cut : close + 1] if close >= 0 else glob[cut]
        # Only a * item ends in *, as a bracket ends in ]
        if item != "*" or glob[cut - 1 : cut] != "*":
            yield item
        cut += len(item)
