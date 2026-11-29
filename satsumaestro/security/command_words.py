"""シェルのコマンドを、引用を見分けて語と記号に分ける（守りの検査が共有する読み方）。"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from itertools import pairwise
from typing import NamedTuple

# 長い物から当てる。引用やエスケープの中の記号は語の一部になる
_SEPARATORS = (";;&", ";;", ";&", "&&", "||", "|&", ";", "&", "|", "(", ")")
_REDIRECTS = ("&>>", "<<<", "<<-", "&>", ">>", ">|", ">&", "<<", "<&", "<>", ">", "<")
_OPERATORS = sorted((*_SEPARATORS, *_REDIRECTS), key=len, reverse=True)
_HEREDOCS = frozenset({"<<", "<<-"})
_BLANKS = " \t"
MAX_DEPTH = 8
_DQUOTE_ESCAPES = '"\\$`\n'
_BACKQUOTE_ESCAPE = re.compile(r"\\([\\`$])")
_BACKQUOTE_ESCAPE_IN_DQUOTES = re.compile(r"\\([\\`$\"])")
# コマンドの位置に来たときだけ予約語として読む語
_KEYWORDS = frozenset(
    {"if", "then", "else", "elif", "fi", "do", "done", "while", "until", "esac", "{", "}", "!"}
)
# 予約語の time が前に付く物（それ以外の time は包みのコマンドとして読む）
_TIMED = frozenset({"{", "!", "if", "while", "until", "for", "select", "case", "[[", "function"})
_CASE_ENDS = frozenset({";;", ";&", ";;&"})
# 複合コマンドの始めの予約語と、それを閉じる予約語
_BLOCKS = {
    "{": "}",
    "if": "fi",
    "while": "done",
    "until": "done",
    "for": "done",
    "select": "done",
    "case": "esac",
}
_SEQUENCE = re.compile(
    r"(-?\d+)\.\.(-?\d+)(?:\.\.(-?\d+))?|([A-Za-z])\.\.([A-Za-z])(?:\.\.(-?\d+))?"
)
# ブレース展開で作る語の数・入れ子・読む文字の数の上限（超えたら読み切れないとして断る）
_MAX_BRACE_WORDS = 1024
_MAX_BRACE_NESTING = 64
_MAX_BRACE_SCAN = 2_000_000
# 関数を呼んで本体を読み直す字句の数の上限（1 つの読みの中の合計）
_MAX_CALLED_TOKENS = 20_000
_ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\+?=")
_ANSI_ESCAPES = {
    **dict(zip("abeEfnrtv", (7, 8, 27, 27, 12, 10, 13, 9, 11), strict=True)),
    **{c: ord(c) for c in "\\'\"?"},
}
_OCTAL = frozenset("01234567")
_HEX = frozenset("0123456789abcdefABCDEF")


class CommandTooComplex(ValueError):
    """展開や入れ子が上限を超え、守りが読み切れないコマンド。"""


class Token(NamedTuple):
    """語・区切り（``op``）・リダイレクト・ヒアドキュメントの本文・語の中の置き換えの中身。"""

    text: str
    kind: str


def tokenize(command: str, *, complete_lines: bool = False) -> list[Token] | None:
    """語と記号の並び。引用が閉じなければ ``None``（``complete_lines`` ならその行より前の分）。"""
    # シェルは閉じない引用の行に来るまで、前の行を動かしている
    return _Lexer(command, complete_lines=complete_lines).run()


@dataclass(eq=False)
class Scope:
    """``( … )`` や置き換えのように、外と分けた環境（cd などが外へ効かない）。"""

    outer: Scope | None = None


class Functions:
    """定義を読み終えた関数の本体の字句と、呼んで読み直した字句の数（入れ子の読みと分け合う）。"""

    def __init__(
        self, bodies: dict[str, list[Token]] | None = None, spent: list[int] | None = None
    ) -> None:
        self.bodies = bodies or {}
        self.spent = [0] if spent is None else spent

    def defined(self, name: str, body: list[Token]) -> Functions:
        """関数 ``name`` を定義した後の表（前の表は変えない）。"""
        return Functions({**self.bodies, name: body}, self.spent)

    def called(self, words: list[str]) -> list[Token] | None:
        """関数を呼ぶ単純コマンド（代入と time の後ろの名前）なら、その本体の字句。"""
        i = 0
        while i < len(words) and (_ASSIGNMENT.match(words[i]) or words[i] in ("time", "-p", "--")):
            i += 1
        body = self.bodies.get(words[i]) if i < len(words) else None
        if body is not None:
            self.spent[0] += len(body)
            if self.spent[0] > _MAX_CALLED_TOKENS:
                limit = _MAX_CALLED_TOKENS
                raise CommandTooComplex(f"called functions take more than {limit} tokens to read")
        return body


@dataclass
class Command:
    """単純コマンドの語と、ヒアドキュメントと ``<<<`` で渡す入力（すべて）と、動く環境。"""

    words: list[str] = field(default_factory=list)
    inputs: list[str] = field(default_factory=list)
    # None は読んだ文そのものが動く環境
    scope: Scope | None = field(default=None, compare=False, repr=False)
    # このコマンドが動くときに定義を読み終えている関数
    functions: Functions = field(default_factory=Functions, compare=False, repr=False)
    # && や || の後、if・while・for・case などの中のように、動かないかもしれないか
    conditional: bool = field(default=False, compare=False, repr=False)


class Shape(NamedTuple):
    """トークンごとの動く環境・定義を読み終えている関数・動かないかもしれないか。"""

    scopes: list[Scope | None]
    functions: list[Functions]
    conditional: list[bool]
    # 関数の定義の名前の部分（function・名前・( と )）の位置。コマンドではない
    names: set[int]


def commands(
    tokens: list[Token],
    depth: int = 0,
    scope: Scope | None = None,
    functions: Functions | None = None,
) -> list[Command]:
    """単純コマンドごとの語と入力（予約語・リダイレクトとその行き先・for と case の語は除く）。"""
    return _Commands(tokens, depth, scope=scope, functions=functions).run()


def scopes(tokens: list[Token]) -> list[Scope | None]:
    """トークンごとの動く環境（``(`` は中の、``)`` は外の環境）。"""
    return shape(tokens).scopes


def shape(tokens: list[Token], functions: Functions | None = None) -> Shape:
    """トークンごとの :class:`Shape`。"""
    reader = _Commands(tokens, 0, shape_only=True, functions=functions)
    reader.run()
    return Shape(reader.scopes, reader.known_at, reader.cond_at, reader.names)


def segments(tokens: list[Token], depth: int = 0) -> list[list[str]]:
    """単純コマンドごとの語。"""
    return [command.words for command in commands(tokens, depth)]


def command_start(words: list[str]) -> list[str]:
    """先頭の予約語（``then``・``do``・``{``・``!`` など）を除いた語。"""
    i = 0
    while i < len(words) and words[i] in _KEYWORDS:
        i += 1
    return words[i:]


def substitutions(text: str) -> list[str]:
    """``text`` の中の ``$(…)`` とバッククォートの中身（入れ子の内側は中身の側で読む）。"""
    found: list[str] = []
    i = 0
    while i < len(text):
        c = text[i]
        if c == "\\":
            i += 2
        elif text.startswith("$(", i):
            end = _substitution_end(text, i + 2, 0)
            end = len(text) if end is None else end
            found.append(text[i + 2 : end])
            i = end + 1
        elif c == "`":
            end = _backquote_end(text, i + 1)
            found.append(_BACKQUOTE_ESCAPE.sub(r"\1", text[i + 1 : end]))
            i = end + 1
        else:
            i += 1
    return found


def _substitution_end(text: str, start: int, level: int) -> int | None:
    """``$(`` の後の ``start`` から中身を読み、閉じる ``)`` の位置。閉じなければ ``None``。"""
    if level >= MAX_DEPTH:
        end = _closing_paren(text, start)
        return None if end >= len(text) else end
    lexer = _Lexer(text, start=start, level=level + 1)
    lexer.run()
    return lexer.end


def _backquote_end(text: str, i: int) -> int:
    """``i`` から始まるバッククォートの中身を閉じる位置。無ければ末尾。"""
    while i < len(text) and text[i] != "`":
        i += 2 if text[i] == "\\" else 1
    return min(i, len(text))


def _closing_paren(text: str, i: int) -> int:
    """``i`` から始まる中身を閉じる ``)`` の位置（引用の中の括弧は数えない）。無ければ末尾。"""
    level = 0
    quote = ""
    while i < len(text):
        c = text[i]
        if c == "\\" and quote != "'":
            i += 2
            continue
        if quote:
            quote = "" if c == quote else quote
        elif c in "'\"":
            quote = c
        elif c == "(":
            level += 1
        elif c == ")":
            if level == 0:
                return i
            level -= 1
        i += 1
    return len(text)


# 語の 1 字と引用の種類（"" は引用なし・ほかはバックスラッシュか引用符）
_Chars = list[tuple[str, str]]
_BACKSLASH = "\\"
_QUOTE = "'"
_OPEN = ("{", "")
_CLOSE = ("}", "")
_COMMA = (",", "")
_DOT = (".", "")


class _Budget:
    """ブレース展開で、まだ読める文字の数（読んだ字と作った語の字を数える）。"""

    def __init__(self) -> None:
        self.chars = _MAX_BRACE_SCAN

    def scan(self, count: int) -> None:
        self.chars -= count
        if self.chars < 0:
            raise CommandTooComplex(f"braces take more than {_MAX_BRACE_SCAN} characters to expand")


def _words_fit(count: int) -> None:
    if count > _MAX_BRACE_WORDS:
        raise CommandTooComplex(f"braces expand to more than {_MAX_BRACE_WORDS} words")


class _Braces(NamedTuple):
    """括弧を始めにできる ``{`` と閉じる位置、対応、``,``・``{``・引用した字の数（累計）。"""

    starts: list[tuple[int, int]]
    ends: dict[int, int]
    commas: list[int]
    opens: list[int]
    quoted: list[int]


def _brace_words(pieces: list[tuple[str, str]]) -> list[str] | None:
    """引用していない ``{a,b}``・``{1..3}`` を展開した語。展開する物が無ければ ``None``。"""
    if not any("{" in piece and not kind for piece, kind in pieces):
        return None
    # 空の引用も 1 字（空）として置き、前後の字が続いていないことを残す
    chars = [(c, kind) for piece, kind in pieces for c in (piece or [""])]
    expanded = _expand_braces(chars, _Budget(), 0)
    if expanded == [chars]:
        return None
    # 展開で空になった語は消える（空の引用を含む語は残る）
    return ["".join(c for c, _ in word) for word in expanded if word]


def _expand_braces(chars: _Chars, budget: _Budget, nesting: int) -> list[_Chars]:
    """bash と同じく、最初の括弧の前・中の選択肢それぞれ・後ろを展開して掛け合わせる。"""
    found = _brace_at(chars, budget)
    if found is None:
        return [chars]
    if nesting >= _MAX_BRACE_NESTING:
        raise CommandTooComplex(f"braces are nested more than {_MAX_BRACE_NESTING} deep")
    start, end, parts = found
    middles: list[_Chars] = []
    for part in parts:
        middles.extend(_expand_braces(part, budget, nesting + 1))
        _words_fit(len(middles))
    tails = _expand_braces(chars[end + 1 :], budget, nesting + 1)
    _words_fit(len(middles) * len(tails))
    head = chars[:start]
    budget.scan(
        len(middles) * len(tails) * len(head)
        + len(tails) * sum(map(len, middles))
        + len(middles) * sum(map(len, tails))
    )
    return [head + middle + tail for middle in middles for tail in tails]


def _brace_at(chars: _Chars, budget: _Budget) -> tuple[int, int, list[_Chars]] | None:
    """最初に展開する括弧の位置と、中の選択肢か並び。展開する括弧が無ければ ``None``。"""
    budget.scan(len(chars))
    braces = _braces(chars)
    for start, end in braces.starts:
        inner = start + 1
        # 中に , があれば（引用の中でも）選択肢。分けるのは同じ深さの引用していない , だけ
        if braces.commas[end] > braces.commas[inner]:
            cuts = []
            i = inner
            while i < end:
                if chars[i] == _COMMA:
                    cuts.append(i)
                i = braces.ends[i] + 1 if chars[i] == _OPEN else i + 1
            return start, end, [chars[a + 1 : b] for a, b in pairwise([start, *cuts, end])]
        # 並びは括弧も引用も含まない。並びでなければ、次の括弧を探す
        if braces.opens[end] == braces.opens[inner] and braces.quoted[end] == braces.quoted[inner]:
            values = _sequence("".join(c for c, _ in chars[inner:end]))
            if values is not None:
                return start, end, [[(c, "") for c in value] for value in values]
    return None


def _braces(chars: _Chars) -> _Braces:
    """語を読んで、括弧を始めにできる ``{`` と、bash がそれを閉じる ``}`` の位置を集める。"""
    n = len(chars)
    ends: dict[int, int] = {}
    stack: list[int] = []
    commas, opens, quoted = [0], [0], [0]
    for j, (c, kind) in enumerate(chars):
        if (c, kind) == _OPEN:
            stack.append(j)
        elif (c, kind) == _CLOSE and stack:
            ends[stack.pop()] = j
        commas.append(commas[-1] + (c == "," and kind != _BACKSLASH))
        opens.append(opens[-1] + ((c, kind) == _OPEN))
        quoted.append(quoted[-1] + bool(kind))
    # 同じ深さをたどり（{ は対応の後へ飛ぶ）、, か .. の後で最初の } が閉じる位置
    first: list[int | None] = [None] * (n + 1)
    after: list[int | None] = [None] * (n + 1)
    for k in range(n - 1, -1, -1):
        here = chars[k]
        if here == _OPEN:
            pair = ends.get(k)
            if pair is not None:
                first[k], after[k] = first[pair + 1], after[pair + 1]
        elif here == _CLOSE:
            first[k], after[k] = k, after[k + 1]
        elif here == _COMMA or (
            here == _DOT and chars[k + 1 : k + 2] == [_DOT] and chars[k + 2 : k + 3] != [_CLOSE]
        ):
            first[k] = after[k] = first[k + 1]
        else:
            first[k], after[k] = first[k + 1], after[k + 1]
    starts: list[tuple[int, int]] = []
    skip_to = -1
    for k in range(n):
        if k <= skip_to or chars[k] != _OPEN:
            continue
        if k and chars[k - 1] == ("$", ""):
            # ${…} の中の括弧は展開しない
            skip_to = ends.get(k, n)
            continue
        leading = not k or (chars[k - 1][0] in " \t" and chars[k - 1][1] == _BACKSLASH)
        end = after[k + 1]
        if end is not None and not (leading and chars[k + 1 : k + 2] == [_CLOSE]):
            starts.append((k, end))
    return _Braces(starts, ends, commas, opens, quoted)


def _sequence(text: str) -> list[str] | None:
    """``1..5``・``01..10..3``・``a..e`` の並び。並びでなければ ``None``。"""
    match = _SEQUENCE.fullmatch(text)
    if match is None:
        return None
    first, last, step = match[1] or match[4], match[2] or match[5], match[3] or match[6]
    letters = match[4] is not None
    try:
        low, high = (ord(first), ord(last)) if letters else (int(first), int(last))
        stride = abs(int(step or 1)) or 1
    except ValueError:
        raise CommandTooComplex("a brace sequence has numbers too long to read") from None
    if abs(high - low) // stride >= _MAX_BRACE_WORDS:
        raise CommandTooComplex(f"braces expand to more than {_MAX_BRACE_WORDS} words")
    values = range(low, high + 1, stride) if low <= high else range(low, high - 1, -stride)
    if letters:
        return [chr(v) for v in values]
    padded = any(len(e.lstrip("-")) > 1 and e.lstrip("-").startswith("0") for e in (first, last))
    width = max(len(first), len(last)) if padded else 0
    return [str(v).zfill(width) for v in values]


def _ansi_c(body: str) -> str:
    """``$'…'`` の中身を bash と同じに解いた文字列（NUL があればそこで切れる）。"""
    out = bytearray()
    i = 0
    while i < len(body):
        c, nxt = body[i], body[i + 1 : i + 2]
        if c != "\\" or not nxt:
            out += c.encode("utf-8", "surrogatepass")
            i += 1
            continue
        i += 2
        if nxt in _ANSI_ESCAPES:
            out.append(_ANSI_ESCAPES[nxt])
        elif nxt in _OCTAL:
            digits = _digits(body, i - 1, _OCTAL, 3)
            out.append(int(digits, 8) & 0xFF)
            i += len(digits) - 1
        # \u と \U を解かない古い bash でも、解いた名前で見ておけば取りこぼさない
        elif nxt in "xuU" and (digits := _digits(body, i, _HEX, {"x": 2, "u": 4, "U": 8}[nxt])):
            value = int(digits, 16)
            if nxt == "x":
                out.append(value)
            else:
                out += chr(min(value, 0x10FFFF)).encode("utf-8", "surrogatepass")
            i += len(digits)
        elif nxt == "c":
            # バイトで読む（多バイトの字は最初のバイトだけ）。末尾の \c は \ だけが残る
            ch = body[i : i + 1]
            raw = (ch.upper() if ch.isascii() else ch).encode("utf-8", "surrogatepass")
            out += bytes([raw[0] & 0x1F]) + raw[1:] if raw else b"\\"
            i += 1
        else:
            out += (c + nxt).encode("utf-8", "surrogatepass")
    return bytes(out).split(b"\0", 1)[0].decode("utf-8", "surrogateescape")


def _digits(text: str, i: int, allowed: frozenset[str], limit: int) -> str:
    """``i`` から続く ``allowed`` の文字（``limit`` 字まで）。"""
    end = i
    while end < len(text) and end - i < limit and text[end] in allowed:
        end += 1
    return text[i:end]


class _Commands:
    """語と記号の並びを、予約語と for・case の作りを見分けて単純コマンドに分ける。"""

    def __init__(
        self,
        tokens: list[Token],
        depth: int,
        *,
        shape_only: bool = False,
        scope: Scope | None = None,
        functions: Functions | None = None,
    ) -> None:
        self.tokens = tokens
        self.depth = depth
        self.shape_only = shape_only
        self.scope = scope
        self.known = Functions() if functions is None else functions
        self.outer: list[Scope | None] = []
        self.scopes: list[Scope | None] = []
        self.known_at: list[Functions] = []
        self.cond_at: list[bool] = []
        self.names: set[int] = set()
        # 外の複合コマンドから受けた「動かないかもしれない」と、今の並びが && か || の後か
        self.inherited = False
        self.chained = False
        self.saved: list[tuple[bool, bool]] = []
        self.found: list[Command] = [self.command()]
        self.awaiting: list[Command] = []
        # 開いている複合コマンドの (閉じる語, 外の環境, 本体なら関数の名前, 始めの位置)
        self.blocks: list[tuple[str, Scope | None, str | None, int]] = []
        # 本体が ( … ) の関数の (名前, 括弧の深さ, 始めの位置)
        self.paren_bodies: list[tuple[str, int, int]] = []
        self.body_next: str | None = None
        self.start = True
        self.cases = 0
        self.pattern = False
        self.pattern_begins = False

    def run(self) -> list[Command]:
        redirect: str | None = None
        i = 0
        while i < len(self.tokens):
            text, kind = self.tokens[i]
            if self.pattern and self.in_pattern(text, kind, i):
                pass
            elif kind == "redirect":
                redirect = text
            elif kind == "op":
                redirect = None
                body = self.body_next
                self.body_next = body if text == "\n" else None
                self.enter(text, i, body)
                self.separate(text)
            elif kind == "word" and redirect is not None:
                if redirect == "<<<":
                    self.found[-1].inputs.append(text)
                elif redirect in _HEREDOCS:
                    self.awaiting.append(self.found[-1])
                redirect = None
            elif kind == "word" and self.start:
                i = self.command_word(i)
            elif kind == "word":
                self.found[-1].words.append(text)
            elif kind in ("heredoc", "heredoc-literal"):
                owner = self.awaiting.pop(0) if self.awaiting else None
                if owner is not None:
                    owner.inputs.append(text)
                if kind == "heredoc" and not self.shape_only:
                    # 区切りを引用しないヒアドキュメントは、渡す先のコマンドが動く前に
                    # 本文の $(…) と `…` を、そのコマンドの環境で実行する
                    at = next((n for n, c in enumerate(self.found) if c is owner), -1)
                    outer = self.scope if owner is None else owner.scope
                    self.found[at:at] = [
                        command
                        for inner in substitutions(text)
                        for command in self.inner(inner, outer)
                    ]
            elif kind == "substitution" and not self.shape_only:
                # 語の中の置き換えは、そのコマンドより先に動く
                self.found[-1:-1] = self.inner(text, self.scope)
            self.scopes.extend([self.scope] * (i + 1 - len(self.scopes)))
            self.known_at.extend([self.known] * (i + 1 - len(self.known_at)))
            self.cond_at.extend([self.conditional] * (i + 1 - len(self.cond_at)))
            i += 1
        return [command for command in self.found if command.words]

    def inner(self, text: str, outer: Scope | None) -> list[Command]:
        """置き換えの中のコマンド（外と分けた環境で動く）。"""
        if self.depth >= MAX_DEPTH:
            raise CommandTooComplex(f"commands are nested more than {MAX_DEPTH} deep")
        tokens = tokenize(text, complete_lines=True) or []
        return commands(tokens, self.depth + 1, Scope(outer), self.known)

    def enter(self, op: str, i: int, body: str | None) -> None:
        """``(`` から対の ``)`` までを、外と分けた環境（サブシェル）にする。"""
        if op == "(":
            self.outer.append(self.scope)
            self.scope = Scope(self.scope)
            self.open_block(self.conditional)
            if body is not None:
                self.paren_bodies.append((body, len(self.outer), i))
        elif op == ")" and self.outer:
            if self.paren_bodies and self.paren_bodies[-1][1] == len(self.outer):
                name, _, start = self.paren_bodies.pop()
                self.known = self.known.defined(name, self.tokens[start : i + 1])
            self.scope = self.outer.pop()
            self.inherited, self.chained = self.saved.pop()

    @property
    def conditional(self) -> bool:
        return self.inherited or self.chained

    def command(self) -> Command:
        return Command(scope=self.scope, functions=self.known, conditional=self.conditional)

    def open_block(self, conditional: bool) -> None:
        """複合コマンドに入る。中のコマンドは、複合コマンドが動かないかもしれなければ同じ。"""
        self.saved.append((self.inherited, self.chained))
        self.inherited, self.chained = conditional, False

    def closes_case_pattern(self) -> bool:
        """ここまでの並びが case の型を読み終えたところで、次の ``)`` が型を閉じるか。"""
        self.run()
        return self.pattern and not self.pattern_begins

    def separate(self, op: str) -> None:
        if op in _CASE_ENDS and self.cases:
            self.pattern = self.pattern_begins = True
        if op in ("&&", "||"):
            self.chained = True
        elif op not in ("|", "|&", "(", ")"):
            self.chained = False
        self.start = True
        self.found.append(self.command())

    def in_pattern(self, text: str, kind: str, i: int) -> bool:
        """case の型の語と記号なら読み飛ばす。型でない物が来たらコマンドとして読み直す。"""
        if kind == "word" and text == "esac" and self.pattern_begins:
            self.cases -= 1
            self.pattern = False
            self.close(text, i)
            self.separate(text)
        elif kind == "word":
            self.pattern_begins = False
        elif kind == "op" and text == "\n":
            pass
        elif kind == "op" and text == "(" and self.pattern_begins:
            self.pattern_begins = False
        elif kind == "op" and text == "|" and not self.pattern_begins:
            pass
        elif kind == "op" and text == ")" and not self.pattern_begins:
            self.pattern = False
            self.separate(text)
        else:
            self.pattern = False
            return False
        return True

    def command_word(self, i: int) -> int:
        """コマンドの位置の語を読み、読み終えた最後の位置を返す。"""
        text = self.tokens[i].text
        body, self.body_next = self.body_next, None
        if text in _BLOCKS:
            # 関数の本体は定義では動かず、呼んだときに動く。中の cd は定義の後ろへ効かせない
            self.blocks.append((_BLOCKS[text], self.scope, body, i))
            # { … } はそのまま動く。if・while・for・case と関数の本体の中は動かないかもしれない
            self.open_block(self.conditional if text == "{" and body is None else True)
            self.restate(self.scope if body is None else Scope(self.scope))
        if text in _KEYWORDS:
            if text == "esac" and self.cases:
                self.cases -= 1
            self.close(text, i)
            return i
        if text == "function" and self.word_at(i + 1):
            self.body_next = self.tokens[i + 1].text
            end = i + 3 if self.op_at(i + 2, "(") and self.op_at(i + 3, ")") else i + 1
            self.names.update(range(i, end + 1))
            return end
        if "=" not in text and self.op_at(i + 1, "(") and self.op_at(i + 2, ")"):
            self.body_next = text
            self.names.update(range(i, i + 3))
            return i + 2
        if text == "coproc":
            return i + 1 if self.word_at(i + 1) and self.word_at(i + 2, "{") else i
        if text in ("for", "select") and self.word_at(i + 1):
            # for 名前 in 語… の語はコマンドでない。$( などの記号で読みをやめる
            if not self.word_at(i + 2, "in"):
                return i + 1
            end = i + 3
            while self.word_at(end):
                end += 1
            return end - 1
        if text == "case" and self.word_at(i + 1):
            end = i + 2
            while self.op_at(end, "\n"):
                end += 1
            if self.word_at(end, "in"):
                self.cases += 1
                self.pattern = self.pattern_begins = True
                return end
        if text == "time":
            end = i + 1
            while self.word_at(end, "-p") or self.word_at(end, "--"):
                end += 1
            if self.op_at(end, "(") or (self.word_at(end) and self.tokens[end].text in _TIMED):
                return end - 1
        self.found[-1].words.append(text)
        self.start = False
        return i

    def close(self, text: str, i: int) -> None:
        """複合コマンドを閉じる語なら閉じ、関数の本体なら外の環境に戻って定義を控える。"""
        if self.blocks and self.blocks[-1][0] == text:
            _, outer, body, start = self.blocks.pop()
            self.inherited, self.chained = self.saved.pop()
            if body is not None:
                self.known = self.known.defined(body, self.tokens[start : i + 1])
            self.restate(outer if body is not None else self.scope)

    def restate(self, scope: Scope | None) -> None:
        """環境を替え、まだ語の無い今のコマンドも今の環境・関数・動かないかもしれないかにする。"""
        self.scope = scope
        current = self.found[-1]
        if current.words:
            self.found.append(self.command())
        else:
            current.scope, current.functions = scope, self.known
            current.conditional = self.conditional

    def word_at(self, i: int, text: str | None = None) -> bool:
        if i >= len(self.tokens) or self.tokens[i].kind != "word":
            return False
        return text is None or self.tokens[i].text == text

    def op_at(self, i: int, text: str) -> bool:
        return i < len(self.tokens) and self.tokens[i] == Token(text, "op")


class _Lexer:
    def __init__(
        self, command: str, *, start: int = 0, level: int = 0, complete_lines: bool = False
    ) -> None:
        self.text = command
        self.i = start
        self.complete_lines = complete_lines
        self.complete = 0
        # level が 1 以上なら $( の中身を読み、閉じる ) の位置を end に置いて止まる
        self.level = level
        self.parens = 0
        self.end: int | None = None
        self.out: list[Token] = []
        self.word: list[tuple[str, str]] = []
        self.subs: list[str] = []
        self.in_word = False
        self.quoted = False
        self.heredoc_next: str | None = None
        self.heredocs: list[tuple[str, bool, bool]] = []

    def run(self) -> list[Token] | None:
        text = self.text
        while self.i < len(text) and self.end is None:
            c = text[self.i]
            if c in _BLANKS:
                self.flush()
                self.i += 1
            elif c == "\n":
                self.flush()
                self.out.append(Token("\n", "op"))
                self.i += 1
                self.read_heredocs()
                self.complete = len(self.out)
            elif c == "#" and not self.in_word:
                end = text.find("\n", self.i)
                self.i = len(text) if end < 0 else end
            elif c == "\\":
                self.backslash()
            elif c == "'":
                if not self.single_quote(self.i + 1):
                    return self.unclosed()
            elif c == "$" and text.startswith("$'", self.i):
                if not self.ansi_quote():
                    return self.unclosed()
            elif c == "$" and text.startswith('$"', self.i):
                # 訳の無い $"…" は二重引用と同じ
                self.i += 1
                if not self.double_quote():
                    return self.unclosed()
            elif c == '"':
                if not self.double_quote():
                    return self.unclosed()
            elif c == "`":
                closing = self.backquote(self.i + 1, _BACKQUOTE_ESCAPE)
                if closing is None:
                    return self.unclosed()
                self.word.append((text[self.i : closing + 1], _QUOTE))
                self.in_word = True
                self.i = closing + 1
            elif (op := _operator_at(text, self.i)) is not None:
                self.operator(op)
            else:
                self.word.append((c, ""))
                self.in_word = True
                self.i += 1
        self.flush()
        self.read_heredocs()
        return self.out

    def unclosed(self) -> list[Token] | None:
        return self.out[: self.complete] if self.complete_lines else None

    def flush(self) -> None:
        if not self.in_word:
            return
        text = "".join(piece for piece, _ in self.word)
        expanded = None
        if self.heredoc_next is not None:
            self.heredocs.append((text, self.heredoc_next == "<<-", self.quoted))
            self.heredoc_next = None
        else:
            expanded = _brace_words(self.word)
        self.out.extend(Token(word, "word") for word in ([text] if expanded is None else expanded))
        self.out.extend(Token(inner, "substitution") for inner in self.subs)
        self.word.clear()
        self.subs.clear()
        self.in_word = self.quoted = False

    def operator(self, op: str) -> None:
        # 2>file の 2 は語でなくリダイレクトの番号
        digits = "".join(piece for piece, _ in self.word).isdigit()
        if op in _REDIRECTS and self.in_word and not self.quoted and digits:
            self.word.clear()
            self.in_word = False
        self.flush()
        if self.level and op == "(":
            self.parens += 1
        elif self.level and op == ")":
            if self.parens:
                self.parens -= 1
            elif not _Commands(self.out, 0, shape_only=True).closes_case_pattern():
                self.end = self.i
                return
        kind = "redirect" if op in _REDIRECTS else "op"
        self.out.append(Token(op, kind))
        if op in _HEREDOCS:
            self.heredoc_next = op
        self.i += len(op)

    def backslash(self) -> None:
        nxt = self.text[self.i + 1 : self.i + 2]
        if nxt != "\n" and nxt:
            self.word.append((nxt, _BACKSLASH))
            self.in_word = self.quoted = True
        self.i += 2

    def single_quote(self, start: int) -> bool:
        end = self.text.find("'", start)
        if end < 0:
            return False
        self.word.append((self.text[start:end], _QUOTE))
        self.in_word = self.quoted = True
        self.i = end + 1
        return True

    def ansi_quote(self) -> bool:
        i = self.i + 2
        while i < len(self.text) and self.text[i] != "'":
            i += 2 if self.text[i] == "\\" else 1
        if i >= len(self.text):
            return False
        self.word.append((_ansi_c(self.text[self.i + 2 : i]), _QUOTE))
        self.in_word = self.quoted = True
        self.i = i + 1
        return True

    def double_quote(self) -> bool:
        text = self.text
        i = self.i + 1
        buf: list[str] = []
        while i < len(text) and text[i] != '"':
            if text[i] == "\\" and text[i + 1 : i + 2] in tuple(_DQUOTE_ESCAPES):
                if text[i + 1] != "\n":
                    buf.append(text[i + 1])
                i += 2
                continue
            # 二重引用の中でも $(…) と `…` は動く。中の引用は中身の側で閉じる
            end: int | None = i
            if text.startswith("$(", i):
                end = _substitution_end(text, i + 2, self.level)
                if end is not None:
                    self.subs.append(text[i + 2 : end])
            elif text[i] == "`":
                end = self.backquote(i + 1, _BACKQUOTE_ESCAPE_IN_DQUOTES)
            if end is None:
                return False
            buf.append(text[i : end + 1])
            i = end + 1
        if i >= len(text):
            return False
        self.word.append(("".join(buf), _QUOTE))
        self.in_word = self.quoted = True
        self.i = i + 1
        return True

    def backquote(self, start: int, escapes: re.Pattern[str]) -> int | None:
        """``start`` から始まるバッククォートの中身を置き換えとして控え、閉じる位置を返す。"""
        end = _backquote_end(self.text, start)
        if end >= len(self.text):
            return None
        self.subs.append(escapes.sub(r"\1", self.text[start:end]))
        return end

    def read_heredocs(self) -> None:
        """改行の後に続くヒアドキュメントの本文を、区切りの行まで 1 つの語として除けておく。"""
        for delimiter, strip_tabs, literal in self.heredocs:
            lines: list[str] = []
            while self.i < len(self.text):
                end = self.text.find("\n", self.i)
                end = len(self.text) if end < 0 else end
                line = self.text[self.i : end]
                self.i = end + 1
                if (line.lstrip("\t") if strip_tabs else line) == delimiter:
                    break
                lines.append(line)
            kind = "heredoc-literal" if literal else "heredoc"
            self.out.append(Token("\n".join(lines), kind))
        self.heredocs.clear()


def _operator_at(text: str, i: int) -> str | None:
    return next((op for op in _OPERATORS if text.startswith(op, i)), None)
