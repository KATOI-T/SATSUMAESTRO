"""find の式が、あるファイルにそれを変える動作（-delete・-exec のコマンド）を届かせ得るかを読む。"""

from __future__ import annotations

import os
import re
import stat
import string
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from satsumaestro.security.command_words import CommandTooComplex

_NO_ARGS = frozenset(
    {
        "-acl",
        "-d",
        "-daystart",
        "-delete",
        "-depth",
        "-empty",
        "-executable",
        "-false",
        "-follow",
        "-ignore_readdir_race",
        "-ls",
        "-mount",
        "-noignore_readdir_race",
        "-noleaf",
        "-nogroup",
        "-nouser",
        "-nowarn",
        "-print",
        "-print0",
        "-prune",
        "-quit",
        "-readable",
        "-sparse",
        "-true",
        "-warn",
        "-writable",
        "-xattr",
        "-xdev",
    }
)
# 引数を取らないが、当たるかをここでは決めない語
_UNSURE = frozenset(
    {"-acl", "-executable", "-nogroup", "-nouser", "-readable", "-sparse", "-writable", "-xattr"}
)
_TWO_ARGS = frozenset({"-fprintf"})
_OPTIONS = frozenset({"-maxdepth", "-mindepth", "-regextype"})
_EXEC = frozenset({"-exec", "-execdir", "-ok", "-okdir"})
_OPERATORS = frozenset({"!", "-not", "-o", "-or", "-a", "-and", "(", ")", ","})
# 引数として食われたら、語の表に無い引数なしの語を読み違えたとみなす
_KNOWN_WORDS = _NO_ARGS | _TWO_ARGS | _OPTIONS | _EXEC | _OPERATORS
_NAME_TESTS = {"-name": False, "-iname": True}
_PATH_TESTS = {"-path": False, "-ipath": True, "-wholename": False, "-iwholename": True}
_TYPES: dict[str, Callable[[int], bool]] = {
    "f": stat.S_ISREG,
    "d": stat.S_ISDIR,
    "l": stat.S_ISLNK,
    "p": stat.S_ISFIFO,
    "s": stat.S_ISSOCK,
    "c": stat.S_ISCHR,
    "b": stat.S_ISBLK,
}
_MAX_ENTRIES = 200_000
# 動作が動かすコマンドの語の合計の上限（読みが分かれると、同じ語を何度も読む）
_MAX_ACTION_WORDS = 20_000
_GLOB = frozenset("*?[\\")
_ASCII = frozenset(map(chr, range(128)))
_PRINT = "".join(map(chr, range(32, 127)))
_CLASSES = {
    "alnum": string.ascii_letters + string.digits,
    "alpha": string.ascii_letters,
    "blank": " \t",
    "cntrl": "".join(map(chr, range(32))) + "\x7f",
    "digit": string.digits,
    "graph": _PRINT[1:],
    "lower": string.ascii_lowercase,
    "print": _PRINT,
    "punct": string.punctuation,
    "space": " \t\n\v\f\r",
    "upper": string.ascii_uppercase,
    "xdigit": string.hexdigits,
}
# A longer pattern is not read: its tests may or may not match
_MAX_PATTERN = 4096
# The ASCII letters that the case mapping of some locale ties to a non-ASCII character (the
# Kelvin sign, the long s and the Turkish i's), and to a byte in a locale that reads a byte as a
# character (the Turkish i's in ISO 8859-9 and ISO 8859-3)
_CHAR_FOLDS = {"\u212a": "kK", "\u017f": "sS", "\u0130": "iI", "\u0131": "iI"}
_BYTE_FOLDS = {"\xdd": "iI", "\xfd": "iI", "\xa9": "iI", "\xb9": "iI"}

_Node = tuple[object, ...]
# The characters one part of a pattern matches; True stands for every non-ASCII one too
_Chars = tuple[frozenset[str], bool]
# A part that matches one character: what every find matches, and what some find may match
_Part = tuple[_Chars, _Chars]
_ANY: _Part = ((_ASCII, True), (_ASCII, True))


class _Unreadable(Exception):
    """読めない式。"""


@dataclass(frozen=True)
class FindEntry:
    """find が見るファイル 1 つ（``shown`` は find が出す形、``kind`` は一覧で分かった種類）。"""

    path: str
    shown: str
    depth: int
    kind: str = ""

    def child(self, name: str, kind: str = "") -> FindEntry:
        shown = self.shown + name if self.shown.endswith("/") else f"{self.shown}/{name}"
        return FindEntry(os.path.join(self.path, name), shown, self.depth + 1, kind)


@dataclass
class _Visit:
    below: bool = False
    changes: bool = False
    pruned: bool = False


class FindExpression:
    """find の式（起点の後ろの語）。読めない所は、当たり得るとみなす。"""

    def __init__(
        self,
        tokens: Sequence[str],
        exec_changes: Callable[[list[str]], bool],
        *,
        follow: bool = False,
        depth: bool = False,
        deleting: bool = True,
    ) -> None:
        # deleting なら -delete も変更に数え、名前が . や .. の起点は変わらないとみなす
        self._tokens = list(tokens)
        self._exec_changes = exec_changes
        self._deleting = deleting
        self.follow = follow or "-follow" in self._tokens
        self._max = _depth_option(self._tokens, "-maxdepth")
        self._min = _depth_option(self._tokens, "-mindepth") or 0
        # -delete と -depth は深い方から見るので -prune が効かない
        self._prunes = not depth and not any(t in ("-delete", "-depth", "-d") for t in tokens)
        self._path_tested = any(t in _PATH_TESTS for t in tokens)
        # What exec_changes said of each action, by the id of the words its node keeps
        self._changing: dict[int, bool] = {}
        self._exact = True
        self._tree: _Node | None
        if not self._tokens:
            self._tree = ("test", "-print", [])
            return
        try:
            node, end = self._list(0)
            self._tree = node if end == len(self._tokens) else None
        except _Unreadable:
            self._tree = None

    @property
    def acts(self) -> bool:
        """ファイルを変える動作を含むか（読めない式は含むとみなす）。"""
        return self._tree is None or self._has_action(self._tree)

    def start_seen(self, written: str) -> str:
        """起点の書き方 ``written`` のうち式が見る部分（同じなら first_changed の答えも同じ）。"""
        if self._path_tested:
            return written
        return os.path.basename(written.rstrip("/")) or written

    def first_changed(
        self, written: str, root: Path, start: Path, *, exact: bool = True
    ) -> Path | None:
        """起点 ``root``（書いた形 ``written``）の下の ``start`` とその中で、変更が届き得る物。"""
        # exact を外すと、find が出すパスの頭が分からないので、パスの条件は決まらないとみなす
        if self._tree is None:
            return start
        self._exact = exact
        entry = FindEntry(str(root), written, 0)
        for k, part in enumerate(start.relative_to(root).parts):
            reach = self._reach(entry)
            if reach is False:
                return None
            if reach and not (k == 0 and self._deleting and _dot_named(written)):
                return Path(entry.path)
            entry = entry.child(part)
        try:
            is_dir = stat.S_ISDIR((os.stat if self.follow else os.lstat)(entry.path).st_mode)
        except OSError:
            is_dir = False
        pending = [(entry, is_dir)]
        seen: set[tuple[int, int]] = set()
        for _ in range(_MAX_ENTRIES):
            if not pending:
                return None
            entry, is_dir = pending.pop()
            reach = self._reach(entry)
            if reach is True:
                return Path(entry.path)
            if reach is None and is_dir and self._visit(entry, below=True).changes:
                pending.extend(self._children(entry, seen))
        return start

    def _reach(self, entry: FindEntry) -> bool | None:
        """変更が届くなら真、find がその中へ入らないなら偽、どちらでもなければ ``None``。"""
        if self._max is not None and entry.depth >= self._max:
            return entry.depth == self._max >= self._min and self._visit(entry).changes
        if entry.depth < self._min:
            return None
        visit = self._visit(entry)
        if visit.changes:
            return True
        return False if self._prunes and visit.pruned else None

    def _children(
        self, entry: FindEntry, seen: set[tuple[int, int]]
    ) -> list[tuple[FindEntry, bool]]:
        try:
            if self.follow:
                info = os.stat(entry.path)
                if (info.st_dev, info.st_ino) in seen:
                    return []
                seen.add((info.st_dev, info.st_ino))
            with os.scandir(entry.path) as listing:
                found = [(item.name, *self._kind(item)) for item in listing]
        except OSError:
            return []
        return [(entry.child(name, kind), is_dir) for name, kind, is_dir in sorted(found)]

    def _kind(self, item: os.DirEntry[str]) -> tuple[str, bool]:
        """一覧の項目の種類（f・d・l、分からなければ空）と、中へ入るか。"""
        try:
            if item.is_symlink():
                return "l", self.follow and item.is_dir()
            if item.is_dir(follow_symlinks=False):
                return "d", True
            return ("f" if item.is_file(follow_symlinks=False) else ""), False
        except OSError:
            return "", False

    def _has_action(self, node: _Node) -> bool:
        if node[0] == "test":
            return self._changes(str(node[1]), _args(node))
        return any(self._has_action(_child(node, k)) for k in range(1, len(node)))

    def _changes(self, name: str, args: list[str]) -> bool:
        if name == "-delete":
            return self._deleting
        if name not in _EXEC or not args:
            return False
        # The walk asks at every entry, and the answer for an action does not change
        if id(args) not in self._changing:
            self._changing[id(args)] = self._exec_changes(args)
        return self._changing[id(args)]

    def _visit(self, entry: FindEntry, *, below: bool = False) -> _Visit:
        """``below`` なら、``entry`` の中のどれかに当たり得るか（パスの条件だけで決める）。"""
        visit = _Visit(below=below)
        assert self._tree is not None
        self._eval(self._tree, entry, True, visit)
        return visit

    def _eval(self, node: _Node, entry: FindEntry, sure: bool, visit: _Visit) -> bool | None:
        kind = node[0]
        if kind == "not":
            value = self._eval(_child(node, 1), entry, sure, visit)
            return None if value is None else not value
        if kind == "test":
            return self._test(str(node[1]), _args(node), entry, sure, visit)
        left = self._eval(_child(node, 1), entry, sure, visit)
        if kind == "list":
            return self._eval(_child(node, 2), entry, sure, visit)
        if left is (kind == "or"):
            return left
        right = self._eval(_child(node, 2), entry, sure and left is not None, visit)
        if right is (kind == "or"):
            return right
        return None if None in (left, right) else kind == "and"

    def _test(
        self, name: str, args: list[str], entry: FindEntry, sure: bool, visit: _Visit
    ) -> bool | None:
        if name in _PATH_TESTS:
            if not self._exact:
                return None
            fold = _PATH_TESTS[name]
            if visit.below:
                return _matches_below(entry.shown, args[0], fold=fold)
            return _matches(entry.shown, args[0], fold=fold)
        if visit.below and (name in _NAME_TESTS or name in ("-type", "-empty")):
            return None
        if name in _NAME_TESTS:
            base = os.path.basename(entry.shown.rstrip("/")) or entry.shown
            return _matches(base, args[0], fold=_NAME_TESTS[name])
        if name == "-type":
            return _type_is(entry, args[0], follow=self.follow)
        if name == "-empty":
            return _empty(entry.path, follow=self.follow)
        if name == "-false":
            return False
        if name == "-prune":
            visit.pruned = visit.pruned or (sure and not visit.below)
            return True
        if self._changes(name, args):
            visit.changes = True
            return True
        if name in _EXEC:
            return None
        if name in _UNSURE:
            return None
        if name in _NO_ARGS or name in _OPTIONS:
            return True
        return None

    def _list(self, i: int) -> tuple[_Node, int]:
        node, i = self._or(i)
        while i < len(self._tokens) and self._tokens[i] == ",":
            right, i = self._or(i + 1)
            node = ("list", node, right)
        return node, i

    def _or(self, i: int) -> tuple[_Node, int]:
        node, i = self._and(i)
        while i < len(self._tokens) and self._tokens[i] in ("-o", "-or"):
            right, i = self._and(i + 1)
            node = ("or", node, right)
        return node, i

    def _and(self, i: int) -> tuple[_Node, int]:
        node, i = self._unary(i)
        while i < len(self._tokens) and self._tokens[i] not in ("-o", "-or", ",", ")"):
            if self._tokens[i] in ("-a", "-and"):
                i += 1
            right, i = self._unary(i)
            node = ("and", node, right)
        return node, i

    def _unary(self, i: int) -> tuple[_Node, int]:
        if i >= len(self._tokens):
            raise _Unreadable
        token = self._tokens[i]
        if token in ("!", "-not"):
            inner, i = self._unary(i + 1)
            return ("not", inner), i
        if token == "(":
            inner, i = self._list(i + 1)
            if i >= len(self._tokens) or self._tokens[i] != ")":
                raise _Unreadable
            return inner, i + 1
        if token in _EXEC:
            end = action_end(self._tokens, i + 1)
            return ("test", token, self._tokens[i + 1 : end]), min(end + 1, len(self._tokens))
        if not token.startswith("-"):
            raise _Unreadable
        width = 0 if token in _NO_ARGS else 2 if token in _TWO_ARGS else 1
        args = self._tokens[i + 1 : i + 1 + width]
        if len(args) < width or any(a in _KNOWN_WORDS for a in args):
            raise _Unreadable
        return ("test", token, args), i + 1 + width


def exec_actions(tokens: list[str]) -> list[tuple[str, list[str]]]:
    """式の位置にある -exec・-execdir・-ok・-okdir と、それが動かすコマンドの語。"""
    # 型などの引数に語の表の語が来たら、引数を取らない知らない語とも読めるので両方をたどる
    ends = _action_ends(tokens)
    starts: list[int] = []
    seen: set[int] = set()
    todo = [0]
    words = 0
    while todo:
        i = todo.pop()
        if i >= len(tokens) or i in seen:
            continue
        seen.add(i)
        token = tokens[i]
        if token in _EXEC:
            starts.append(i)
            words += ends[i + 1] - i - 1
            if words > _MAX_ACTION_WORDS:
                limit = _MAX_ACTION_WORDS
                raise CommandTooComplex(f"find actions take more than {limit} words to read")
            todo.append(ends[i + 1] + 1)
        elif token in _OPERATORS or token in _NO_ARGS or not token.startswith("-"):
            todo.append(i + 1)
        else:
            width = 2 if token in _TWO_ARGS else 1
            todo.append(i + 1 + width)
            if any(a in _KNOWN_WORDS for a in tokens[i + 1 : i + 1 + width]):
                todo.append(i + 1)
    return [(tokens[i], tokens[i + 1 : ends[i + 1]]) for i in sorted(starts)]


def _action_ends(tokens: list[str]) -> list[int]:
    """どの位置から始めたときの :func:`action_end` も、1 回の走査で。"""
    ends = [len(tokens)] * (len(tokens) + 1)
    semicolon = plus = len(tokens)
    for j in range(len(tokens) - 1, -1, -1):
        if tokens[j] == ";":
            semicolon = j
        if tokens[j] == "{}" and j + 1 < len(tokens) and tokens[j + 1] == "+":
            plus = j + 1
        ends[j] = min(semicolon, plus)
    return ends


def action_end(tokens: list[str], start: int) -> int:
    """``start`` から始まる -exec などの引数の終わり（``;`` か ``{}`` の直後の ``+``）。"""
    for j in range(start, len(tokens)):
        if tokens[j] == ";" or (tokens[j] == "+" and j > start and tokens[j - 1] == "{}"):
            return j
    return len(tokens)


def _child(node: _Node, at: int) -> _Node:
    child = node[at]
    assert isinstance(child, tuple)
    return child


def _args(node: _Node) -> list[str]:
    args = node[2]
    assert isinstance(args, list)
    return args


def _dot_named(written: str) -> bool:
    return os.path.basename(written.rstrip("/")) in (".", "..")


def _depth_option(tokens: list[str], option: str) -> int | None:
    value = None
    for i, token in enumerate(tokens[:-1]):
        if token == option and tokens[i + 1].isdigit():
            value = int(tokens[i + 1])
    return value


def _matches(value: str, pattern: str, *, fold: bool) -> bool | None:
    """find の型が ``value`` に合うか（find の種類や言語の設定で違いうるなら ``None``）。"""
    readings = [(value, pattern, False)]
    if not (value.isascii() and pattern.isascii()):
        # In the C locale ? and a bracket stand for one byte of a character
        value_bytes, pattern_bytes = _byte_text(value), _byte_text(pattern)
        if value_bytes is None or pattern_bytes is None:
            return None
        readings.append((value_bytes, pattern_bytes, True))
    reads = [(text, _pattern_reads(written, fold, raw)) for text, written, raw in readings]
    # In a UTF-8 locale a BSD find matches nothing to a pattern that is not UTF-8
    if _byte_text(pattern, strict=True) is not None and all(
        sure is not None and sure.fullmatch(text) for text, (sure, _) in reads
    ):
        return True
    return None if any(maybe.fullmatch(text) for text, (_, maybe) in reads) else False


def _byte_text(text: str, *, strict: bool = False) -> str | None:
    """``text`` の UTF-8 のバイトを 1 字ずつにした文字列（バイトにできなければ None）。"""
    try:
        return text.encode("utf-8", "strict" if strict else "surrogateescape").decode("latin-1")
    except UnicodeEncodeError:
        return None


@lru_cache(maxsize=256)
def _pattern_reads(
    pattern: str, fold: bool, raw: bool
) -> tuple[re.Pattern[str] | None, re.Pattern[str]]:
    """find が必ず合わせる名前と、合わせうる名前の正規表現（前者は読み切れなければ None）。"""
    parts, rest = _read_pattern(pattern, fold, raw)
    sure = None if rest else _compile([None if p is None else _char_regex(p[0]) for p in parts])
    maybe = [None if p is None else _char_regex(p[1]) for p in parts]
    return sure, _compile(maybe + [None] if rest else maybe)


def _read_pattern(pattern: str, fold: bool, raw: bool) -> tuple[list[_Part | None], bool]:
    """find の型を 1 字ずつの部品（None は *）に読む。真なら、その後ろは何にでも合いうる。"""
    # raw: each character of the pattern stands for one byte
    parts: list[_Part | None] = []
    if len(pattern) > _MAX_PATTERN:
        return parts, True
    i = 0
    while i < len(pattern):
        char = pattern[i]
        if char == "*":
            parts.append(None)
        elif char == "?":
            parts.append(_ANY)
        elif char == "\\" and i + 1 == len(pattern):
            # glibc matches nothing to a trailing backslash, and a BSD find may match it to itself
            parts.append(((frozenset(), False), (frozenset("\\"), False)))
        elif char == "\\":
            i += 1
            parts.append(_literal(pattern[i], fold, raw))
        elif char == "[":
            bracket = _bracket(pattern, i, fold, raw)
            if bracket is None:
                return parts, True
            part, i = bracket
            parts.append(part)
            continue
        else:
            parts.append(_literal(char, fold, raw))
        i += 1
    return parts, False


def _literal(char: str, fold: bool, raw: bool) -> _Part:
    """型の字 ``char``（エスケープした字も）の部品。"""
    own = frozenset(char)
    folds = _folds(char, raw)
    cased = char.lower() != char.upper()
    if not fold or not (cased or folds):
        return (own, False), (own, False)
    if char.isascii():
        cases = frozenset((char.lower(), char.upper()))
        # A Turkish locale folds I to a dotless i, so i and I may not match there; a non-ASCII
        # letter such as the Kelvin sign may fold to an ASCII one
        return (own if char in "iI" else cases, False), (cases, True)
    # A byte that Latin-1 gives no case is read as itself and its ASCII folds only
    return (own, False), (own | frozenset(folds), cased)


def _folds(char: str, raw: bool) -> str:
    """ASCII でない字（``raw`` ならバイト）``char`` に、大小の畳み方で合いうる ASCII の英字。"""
    return (_BYTE_FOLDS if raw else _CHAR_FOLDS).get(char, "")


def _bracket(pattern: str, start: int, fold: bool, raw: bool) -> tuple[_Part, int] | None:
    """``pattern[start]`` の ``[`` から読んだ部品と続きの位置（find で読みの分かれる形は None）。"""
    k = start + 1
    caret = pattern[k : k + 1] == "^"
    negate = caret or pattern[k : k + 1] == "!"
    k += negate
    if caret and pattern[k : k + 1] == "]":
        # glibc with POSIXLY_CORRECT takes ^ as a member and closes the bracket at this ]
        return None
    items: list[tuple[str, ...]] = []
    while pattern[k : k + 1] != "]" or not items:
        if k >= len(pattern):
            # An unclosed [ matches itself with glibc and makes the pattern match nothing on macOS
            return ((frozenset(), False), (frozenset("["), False)), start + 1
        read = _bracket_item(pattern, k)
        # macOS drops a range that comes after a class in the same bracket
        if read is None or (read[0][0] == "r" and any(i[0] in (":", "=") for i in items)):
            return None
        item, k = read
        items.append(item)
    reads = [
        (char, _bracket_level(items, char, negate, caret, fold, raw)) for char in sorted(_ASCII)
    ]
    sure = frozenset(char for char, level in reads if level == 2)
    maybe = frozenset(char for char, level in reads if level)
    # Whether a bracket matches a non-ASCII character depends on the locale
    return ((sure, False), (maybe, True)), k + 1


def _bracket_item(pattern: str, k: int) -> tuple[tuple[str, ...], int] | None:
    """角かっこの中の ``pattern[k]`` から読んだ要素と続きの位置（読みの分かれる形は None）。"""
    if pattern[k] == "[" and pattern[k + 1 : k + 2] in (":", "=", "."):
        kind = pattern[k + 1]
        close = pattern.find(kind + "]", k + 2)
        name = pattern[k + 2 : close]
        known = name in _CLASSES if kind == ":" else len(name) == 1
        # find versions differ on an unknown class, a longer name and a range from such an item
        if close < 0 or not known or "\\" in name or _range_follows(pattern, close + 2):
            return None
        return (kind, name), close + 2
    # macOS and glibc read a backslash in a bracket in different ways
    if pattern[k] == "\\":
        return None
    if not _range_follows(pattern, k + 1):
        return ("c", pattern[k]), k + 1
    last = pattern[k + 2]
    if last == "\\" or (last == "[" and pattern[k + 3 : k + 4] in (":", "=", ".")):
        return None
    return ("r", pattern[k], last), k + 3


def _range_follows(pattern: str, k: int) -> bool:
    return pattern[k : k + 1] == "-" and pattern[k + 1 : k + 2] not in ("]", "")


def _bracket_level(
    items: list[tuple[str, ...]], char: str, negate: bool, caret: bool, fold: bool, raw: bool
) -> int:
    """ASCII の字 ``char`` が角かっこに合うか（0 は合わない、1 は find によって、2 は合う）。"""
    inner = max(_item_level(item, char, fold, raw) for item in items)
    if not negate:
        return inner
    # glibc with POSIXLY_CORRECT takes a leading ^ as a member, not as a negation
    other = max(inner, _item_level(("c", "^"), char, fold, raw)) if caret else 2 - inner
    return 2 - inner if 2 - inner == other else 1


def _item_level(item: tuple[str, ...], char: str, fold: bool, raw: bool) -> int:
    """ASCII の字 ``char`` が角かっこの要素に合うか（0・1・2）。"""
    kind, value = item[0], item[1]
    folded = char.lower() if fold else char
    if kind == "c":
        if fold and char != value and char.lower() == value.lower() == "i":
            # A Turkish locale folds I to a dotless i, so i and I may not match there
            return 1
        if value.isascii():
            return 2 if folded == (value.lower() if fold else value) else 0
        return 1 if fold and char in _folds(value, raw) else 0
    if kind == "r":
        return _range_level(value, item[2], char, fold)
    if kind == ":":
        # FreeBSD tests the folded character against the class, glibc the one in the name
        members = _CLASSES[value]
        here, there = char in members, folded in members
        return 2 if here and there else 1 if here or there else 0
    if kind in ("=", ".") and value.isascii():
        if kind == "=" and {char, value} <= set("iIyY") and (char != value or fold and char == "I"):
            # macOS takes i and y as equivalent in Lithuanian and Latvian, and folds I out of its
            # own class in Turkish
            return 1
        if char == value:
            return 2
        # glibc compares these to the character as written, a BSD find to the folded one,
        # and a locale may take characters that differ only in case as equivalent
        return 1 if (fold or kind == "=") and char.lower() == value.lower() else 0
    return 1


def _range_level(low: str, high: str, char: str, fold: bool) -> int:
    """ASCII の字 ``char`` が範囲 ``low``〜``high`` に入るか（0・1・2。端が英数字でなければ 1）。"""
    if not (low + high).isalnum() or not (low + high).isascii():
        return 1
    seen = set()
    for ranks in _range_orders(fold):
        rank = ranks.get(char)
        seen.add(rank is not None and ranks[low] <= rank <= ranks[high])
    return 2 if seen == {True} else 0 if seen == {False} else 1


@lru_cache(maxsize=2)
def _range_orders(fold: bool) -> tuple[dict[str, int], ...]:
    """macOS と GNU の find が C と UTF-8 の言語の設定で範囲に使う字の順。"""
    # Each ranks the ASCII characters from low to high (ties share a rank), and a character with
    # no rank is in no range whose ends are letters or digits; fold folds the ends and the character
    lower = string.ascii_lowercase
    other = "".join(c for c in sorted(_ASCII) if not c.isalnum())
    code = {c: ord(c.lower() if fold else c) for c in _ASCII}
    iso = [*string.digits, *([c + c.upper() for c in lower] if fold else [*lower, *lower.upper()])]
    orders = [code, _ranks(iso)]
    # GNU puts I and i below every other character in Turkish and Kurdish, and y in Latvian
    for plain, folded in ((("I", "i"), ("I", "i")), (("i", "I"), ("Ii",)), (("y", "Y"), ("Yy",))):
        rest = [group for group in iso if not set(group) & set("".join(plain))]
        orders.append(_ranks([*(folded if fold else plain), other, *rest]))
    # macOS orders letters as a dictionary does, Lithuanian and Latvian put y after i, Estonian z
    # after s, and Turkish I before i
    for seq, upper_first in (
        (lower, ""),
        ("abcdefghiyjklmnopqrstuvwxz", ""),
        ("abcdefghijklmnopqrsztuvwxy", ""),
        (lower, "i"),
    ):
        cases = [(c.upper(), c) if c in upper_first else (c, c.upper()) for c in seq]
        letters = [a + b for a, b in cases] if fold else [k for pair in cases for k in pair]
        orders.append(_ranks([*string.digits, *letters]))
    return tuple(orders)


def _ranks(groups: Sequence[str]) -> dict[str, int]:
    """字の組の並びを、組ごとの順位にする（同じ組の字は同じ順位）。"""
    return {char: rank for rank, group in enumerate(groups) for char in group}


def _char_regex(chars: _Chars) -> str:
    """部品が合う字（真なら ASCII でない字すべても）の 1 字の正規表現。"""
    members, wide = chars
    if wide:
        # Spell a set with every non-ASCII character as the ASCII ones it leaves out
        left = _spans(_ASCII - members)
        return f"[^{left}]" if left else "."
    body = _spans(members)
    return f"[{body}]" if body else "(?!)"


def _spans(chars: frozenset[str]) -> str:
    """字の集まりを、続いた符号の範囲を並べた角かっこの中身にする。"""
    spans: list[list[int]] = []
    for code in sorted(map(ord, chars)):
        if spans and spans[-1][1] == code - 1:
            spans[-1][1] = code
        else:
            spans.append([code, code])
    return "".join(f"\\U{low:08x}-\\U{high:08x}" for low, high in spans)


def _compile(parts: list[str | None]) -> re.Pattern[str]:
    """1 字の正規表現の並び（None は *）を、名前全体に合わせる正規表現にする。"""
    runs = [""]
    for part in parts:
        if part is None:
            runs.append("")
        else:
            runs[-1] += part
    regex = runs[0]
    if len(runs) > 1:
        # Like fnmatch.translate: a run between stars takes the first place it fits, for good
        regex += "".join(f"(?>.*?{run})" for run in runs[1:-1] if run) + ".*" + runs[-1]
    return re.compile(regex, re.DOTALL)


def _matches_below(shown: str, pattern: str, *, fold: bool) -> bool | None:
    """``shown`` の中のパスすべてについて、``pattern`` に当たるか（決まらなければ ``None``）。"""
    prefix = shown if shown.endswith("/") else shown + "/"
    if fold:
        # The answer holds only when every locale's case folding gives it
        pairs = zip(_case_folds(prefix), _case_folds(pattern), strict=True)
        answers = {_matches_below(name, written, fold=False) for name, written in pairs}
        return answers.pop() if len(answers) == 1 else None
    head = next((pattern[:i] for i, ch in enumerate(pattern) if ch in _GLOB), pattern)
    if not (prefix.startswith(head) or head.startswith(prefix)):
        return False
    # 中のパスは prefix の後に何かが続くので、head の後が * だけなら必ず当たる
    return True if pattern == head + "*" and prefix.startswith(head) else None


def _case_folds(text: str) -> list[str]:
    """``text`` を、C・トルコ語・ほかの UTF-8 の言語の設定の大小の畳み方で畳んだもの。"""
    # The C locale folds ASCII letters only, and a Turkish locale folds I to a dotless i

    def one(char: str, turkish: bool) -> str:
        if turkish and char == "I":
            return "ı"
        low = "i" if char == "İ" else char.lower()
        return low if len(low) == 1 else char

    ascii_only = "".join(char.lower() if char.isascii() else char for char in text)
    return [
        ascii_only,
        *("".join(one(char, turkish) for char in text) for turkish in (False, True)),
    ]


def _type_is(entry: FindEntry, letters: str, *, follow: bool) -> bool | None:
    checks = [_TYPES.get(letter) for letter in letters.split(",")]
    if any(check is None for check in checks):
        return None
    if entry.kind and not (follow and entry.kind == "l"):
        return entry.kind in letters.split(",")
    try:
        mode = (os.stat(entry.path) if follow else os.lstat(entry.path)).st_mode
    except OSError:
        try:
            mode = os.lstat(entry.path).st_mode
        except OSError:
            return None
    return any(check(mode) for check in checks if check is not None)


def _empty(path: str, *, follow: bool) -> bool | None:
    try:
        info = os.stat(path) if follow else os.lstat(path)
        if stat.S_ISDIR(info.st_mode):
            return not os.listdir(path)
        return stat.S_ISREG(info.st_mode) and info.st_size == 0
    except OSError:
        return None
