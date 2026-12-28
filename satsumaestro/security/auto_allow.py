"""bash 読み取り自動許可の判定。"""

from __future__ import annotations

import fnmatch
import glob
import os
import re
import shlex
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from satsumaestro.config.models import PermissionConfig
from satsumaestro.osdep.paths import foreign_share
from satsumaestro.osdep.shell import child_homes, host_path
from satsumaestro.osdep.shell_glob import (
    bracket_globs,
    expansions,
    may_match,
    path_globs,
    wide_globs,
    written_glob,
)
from satsumaestro.security.deletion_guard import _as_read
from satsumaestro.security.jail import WorkspaceJail
from satsumaestro.security.policy import _glob_to_regex
from satsumaestro.util.errors import PathEscapeError, UnusablePathError

_DEFAULT_SECRET_PATTERNS: tuple[str, ...] = (
    ".env",
    ".env.*",
    "*.pem",
    "*.key",
    "id_rsa*",
    "id_ed25519*",
    "id_ecdsa*",
    "*.p12",
    "*.pfx",
    ".netrc",
    ".npmrc",
    ".pypirc",
    ".git-credentials",
    "credentials*",
    "secrets.*",
    ".ssh/**",
    ".aws/**",
    ".kube/**",
)


class _GlobSet:
    """glob の集まりの照合（basename と workspace 相対パスの両方で評価）。"""

    def __init__(self, patterns: Sequence[str]) -> None:
        self.patterns: tuple[str, ...] = tuple(dict.fromkeys(p for p in patterns if p))
        self._basename = [p.lower() for p in self.patterns if "/" not in p]
        self._paths = [
            re.compile(r"(?:.*/)?" + _glob_to_regex(p.strip("/")), re.IGNORECASE)
            for p in self.patterns
            if "/" in p
        ]

    def matches(self, rel: str) -> bool:
        base = rel.rsplit("/", 1)[-1].lower()
        if any(fnmatch.fnmatchcase(base, p) for p in self._basename):
            return True
        return any(r.fullmatch(rel) for r in self._paths)


class SecretMatcher:
    """秘密ファイルパターンの照合。"""

    def __init__(self, patterns: Sequence[str], exclude: Sequence[str] = ()) -> None:
        self._secret = _GlobSet(patterns)
        self._exclude = _GlobSet(exclude)
        self.patterns = self._secret.patterns
        self.exclude = self._exclude.patterns

    @classmethod
    def from_config(cls, cfg: PermissionConfig) -> SecretMatcher:
        """既定パターン + ``secret_patterns`` − ``secret_patterns_remove``。"""
        merged = [*_DEFAULT_SECRET_PATTERNS, *cfg.secret_patterns]
        remove = set(cfg.secret_patterns_remove)
        exclude = [r for r in cfg.secret_patterns_remove if r not in merged]
        return cls([p for p in merged if p not in remove], exclude)

    def matches(self, rel_path: str) -> bool:
        rel = rel_path.replace(os.sep, "/").strip("/")
        if not rel or self._exclude.matches(rel):
            return False
        return self._secret.matches(rel)


def secret_path_hit(path: str, *, jail: WorkspaceJail, secrets: SecretMatcher) -> str | None:
    """ツールの ``path`` 引数が秘密ファイルを指すなら、その workspace 相対パス。"""
    try:
        resolved = jail.resolve(path)
    except PathEscapeError:
        return None
    rel = "" if resolved == jail.root else resolved.relative_to(jail.root).as_posix()
    if secrets.matches(rel):
        return rel
    if secrets.matches(path):
        return path
    return None


@dataclass(frozen=True)
class AutoAllowVerdict:
    """``allow`` = 降格可 / ``reject`` = ask のまま / ``secret`` = 秘密パス該当。"""

    kind: Literal["allow", "reject", "secret"]
    reason: str = ""
    paths: tuple[str, ...] = ()
    # Files and directories the command opens: (the word as written, the resolved absolute path)
    reads: tuple[tuple[str, str], ...] = ()


def _reject(reason: str) -> AutoAllowVerdict:
    return AutoAllowVerdict(kind="reject", reason=reason)


_NO_PATH_ARG_COMMANDS = frozenset(
    {
        "pwd",
        "echo",
        "printf",
        "cal",
        "expr",
        "seq",
        "true",
        "false",
        "which",
        "whereis",
        "whatis",
        "type",
        "uname",
        "hostname",
        "whoami",
        "id",
        "groups",
        "uptime",
        "nproc",
        "arch",
        "sw_vers",
        "basename",
        "dirname",
        "date",
    }
)
_PATH_ARG_COMMANDS = frozenset(
    {
        "cat",
        "head",
        "tail",
        "nl",
        "tac",
        "wc",
        "sort",
        "uniq",
        "grep",
        "egrep",
        "fgrep",
        "rg",
        "diff",
        "cmp",
        "comm",
        "md5sum",
        "sha1sum",
        "sha256sum",
        "shasum",
        "xxd",
        "od",
        "hexdump",
        "strings",
        "jq",
        "tr",
        "cut",
        "paste",
        "column",
        "bc",
        "ls",
        "tree",
        "file",
        "stat",
        "du",
        "df",
        "readlink",
        "realpath",
        "find",
        "test",
        "[",
        "cd",
        "git",
    }
)
_AUTO_ALLOW_COMMANDS = _NO_PATH_ARG_COMMANDS | _PATH_ARG_COMMANDS

_SEPARATORS = frozenset({";", "&&", "||", "|"})
_ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")
# A pair of braces with no brace inside, which bash reads as a sequence such as {1..3}
_BRACE_PAIR = re.compile(r"\{([^{}]*)\}")
_GLOB_CHARS = frozenset("*?[")
# A glob word that starts with one of these may expand to a file name that begins with a dash
_OPTION_GLOB_STARTS = frozenset("-*?[")


def _brace_word(word: str) -> bool:
    """bash がブレースで展開しうる語か（引用は見えないので、間の { と } は問わない）。"""
    # A comma between two braces, read in one pass each: a regex backtracks on long words
    _, _, opened = word.partition("{")
    _, comma, rest = opened.partition(",")
    if comma and "}" in rest:
        return True
    return any(".." in pair.group(1) for pair in _BRACE_PAIR.finditer(word))


def _forbidden_option(tok: str, prefixes: tuple[str, ...], short: frozenset[str]) -> bool:
    """``tok`` が禁止オプションに該当するか（省略形・付加値を含めて保守側に倒す）。"""
    if tok.startswith("--"):
        name = tok[2:].split("=", 1)[0]
        if not name:
            return False
        for p in prefixes:
            if not p.startswith("--"):
                continue
            pname = p[2:].split("=", 1)[0]
            if pname.startswith(name) or name.startswith(pname):
                return True
        return False
    if tok.startswith("-") and len(tok) > 1:
        if short and set(tok[1:]) & short:
            return True
        return any(tok.startswith(p) for p in prefixes if not p.startswith("--"))
    return False


@dataclass(frozen=True)
class CommandRule:
    """1 つでも該当すれば不許可。"""

    forbidden_tokens: frozenset[str] = frozenset()
    forbidden_prefixes: tuple[str, ...] = ()
    forbidden_short: frozenset[str] = frozenset()
    # Options that read a file the check does not look at: the option's own file, or the files
    # named in it. They write nothing, and are refused because those files are never checked
    # against the workspace and the secret patterns
    indirect_tokens: frozenset[str] = frozenset()
    indirect_prefixes: tuple[str, ...] = ()
    indirect_short: frozenset[str] = frozenset()
    value_opts: frozenset[str] = frozenset()
    max_positionals: int | None = None
    extra: Callable[[list[str], Path], str | None] | None = None

    def violation(self, args: list[str], cwd: Path, *, writes_only: bool = False) -> str | None:
        """断る理由。``writes_only`` なら、ファイルから名前を読むだけのオプションは数えない。"""
        tokens = self.forbidden_tokens
        prefixes = self.forbidden_prefixes
        short = self.forbidden_short
        if not writes_only:
            tokens = tokens | self.indirect_tokens
            prefixes = prefixes + self.indirect_prefixes
            short = short | self.indirect_short
        for tok in args:
            if tok in tokens:
                return f"option {tok}"
            if _forbidden_option(tok, prefixes, short):
                return f"option {tok}"
        if self.max_positionals is not None:
            count = len(_positionals(args, self.value_opts))
            if count > self.max_positionals:
                return f"{count} positional arguments (max {self.max_positionals})"
        if self.extra is not None:
            return self.extra(args, cwd)
        return None


def _positionals(args: list[str], value_opts: frozenset[str] = frozenset()) -> list[str]:
    """``-`` で始まらないトークン（``--`` 以降は全て）。"""
    out: list[str] = []
    skip = False
    after_dashdash = False
    for tok in args:
        if skip:
            skip = False
            continue
        if after_dashdash:
            out.append(tok)
            continue
        if tok == "--":
            after_dashdash = True
            continue
        if tok.startswith("-") and tok != "-":
            if tok in value_opts:
                skip = True
            continue
        out.append(tok)
    return out


def _date_rule(args: list[str], cwd: Path) -> str | None:
    for tok in _positionals(args):
        if not tok.startswith("+"):
            return f"date positional {tok} (may set the clock)"
    return None


def _jq_rule(args: list[str], cwd: Path) -> str | None:
    for tok in args:
        if re.search(r"\benv\b", tok):
            return "jq env builtin dumps the environment"
    return None


def _arch_rule(args: list[str], cwd: Path) -> str | None:
    """macOS の arch は引数に書いたコマンドを動かすので、引数の無い形だけを通す。"""
    return "arguments can name a command for it to run" if args else None


# The options of ripgrep 15 that take a value, and the ones that take none. rg takes no shortened
# names and refuses names it does not know, so a word in neither table is refused
_RG_VALUE_OPTS = frozenset(
    """
    -A -B -C -E -M -T -d -e -f -g -j -m -r -t
    --after-context --before-context --color --colors --context --context-separator
    --dfa-size-limit --encoding --engine --field-context-separator --field-match-separator --file
    --generate --glob --hostname-bin --hyperlink-format --iglob --ignore-file --max-columns
    --max-count --max-depth --max-filesize --maxdepth --path-separator --pre --pre-glob
    --regex-size-limit --regexp --replace --sort --sortr --threads --type --type-add --type-clear
    --type-not
    """.split()
)
_RG_FLAGS = frozenset(
    """
    -. -0 -F -H -I -L -N -P -S -U -V -a -b -c -h -i -l -n -o -p -q -s -u -v -w -x -z
    --auto-hybrid-regex --binary --block-buffered --byte-offset --case-sensitive --column --count
    --count-matches --crlf --debug --files --files-with-matches --files-without-match
    --fixed-strings --follow --glob-case-insensitive --heading --help --hidden --ignore
    --ignore-case --ignore-dot --ignore-exclude --ignore-file-case-insensitive --ignore-files
    --ignore-global --ignore-messages --ignore-parent --ignore-vcs --include-zero --invert-match
    --json --line-buffered --line-number --line-regexp --max-columns-preview --messages --mmap
    --multiline --multiline-dotall --no-auto-hybrid-regex --no-binary --no-block-buffered
    --no-byte-offset --no-column --no-config --no-context-separator --no-crlf --no-encoding
    --no-filename --no-fixed-strings --no-follow --no-glob-case-insensitive --no-heading
    --no-hidden --no-ignore --no-ignore-dot --no-ignore-exclude --no-ignore-file-case-insensitive
    --no-ignore-files --no-ignore-global --no-ignore-messages --no-ignore-parent --no-ignore-vcs
    --no-include-zero --no-invert-match --no-json --no-line-buffered --no-line-number
    --no-max-columns-preview --no-messages --no-mmap --no-multiline --no-multiline-dotall
    --no-one-file-system --no-pcre2 --no-pcre2-unicode --no-pre --no-require-git --no-search-zip
    --no-sort-files --no-stats --no-text --no-trim --no-unicode --null --null-data
    --one-file-system --only-matching --passthrough --passthru --pcre2 --pcre2-unicode
    --pcre2-version --pretty --quiet --require-git --search-zip --smart-case --sort-files --stats
    --stop-on-nonmatch --text --trace --trim --type-list --unicode --unrestricted --version
    --vimgrep --with-filename --word-regexp
    """.split()
)


def _rg_rule(args: list[str], cwd: Path) -> str | None:
    found = _search_args("rg", args)
    if found.unknown is not None:
        return f"rg does not take the option {found.unknown}"
    if not found.paths:
        return "rg requires explicit file arguments (directory search is recursive)"
    for tok in found.paths:
        reads = _as_read(tok, cwd)
        if reads is None or not all(_regular_file(text, place) for text, place in reads):
            return f"rg target is not a regular file: {tok}"
    return None


def _regular_file(text: str, place: Path | None) -> bool:
    """``place`` で読んだ ``text`` が普通のファイルか。"""
    if place is None:
        return False
    word = host_path(text)
    # 別の共有を指す語には触れない（触れるだけで、そのサーバへ利用者の認証を送る）
    return not foreign_share(word, place) and _word_path(word, place).is_file()


_RULES: dict[str, CommandRule] = {
    "find": CommandRule(
        forbidden_tokens=frozenset(
            {
                "-exec",
                "-execdir",
                "-ok",
                "-okdir",
                "-delete",
                "-fprint",
                "-fprintf",
                "-fprint0",
                "-fls",
            }
        ),
        indirect_tokens=frozenset({"-files0-from"}),
    ),
    "grep": CommandRule(
        forbidden_prefixes=("--recursive", "--dereference-recursive", "--directories"),
        forbidden_short=frozenset({"r", "R", "d"}),
    ),
    "diff": CommandRule(forbidden_prefixes=("--recursive",), forbidden_short=frozenset({"r"})),
    "rg": CommandRule(
        forbidden_prefixes=(
            "--pre",
            "--hostname-bin",
            "--follow",
            "--hidden",
            "--unrestricted",
            "--no-ignore",
        ),
        forbidden_short=frozenset({"L", "u", "."}),
        extra=_rg_rule,
    ),
    "sort": CommandRule(
        forbidden_prefixes=("--output", "--temporary-directory", "--compress-program"),
        forbidden_short=frozenset({"o", "T"}),
        indirect_prefixes=("--files0-from",),
    ),
    "wc": CommandRule(indirect_prefixes=("--files0-from",)),
    "du": CommandRule(indirect_prefixes=("--files0-from",)),
    "uniq": CommandRule(value_opts=frozenset({"-f", "-s", "-w"}), max_positionals=1),
    "xxd": CommandRule(
        value_opts=frozenset({"-c", "-l", "-s", "-g", "-o", "-cols", "-len", "-seek"}),
        max_positionals=1,
    ),
    "tree": CommandRule(forbidden_short=frozenset({"o"})),
    "file": CommandRule(
        forbidden_prefixes=("--compile",),
        forbidden_short=frozenset({"C"}),
        indirect_prefixes=("--files-from",),
        indirect_short=frozenset({"f"}),
    ),
    "date": CommandRule(
        forbidden_prefixes=("--set", "--file"),
        forbidden_short=frozenset({"s", "f"}),
        indirect_prefixes=("--reference",),
        indirect_short=frozenset({"r"}),
        extra=_date_rule,
    ),
    "hostname": CommandRule(
        forbidden_prefixes=("--file",), forbidden_short=frozenset({"F"}), max_positionals=0
    ),
    # -f and --run-tests read programs from a file, and -L names the folders modules are read from
    "jq": CommandRule(
        indirect_prefixes=("--from-file", "--library-path", "--run-tests"),
        indirect_short=frozenset({"f", "L"}),
        extra=_jq_rule,
    ),
    "arch": CommandRule(extra=_arch_rule),
}
_RULES["egrep"] = _RULES["grep"]
_RULES["fgrep"] = _RULES["grep"]
# A check file names the files to read, as --files0-from does
_RULES.update(
    dict.fromkeys(
        ("md5sum", "sha1sum", "sha256sum", "shasum"),
        CommandRule(indirect_prefixes=("--check",), indirect_short=frozenset({"c"})),
    )
)

_GIT_UNCONDITIONAL = frozenset(
    {
        "status",
        "log",
        "diff",
        "show",
        "ls-files",
        "ls-tree",
        "cat-file",
        "rev-parse",
        "rev-list",
        "describe",
        "shortlog",
        "blame",
        "grep",
        "check-ignore",
        "name-rev",
        "count-objects",
    }
)
_GIT_GLOBAL_NOARG = frozenset({"--no-pager", "--no-optional-locks"})
_GIT_FORBIDDEN_EXACT = frozenset({"-o"})
_GIT_FORBIDDEN_PREFIXES = (
    "--output",
    "--ext-diff",
    "--textconv",
    "--exec",
    "--upload-pack",
    "--receive-pack",
)
_GIT_GREP_FORBIDDEN_PREFIXES = ("-O", "--open-files-in-pager")
_GIT_GREP_SHORT = frozenset({"O"})
_GIT_BRANCH_FLAGS = frozenset(
    {"-a", "-r", "-l", "--list", "-v", "-vv", "--all", "--remotes", "--verbose", "--show-current"}
)
_GIT_BRANCH_PREFIXES = (
    "--contains=",
    "--merged=",
    "--no-merged=",
    "--points-at=",
    "--sort=",
    "--format=",
)
_GIT_TAG_PREFIXES = ("-n", "--sort=", "--contains=", "--merged=", "--points-at=", "--format=")
_GIT_REFLOG_READS = frozenset({"show", "list", "exists"})
# The subcommands that change the record; newer versions of git have drop and write
_GIT_REFLOG_WRITES = ("expire", "delete", "drop", "write")
# A word of this form may be the name of a subcommand in a version of git the check does not know
_GIT_SUBCOMMAND = re.compile(r"[a-z0-9-]+")


def _git_branch_ok(rest: list[str]) -> bool:
    return all(t in _GIT_BRANCH_FLAGS or t.startswith(_GIT_BRANCH_PREFIXES) for t in rest)


def _git_tag_ok(rest: list[str]) -> bool:
    if not rest:
        return True
    listing = any(t in ("-l", "--list") for t in rest)
    for t in rest:
        if t in ("-l", "--list") or t.startswith(_GIT_TAG_PREFIXES):
            continue
        if t.startswith("-") or not listing:
            return False
    return True


def _git_remote_ok(rest: list[str]) -> bool:
    return all(t in ("-v", "--verbose") for t in rest)


def _git_stash_ok(rest: list[str]) -> bool:
    return bool(rest) and rest[0] in ("list", "show")


def _git_worktree_ok(rest: list[str]) -> bool:
    return bool(rest) and rest[0] == "list"


def _git_reflog_ok(rest: list[str]) -> bool:
    return not any(t in ("expire", "delete") for t in rest)


def _git_reflog_reads(rest: list[str]) -> bool:
    """git reflog の語 ``rest`` が記録を読むだけか（サブコマンドになりうる最初の語は通さない）。"""
    if any(may_match(name, t) for t in rest for name in _GIT_REFLOG_WRITES):
        return False
    if not rest or rest[0] in _GIT_REFLOG_READS or rest[0].startswith("-"):
        return True
    # The first word is the ref to show unless git has a subcommand of that name
    return not (_GIT_SUBCOMMAND.fullmatch(rest[0]) or any(c in rest[0] for c in _GLOB_CHARS))


_GIT_CONDITIONAL: dict[str, Callable[[list[str]], bool]] = {
    "branch": _git_branch_ok,
    "tag": _git_tag_ok,
    "remote": _git_remote_ok,
    "stash": _git_stash_ok,
    "worktree": _git_worktree_ok,
    "reflog": _git_reflog_ok,
}
_GIT_INDEX_PREFIX = re.compile(r":(?:\d+:)?")
# rev:path and :path name a path from the directory git runs in when it starts like this
_GIT_FROM_HERE = ("./", "../")


@dataclass
class _GitWords:
    """git の引数のうちパスになり得る語（-C の行き先・書かれた語と ``rev:`` などの中のパス）。"""

    dirs: list[str] = field(default_factory=list)
    words: list[str] = field(default_factory=list)
    # The places in words of the paths that git reads from the top of the repository
    from_top: set[int] = field(default_factory=set)
    # The operands as written: the shell makes a glob among them names of its own directory
    written: list[str] = field(default_factory=list)
    # A reason to ask for that waits until the words are checked, so a secret file still counts
    asks: str | None = None

    def add(self, t: str, operand: bool = False) -> None:
        if operand:
            self.written.append(t)
        self.words.append(t)
        found = _git_inner(t)
        if found is None:
            return
        path, from_top = found
        if from_top:
            self.from_top.add(len(self.words))
        self.words.append(path)


def _git_inner(t: str) -> tuple[str, bool] | None:
    """git の語 ``t`` の中のパスと、それをリポジトリの根から読むか（中のパスが無ければ None）。"""
    if t.startswith(":"):
        rest = _GIT_INDEX_PREFIX.sub("", t, count=1)
        if rest.startswith("(") and ")" in rest:
            magic, rest = rest[1:].split(")", 1)
            return (rest, "top" in magic.split(",")) if rest else None
        return (rest, not rest.startswith(_GIT_FROM_HERE)) if rest else None
    if ":" in t:
        rest = t.split(":", 1)[1]
        return rest, not rest.startswith(_GIT_FROM_HERE)
    return None


def _git_candidates(args: list[str]) -> tuple[_GitWords, str | None]:
    """git 引数を検査し、(パス候補, 不許可理由) を返す。"""
    found = _GitWords()
    i = 0
    while i < len(args) and args[i].startswith("-"):
        tok = args[i]
        if tok == "-C":
            if i + 1 >= len(args):
                return found, "git -C without a path"
            found.dirs.append(args[i + 1])
            i += 2
            continue
        if tok in _GIT_GLOBAL_NOARG:
            i += 1
            continue
        if tok == "--version":
            return found, None
        return found, f"git global option {tok}"
    if i >= len(args):
        return found, "bare git"
    sub, rest = args[i], args[i + 1 :]
    for t in rest:
        if t in _GIT_FORBIDDEN_EXACT or _forbidden_option(t, _GIT_FORBIDDEN_PREFIXES, frozenset()):
            return found, f"git option {t}"
        if sub == "grep" and _forbidden_option(t, _GIT_GREP_FORBIDDEN_PREFIXES, _GIT_GREP_SHORT):
            return found, f"git grep option {t}"
    for t in _option_values(rest):
        found.add(t)
    if sub in _GIT_UNCONDITIONAL:
        for t in _positionals(rest):
            found.add(t, operand=True)
        return found, None
    check = _GIT_CONDITIONAL.get(sub)
    if check is None:
        return found, f"git subcommand {sub}"
    if not check(rest):
        return found, f"git {sub} with non-listing arguments"
    if sub == "reflog" and not _git_reflog_reads(rest):
        found.asks = "git reflog with non-listing arguments"
    for t in _positionals(rest):
        found.add(t, operand=True)
    return found, None


def _git_top(place: Path) -> Path | None:
    """``place`` から上へ辿って最初に ``.git`` のあるディレクトリ（無ければ None）。"""
    for folder in (place, *place.parents):
        if os.path.lexists(folder / ".git"):
            return folder
    return None


@dataclass
class _Segment:
    words: list[str] = field(default_factory=list)
    extra_paths: list[str] = field(default_factory=list)
    # The command carries a redirection; when the shell cannot set one up, it skips the command
    redirected: bool = False
    sep_before: str | None = None
    sep_after: str | None = None


def _is_punct(tok: str) -> bool:
    return bool(tok) and all(c in "();<>|&" for c in tok)


def _tokenize(command: str) -> list[str] | None:
    lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    lexer.commenters = ""
    try:
        return list(lexer)
    except ValueError:
        return None


def split_command_segments(command: str) -> list[_Segment] | str:
    """コマンドをセグメントへ分割する。"""
    tokens = _tokenize(command)
    if tokens is None:
        return "unparsable command"
    segments: list[_Segment] = []
    cur = _Segment()
    i = 0
    n = len(tokens)
    while i < n:
        tok = tokens[i]
        if not _is_punct(tok):
            cur.words.append(tok)
            i += 1
            continue
        if tok in _SEPARATORS:
            if not cur.words:
                return f"empty command before {tok}"
            cur.sep_after = tok
            segments.append(cur)
            cur = _Segment(sep_before=tok)
            i += 1
            continue
        nxt = tokens[i + 1] if i + 1 < n else None
        if tok == "<":
            if nxt is None or _is_punct(nxt):
                return "input redirection without a file"
            cur.extra_paths.append(nxt)
            cur.redirected = True
            i += 2
            continue
        if tok == ">&" and nxt is not None and nxt.isdigit():
            _drop_trailing_fd(cur)
            cur.redirected = True
            i += 2
            continue
        if tok == ">" and nxt == "/dev/null":
            _drop_trailing_fd(cur)
            cur.redirected = True
            i += 2
            continue
        return f"operator {tok}"
    if cur.words:
        segments.append(cur)
    elif cur.sep_before != ";" or not segments:
        return "empty command"
    else:
        segments[-1].sep_after = None
    return segments


def _drop_trailing_fd(seg: _Segment) -> None:
    if seg.words and seg.words[-1].isdigit() and len(seg.words) > 1:
        seg.words.pop()


@dataclass
class _OneWord:
    """A position that has to stay one word, and how many names the shell may make of it."""

    # Whether nothing opens the word there, so that it is read as written while it stays one
    stays: bool
    names: int = 0


def _check_path(
    tok: str,
    cwd: Path,
    jail: WorkspaceJail,
    secrets: SecretMatcher,
    hits: list[str],
    unusable: list[str],
    opened: list[tuple[str, str]] | None = None,
    one_word: _OneWord | None = None,
) -> str | None:
    """``tok`` を検査し、秘密該当を ``hits`` へ、開く先を ``opened`` へ積む。"""
    if tok.startswith("~") or "=~" in tok or ":~" in tok:
        return f"tilde expansion: {tok}"
    # A word bash may expand by braces is refused after it is read as written,
    # so a secret name is still reported as a secret
    why = f"brace expansion: {tok}" if _brace_word(tok) else None
    # Windows の Git Bash は .. を自分の名前空間で畳み、/proc/self/cwd を今の場所と読む。
    # 読み方のどれでも、作業場所の中で秘密でないときだけ通す
    reads = _as_read(tok, cwd)
    if reads is None:
        return why or f"path read through a link: {tok}"
    for text, place in reads:
        if place is None:
            if secrets.matches(text):
                hits.append(tok)
            why = why or f"path read from a place the command does not show: {tok}"
            continue
        # 断った読み方の後も、残りの読み方の秘密を見る
        found = _check_reading(text, place, jail, secrets, hits, unusable, opened, one_word)
        why = why or found
    return why


def _glob_targets(
    word: str, cwd: Path, one_word: bool = False
) -> tuple[list[str], str | None, list[str]]:
    """シェルが ``word`` から開きうる名前、読みを並べきれないときの理由、開かない名前。"""
    root = str(cwd)
    written = written_glob(word)
    found = glob.glob(written, root_dir=root)
    targets = list(found)
    seen = set(found)
    wide = bracket_globs(word)
    # Past the limit of readings the brackets stand for any rest, and each name found is tried
    listed = wide_globs(word) is not None

    def matched(globs: list[str]) -> list[str]:
        names = [t for g in globs for t in glob.glob(g, root_dir=root)]
        return names if listed else expansions(word, names)

    def add(names: Iterable[str]) -> None:
        for t in names:
            if t not in seen:
                seen.add(t)
                targets.append(t)

    if wide != [written]:
        # A shell may read a bracket otherwise than Python's glob: the names of every reading
        # are the names the word may open
        add(sorted(set(matched(wide))))
    # A quoted bracket stays as it is, so a file with that very name is what the shell opens
    if "[" in word and os.path.lexists(_word_path(word, cwd)):
        add([word])
    every = path_globs(word)
    if every is None:
        return targets or [word], f"glob the shell may match to . or ..: {word}", []
    # sh and dash match a part that starts with a dot to . and .. as well
    dotted = [g for g in every if g not in wide]
    add(matched(dotted))
    if one_word and len(targets) <= 1:
        # The shell leaves the word one word, which the command does not open: it is read as
        # written, and the one name it may become is only looked at as a secret
        return found or [word], None, [t for t in targets if t not in found]
    return targets or [word], None, []


def _check_reading(
    text: str,
    cwd: Path,
    jail: WorkspaceJail,
    secrets: SecretMatcher,
    hits: list[str],
    unusable: list[str],
    opened: list[tuple[str, str]] | None = None,
    one_word: _OneWord | None = None,
) -> str | None:
    """``cwd`` で読んだ ``text`` を検査する（:func:`_check_path` の読み方 1 つ分）。"""
    # Windows は、展開の前に Git Bash の読み方で写す（写さずに /c/proj/.en* を展開すると 0 件）。
    # 別の共有を指す語は、触れずに外として断る
    word = host_path(text)
    if foreign_share(word, jail.root):
        return f"outside workspace: {word}"
    glob_why: str | None = None
    unopened: list[str] = []
    if any(c in word for c in _GLOB_CHARS):
        stays = one_word is not None and one_word.stays
        targets, glob_why, unopened = _glob_targets(word, cwd, stays)
        if one_word is not None:
            # Each name is a word of its own for the shell, also when two lead to one file
            one_word.names = max(one_word.names, len(targets))
    else:
        targets = [word]
    for k, t in enumerate((*targets, *unopened)):
        # A name past the targets is what the word may become while it stays one word: nothing
        # opens it there, so it is only looked at as a secret
        opens = k < len(targets)
        candidate = _word_path(t, cwd)
        try:
            resolved = jail.resolve(candidate)
        except UnusablePathError:
            # Windows が読み替える名前（.env. は .env）。断るのは、読み替えた先の秘密を見てから
            if opens:
                unusable.append(t)
            read_as = _as_windows_reads(candidate)
            if read_as is None or not read_as.is_relative_to(jail.root):
                continue
            resolved = read_as
        except PathEscapeError:
            if opens:
                return f"outside workspace: {t}"
            continue
        if opened is not None and opens:
            opened.append((t, str(resolved)))
        rel = "" if resolved == jail.root else resolved.relative_to(jail.root).as_posix()
        if secrets.matches(rel) or secrets.matches(os.path.basename(t)):
            hits.append(rel or t)
    return glob_why


def _check_git_places(
    found: _GitWords,
    cwd: Path,
    jail: WorkspaceJail,
    secrets: SecretMatcher,
    hits: list[str],
    unusable: list[str],
    opened: list[tuple[str, str]],
) -> str | None:
    """git が -C を辿った場所とリポジトリの根から読む語を検査し、その読みを ``opened`` へ積む。"""
    place = cwd
    # git moves only into a directory; the words are still read, so a secret file still counts
    no_directory: str | None = None
    for word in found.dirs:
        if place != cwd and any(c in word for c in _GLOB_CHARS):
            # The names the shell hands on are those of its own directory, however many
            return f"git -C glob the shell expands in another directory: {word}"
        entered: list[tuple[str, str]] = []
        why = _check_path(word, place, jail, secrets, hits, unusable, entered)
        if why is None and len(entered) != 1:
            why = f"git -C does not name one directory: {word}"
        if why is not None:
            return why
        if no_directory is None and not os.path.isdir(entered[0][1]):
            no_directory = f"git -C does not name one directory: {word}"
        opened.extend(entered)
        place = Path(entered[0][1])
    top = _git_top(place)

    def read(tok: str, from_top: bool) -> str | None:
        if top is not None and top != place and from_top:
            return _check_from_top(tok, top, jail, secrets, hits, unusable, opened)
        return _check_path(tok, place, jail, secrets, hits, unusable, opened)

    refused = [read(tok, i in found.from_top) for i, tok in enumerate(found.words)]
    for word in found.written:
        # git is handed the names the shell makes where it runs, and reads them from its place
        for name in _shell_names(word, cwd, jail, secrets):
            if place != cwd:
                refused.append(read(name, False))
            inner = _git_inner(name)
            if inner is not None:
                refused.append(read(*inner))
    return no_directory or next((why for why in refused if why is not None), None)


def _shell_names(word: str, cwd: Path, jail: WorkspaceJail, secrets: SecretMatcher) -> list[str]:
    """シェルが ``cwd`` でグロブの語 ``word`` から作りうる、``word`` と違う名前。"""
    if not any(c in word for c in _GLOB_CHARS):
        return []
    matched: list[tuple[str, str]] = []
    _check_path(word, cwd, jail, secrets, [], [], matched)
    return [name for name, _ in matched if name != word]


def _check_from_top(
    tok: str,
    top: Path,
    jail: WorkspaceJail,
    secrets: SecretMatcher,
    hits: list[str],
    unusable: list[str],
    opened: list[tuple[str, str]],
) -> str | None:
    """git がリポジトリの根 ``top`` から読む語を検査する（外にある根からは外のパスも控える）。"""
    if top.is_relative_to(jail.root):
        return _check_path(tok, top, jail, secrets, hits, unusable, opened)
    # The repository starts above the workspace: a path outside it is kept for the path rules,
    # and a glob, which git may match to any path the repository holds, asks
    back: list[tuple[str, str]] = []
    if _check_path(tok, top, jail, secrets, hits, [], back) is None:
        opened.extend(back)
        return None
    if any(c in tok for c in _GLOB_CHARS):
        return f"git path glob read from a top above the working directory: {tok}"
    opened.extend(back)
    path = os.path.normpath(_word_path(tok, top))
    opened.append((path, path))
    return None


def _as_windows_reads(path: Path) -> Path | None:
    """jail を通さずに、OS の読み方で解決した先（Windows は末尾のドットを落とすなど）。"""
    try:
        return path.resolve()
    except (OSError, ValueError, RuntimeError):
        return None


def _word_path(word: str, cwd: Path) -> Path:
    """コマンドの引数のパスを ``cwd`` からの Path にする（Windows は Git Bash の読み方で写す）。"""
    path = Path(host_path(word))
    return path if path.is_absolute() else cwd / path


def _option_values(args: list[str]) -> Iterator[str]:
    """``--`` より前のオプションに付いた値（``--opt=value`` と ``-ovalue``）。"""
    for tok in args:
        if tok == "--":
            return
        if tok.startswith("--"):
            if "=" in tok:
                yield tok.split("=", 1)[1]
        elif tok.startswith("-") and len(tok) > 2:
            yield tok[2:]


def _path_candidates(args: list[str]) -> Iterator[str]:
    """先頭語以降のパス候補（オプションに付いた値・``--`` 以降の全トークンを含む）。"""
    yield from _option_values(args)
    after_dashdash = False
    for tok in args:
        if after_dashdash:
            yield tok
            continue
        if tok == "--":
            after_dashdash = True
            continue
        if tok == "-" or tok.startswith("-"):
            continue
        yield tok


# 最初の位置引数が検索語のコマンド
_PATTERN_FIRST = frozenset({"grep", "egrep", "fgrep", "rg"})
# Options that take the next word as their value in both GNU and BSD grep. BSD grep reads the
# number of --context only from --context=N, so --context is left out
_GREP_VALUE_OPTS = frozenset(
    {
        "-e",
        "--regexp",
        "-f",
        "--file",
        "-A",
        "--after-context",
        "-B",
        "--before-context",
        "-C",
        "-m",
        "--max-count",
        "-D",
        "--devices",
        "--label",
        "--include",
        "--exclude",
        "--exclude-dir",
        "--exclude-from",
        "--binary-files",
    }
)
# Options that give the patterns, so that every operand is a file
_PATTERN_SOURCES = frozenset({"-e", "--regexp", "-f", "--file"})
# rg keeps the last of its modes, so one of these after --files makes it search again
_RG_SEARCH_MODES = frozenset(
    """
    -c -l --count --count-matches --files-with-matches --files-without-match --json --type-list
    """.split()
)
_FILE_VALUE_OPTS = frozenset({"-f", "--file", "--exclude-from", "--ignore-file"})


@dataclass(frozen=True)
class _SearchArgs:
    """How grep or rg reads its arguments."""

    # The words to check as paths, the positions of those it does not open as files, and the
    # positions of the pattern and of option values, which have to stay one word
    words: list[str]
    unopened: set[int]
    one_word: set[int]
    # The operands it reads as paths ("-" is standard input), and an option rg does not take
    paths: list[str]
    unknown: str | None


def _search_args(head: str, args: list[str]) -> _SearchArgs:
    """grep・rg の引数を、grep・rg と同じに読む。"""
    rg = head == "rg"
    takes = _RG_VALUE_OPTS if rg else _GREP_VALUE_OPTS
    words: list[str] = []
    unopened: set[int] = set()
    one_word: set[int] = set()
    operands: list[tuple[str, int | None]] = []
    unknown: str | None = None
    pattern_operand = True
    files_last = False
    # Whether the next word is the value of an option, and whether that value names a file
    expect: bool | None = None
    ended = False

    def add_value(word: str, opens: bool) -> None:
        # A value written after an operand is an operand when POSIXLY_CORRECT ends the options
        if not opens and not operands:
            unopened.add(len(words))
        one_word.add(len(words))
        words.append(word)

    for tok in args:
        if expect is not None:
            add_value(tok, expect)
            expect = None
        elif ended or tok == "-" or not tok.startswith("-"):
            operands.append((tok, None if tok == "-" else len(words)))
            if tok != "-":
                words.append(tok)
        elif tok == "--":
            ended = True
        elif tok.startswith("--"):
            name, eq, rest = tok.partition("=")
            if rg and unknown is None and name not in takes and name not in _RG_FLAGS:
                unknown = tok
            opens: bool | None = None
            if name in takes:
                opens = name in _FILE_VALUE_OPTS
                pattern_operand = pattern_operand and name not in _PATTERN_SOURCES
            elif any(t.startswith(name) for t in takes if t.startswith("--")):
                # grep takes a shortened name. Its value may be a file, and may give the patterns
                opens, pattern_operand = True, False
            elif eq:
                # A value written to a flag (--color=always) is not a file
                opens = False
            if rg and name == "--files":
                files_last = True
            elif rg and name in _RG_SEARCH_MODES:
                files_last = False
            if opens is not None and eq:
                add_value(rest, opens)
            elif opens is not None:
                expect = opens
        else:
            # In -ifFILE the letters before f are flags and the rest of the word is the value
            for i, letter in enumerate(tok[1:], start=1):
                opt = f"-{letter}"
                if rg and opt in _RG_SEARCH_MODES:
                    files_last = False
                if opt not in takes:
                    if rg and unknown is None and opt not in _RG_FLAGS:
                        unknown = tok
                    continue
                pattern_operand = pattern_operand and opt not in _PATTERN_SOURCES
                if i < len(tok) - 1:
                    value = tok[i + 1 :]
                    # rg drops one = before the value, so -f=FILE reads FILE and -f= reads no file
                    if rg and value.startswith("="):
                        value = value[1:]
                    if value:
                        add_value(value, opt in _FILE_VALUE_OPTS)
                else:
                    expect = opt in _FILE_VALUE_OPTS
                break
    if pattern_operand and not files_last and operands:
        at = operands.pop(0)[1]
        if at is not None:
            unopened.add(at)
            one_word.add(at)
    return _SearchArgs(words, unopened, one_word, [tok for tok, _ in operands], unknown)


def _apply_cd(
    seg: _Segment, cwd: Path, names: list[Path], jail: WorkspaceJail, env: Mapping[str, str]
) -> tuple[Path | None, list[Path], str | None]:
    """``cd`` を検査し、後ろの基準の cwd と、シェルがそこを呼ぶ名前と、後で断る理由を返す。"""
    if seg.sep_before not in (None, ";", "&&") or seg.sep_after not in (None, ";", "&&"):
        return None, [], "cd combined with | or ||"
    if "CDPATH" in env:
        return None, [], "CDPATH is set"
    args = seg.words[1:]
    # シェルは行き先の後ろの語をオプションとして読まない（捨てるか、cd を失敗させる）ので、
    # オプションは行き先の前だけ、行き先は最後の 1 語だけを受ける
    flags, targets = args[:-1], args[-1:]
    if any(f not in ("-L", "-P") for f in flags) or not targets or targets[0].startswith("-"):
        return None, [], "cd requires exactly one directory"
    tok = targets[0]
    if tok.startswith("~") or any(c in tok for c in _GLOB_CHARS):
        return None, [], f"cd target not literal: {tok}"
    # A target bash may expand by braces is read as written, and refused after the paths are checked
    later = f"cd target not literal: {tok}" if _brace_word(tok) else None
    # Git Bash の cd は .. を場所の名前の上で畳む。置き場所の外へ上がる cd とリンクを通る cd は、
    # 後ろのコマンドの場所を決められない
    if _as_read(tok, cwd) != [(tok, cwd)]:
        return None, [], f"cd target read differently by the shell: {tok}"
    candidate = _word_path(tok, cwd)
    try:
        resolved = jail.resolve(candidate)
    except UnusablePathError:
        return None, [], f"path not usable on Windows: {tok}"
    except PathEscapeError:
        return None, [], f"outside workspace: {tok}"
    # 入れないディレクトリの下の名前は調べられない。ディレクトリと分からなければ通さない
    if not os.path.isdir(resolved):
        return None, [], f"cd target is not a directory: {tok}"
    if not os.access(resolved, os.X_OK):
        return None, [], f"cd target cannot be entered: {tok}"
    if flags and flags[-1] == "-P":
        # -P は書いたパスを OS がそのまま辿るので、無い名前や入れない名前の後の .. で戻れない
        if not os.path.isdir(candidate):
            return None, [], f"cd target cannot be entered: {tok}"
        return resolved, [resolved], later
    # cd は .. を、シェルが今の場所を呼ぶ名前の上で畳んでから移る（リンクの中からの .. は
    # リンクのある場所）。どの名前から畳んでも、リンクの先から辿った場所と同じときだけ通す
    moved = [_named_target(name, tok) for name in names]
    if any(m is None or not os.path.isdir(m) or m.resolve() != resolved for m in moved):
        return None, [], f"cd through a link: {tok}"
    return resolved, list(dict.fromkeys(m for m in moved if m is not None)), later


def _named_target(name: Path, tok: str) -> Path | None:
    """場所の名前 ``name`` から ``cd tok`` で移る名前（移れなければ None）。"""
    joined = _word_path(tok, name)
    kept = Path(joined.anchor)
    for part in joined.parts[1:]:
        if part != "..":
            kept = kept / part
        elif os.path.isdir(kept):
            kept = kept.parent
        else:
            # bash は、.. で戻る前の名前がディレクトリでないと移らない
            return None
    return kept


def _start_names(root: Path, env: Mapping[str, str]) -> list[Path]:
    """シェルが作業場所を呼び得る名前（``env`` の PWD が作業場所を指していれば、その名前も）。"""
    names = [root]
    pwd = env.get("PWD", "")
    try:
        same = os.path.isabs(pwd) and os.path.samefile(pwd, root)
    except OSError:
        same = False
    named = _named_target(Path(pwd), ".") if same else None
    if named is not None:
        names.append(named)
    return list(dict.fromkeys(names))


def _option_glob(args: list[str], cwd: Path) -> str | None:
    """シェルが ``cwd`` の ``-`` で始まる名前に展開しうるグロブの語があれば、断る理由を返す。"""
    words = [a for a in args if a[:1] in _OPTION_GLOB_STARTS and any(c in a for c in _GLOB_CHARS)]
    if not words:
        return None
    # Shells read brackets and ranges differently, so any such name counts, matched or not
    try:
        with os.scandir(cwd) as entries:
            dashed = any(entry.name.startswith("-") for entry in entries)
    except OSError:
        dashed = True
    return f"glob the shell may expand to an option: {words[0]}" if dashed else None


def _counted_glob(rule: CommandRule | None, args: list[str]) -> str | None:
    """引数の数を数える規則のコマンドに、シェルが複数の語に展開しうるグロブの語があれば、断る理由を返す。"""
    if rule is None or rule.max_positionals is None:
        return None
    # The rule counts the words as written, so a glob in any place may add an operand
    word = next((a for a in args if any(c in a for c in _GLOB_CHARS)), None)
    return None if word is None else f"glob the shell may expand to several arguments: {word}"


def _option_brace(head: str, rule: CommandRule | None, args: list[str]) -> str | None:
    """規則かパスの検査のあるコマンドに、シェルがブレースで展開しうるオプションの語があれば、断る理由を返す。"""
    if rule is None and head not in _PATH_ARG_COMMANDS:
        return None
    # The rules compare an option as written, and bash may make other options of such a word
    word = next((a for a in args if a.startswith("-") and _brace_word(a)), None)
    return None if word is None else f"option the shell may expand by braces: {word}"


# The options of jq that take the words after them as values, and the ones that take none.
# With any other option before it, the program of jq is not told from its files
_JQ_VALUES = {"--arg": 2, "--argjson": 2, "--slurpfile": 2, "--rawfile": 2, "--indent": 1}
_JQ_FLAGS = frozenset(
    """
    --args --ascii-output --color-output --compact-output --exit-status --join-output --jsonargs
    --monochrome-output --null-input --raw-input --raw-output --raw-output0 --seq --slurp
    --sort-keys --stream --stream-errors --tab --unbuffered
    """.split()
)
_JQ_SHORT = frozenset("CMRSacejnrs")


def _jq_program(args: list[str]) -> int | None:
    """jq がプログラムと読む語の、:func:`_path_candidates` の中での位置（決まらなければ None）。"""
    # The candidates begin with the values written to options, and go on with the other words
    at = len(list(_option_values(args)))
    program: int | None = None
    values = 0
    for tok in args:
        if values:
            if program is None and any(c in tok for c in _GLOB_CHARS):
                # The shell may make the value several words, and one of them is then the program
                return None
            values -= 1
            at += not tok.startswith("-")
        elif not tok.startswith("-"):
            program = at if program is None else program
        elif tok in _JQ_VALUES:
            values = _JQ_VALUES[tok]
        elif tok not in _JQ_FLAGS and not (len(tok) > 1 and _JQ_SHORT.issuperset(tok[1:])):
            # An option after the program may still change what its first operand is
            return None
    return program


# An include or import directive of jq: the word where a directive may stand, and a string after it
_JQ_MODULE = re.compile(r'(?:^|;)\s*(?:include|import)\b[^"]*"', re.MULTILINE)
# The environment in a program jq is handed as a file name (after a dot, env is a field)
_JQ_ENV_NAME = re.compile(r"(?<![.\w])env\b|\$ENV\b")


def _jq_module(word: str) -> bool:
    """``word`` に、jq が読む位置の include か import の指示があるか。"""
    # A directive ends at a quote, so the search stops at the last one and stays linear
    return _JQ_MODULE.search(word, 0, word.rfind('"') + 1) is not None


def _jq_reads_elsewhere(head: str, args: list[str], cwd: Path, jail: WorkspaceJail) -> str | None:
    """jq がモジュールを読むか、グロブがプログラムになる名前に展開されうれば、断る理由を返す。"""
    if head != "jq":
        return None
    for tok in args:
        if _jq_module(tok):
            return "jq include or import reads a module"
        if not any(c in tok for c in _GLOB_CHARS):
            continue
        globs = path_globs(tok)
        if globs is None:
            return f"glob that may stand for too many names: {tok}"
        # The shell hands jq the names a glob matches, and the first of them may be its program
        for one in globs:
            word = host_path(one)
            # A glob on another share is refused untouched: to list it sends the sign-in there
            if foreign_share(word, jail.root):
                return f"outside workspace: {word}"
            for name in glob.iglob(word, root_dir=str(cwd)):
                if _JQ_ENV_NAME.search(name) or _jq_module(name):
                    return f"glob the shell may expand to a jq program: {tok}"
    return None


def _in_workspace(path: Path, jail: WorkspaceJail) -> bool:
    """``path`` がリンクを辿った先で作業場所の中か（辿れないパスは中とみなす）。"""
    try:
        jail.resolve(path, allow_hidden=True)
    except (UnusablePathError, OSError, RuntimeError):
        return True
    except PathEscapeError:
        return False
    return True


def _jq_home_file(head: str, cwd: Path, jail: WorkspaceJail, env: Mapping[str, str]) -> str | None:
    """jq が起動のたびに読むホームの ``.jq`` のファイルが作業場所の中にあれば、断る理由を返す。"""
    if head != "jq":
        return None
    homes = child_homes(env)
    if homes is None:
        return "jq may read the file .jq of a home folder the environment does not name"
    for home in homes:
        # jq reads a relative HOME from where it runs, and an empty one there or at the root
        for word in [home] + (["/"] if home == "" else []):
            # A home on another share is refused unseen: jq would read its .jq from there
            if foreign_share(host_path(word), jail.root):
                return "jq may read the file .jq of a home folder on another share"
            folder = _word_path(word, cwd)
            start = folder / ".jq"
            if not os.path.lexists(start) or os.path.isdir(start):
                continue
            if _in_workspace(folder, jail) or _in_workspace(start, jail):
                return "jq reads the file .jq of a home folder in the workspace"
    return None


_CONTROL = re.compile(r"[\x00-\x08\x0a-\x1f\x7f]")


def evaluate_auto_allow(
    command: str,
    *,
    jail: WorkspaceJail,
    secrets: SecretMatcher,
    env: Mapping[str, str] | None = None,
) -> AutoAllowVerdict:
    """``command`` が証明可能に read-only か判定する（``env`` は bash の子に渡す環境の元）。"""
    env = os.environ if env is None else env
    if not command.strip():
        return _reject("empty command")
    if _CONTROL.search(command):
        return _reject("control character")
    if "$" in command or "`" in command:
        return _reject("expansion ($ or backtick)")
    segments = split_command_segments(command)
    if isinstance(segments, str):
        return _reject(segments)

    cwd = jail.root
    names = _start_names(jail.root, env)
    hits: list[str] = []
    # パスの検査の断りは、残りの候補も見てから返す。秘密のファイルに当たっていれば、そちらを返す
    # （Windows は HEAD:.env の形を名前で断る。その後ろの .env まで見て、秘密と分かる）
    unresolved: str | None = None
    unusable: list[str] = []
    reads: list[tuple[str, str]] = []
    # A cd after another command of its list runs only if that command succeeds. The commands
    # joined to it with && and | run only after it; one after ; or || runs either way
    after_command = False
    skippable: str | None = None
    for seg in segments:
        head = seg.words[0]
        if seg.sep_before in (None, ";"):
            after_command = False
        if skippable is not None and seg.sep_before in (";", "||"):
            unresolved = unresolved or f"cd: cd after && may not run: {skippable}"
        if "=" in head and _ENV_NAME.match(head.split("=", 1)[0]):
            return _reject(f"environment assignment prefix: {head}")
        if "/" in head:
            return _reject(f"path-specified command: {head}")
        if head not in _AUTO_ALLOW_COMMANDS:
            return _reject(f"command not in read-only vocabulary: {head}")
        args = seg.words[1:]
        rule = _RULES.get(head)
        why = rule.violation(args, cwd) if rule is not None else None
        if why is None:
            why = _counted_glob(rule, args) or _option_glob(args, cwd)
            why = why or _option_brace(head, rule, args)
            why = why or _jq_reads_elsewhere(head, args, cwd, jail)
            why = why or _jq_home_file(head, cwd, jail, env)
        if why is not None:
            # A rule refuses the command after its paths are checked, so a secret one is still named
            unresolved = unresolved or f"{head}: {why}"
        candidates: list[str] = list(seg.extra_paths)
        unopened: frozenset[int] = frozenset()
        one_word: frozenset[int] = frozenset()
        elsewhere: frozenset[int] = frozenset()
        program: int | None = None
        git: _GitWords | None = None
        if head == "cd":
            new_cwd, names, why = _apply_cd(seg, cwd, names, jail, env)
            if new_cwd is None:
                return _reject(f"cd: {why}")
            reads.append((seg.words[-1], str(new_cwd)))
            if why is not None:
                unresolved = unresolved or f"cd: {why}"
            cwd = new_cwd
            # The paths that follow are still read from the new place, so a secret one is named
            if seg.redirected:
                unresolved = unresolved or "cd: cd with a redirection"
            if after_command:
                skippable = skippable or seg.words[-1]
        elif head == "git":
            found, why = _git_candidates(args)
            if why is not None:
                return _reject(why)
            unresolved = unresolved or found.asks
            # git reads its paths from where -C takes it and from the top of the repository, so
            # their readings from the shell's place are checked here but not given to path rules
            count = len(found.dirs) + len(found.words)
            elsewhere = frozenset(range(len(candidates), len(candidates) + count))
            candidates.extend((*found.dirs, *found.words))
            git = found
        elif head in _PATTERN_FIRST:
            search = _search_args(head, args)
            unopened = frozenset(len(candidates) + i for i in search.unopened)
            one_word = frozenset(len(candidates) + i for i in search.one_word)
            candidates.extend(search.words)
        elif head in _PATH_ARG_COMMANDS:
            words = list(_path_candidates(args))
            # tr reads its arguments as sets of characters
            if head == "tr":
                unopened = frozenset(range(len(candidates), len(candidates) + len(words)))
            # jq reads its first operand as its program, and the words after it as files
            at = _jq_program(args) if head == "jq" else None
            if at is not None:
                program = len(candidates) + at
            candidates.extend(words)
        for i, tok in enumerate(candidates):
            # 開かない語（検索語・文字の集合）は、Windows が読み替える名前の形でも断らない。
            # 外と秘密の検査は、ほかの語と同じに掛ける
            refused = [] if i in unopened else unusable
            opened = None if i in unopened or i in elsewhere else reads
            single = i in one_word or i == program
            if single and any(c in tok for c in _GLOB_CHARS):
                # The shell makes a glob that matches several names several words, and grep, rg
                # and jq read the names after the first as files
                matched: list[tuple[str, str]] = []
                # A value grep or rg opens as a file is checked as each name it may become
                word = _OneWord(stays=i in unopened or i == program)
                why = _check_path(tok, cwd, jail, secrets, hits, refused, matched, word)
                several = word.names > 1
                # The program of jq is not a file it opens, so it is not a read while one word
                if several or (opened is not None and i != program):
                    reads.extend(matched)
                if several and i != program:
                    why = why or f"{head}: glob that the shell makes several words: {tok}"
            else:
                read_to = None if i == program else opened
                why = _check_path(tok, cwd, jail, secrets, hits, refused, read_to)
            unresolved = unresolved or why
        if git is not None:
            why = _check_git_places(git, cwd, jail, secrets, hits, unusable, reads)
            unresolved = unresolved or why
        after_command = after_command or head != "cd"
    opened_paths = tuple(dict.fromkeys(reads))
    if hits:
        unique = tuple(dict.fromkeys(hits))
        return AutoAllowVerdict(
            kind="secret", reason="secret file", paths=unique, reads=opened_paths
        )
    if unresolved is not None:
        return _reject(unresolved)
    if unusable:
        return _reject(f"path not usable on Windows: {unusable[0]}")
    return AutoAllowVerdict(kind="allow", reads=opened_paths)


def is_provably_read_only(
    command: str, *, jail: WorkspaceJail, secrets: SecretMatcher | None = None
) -> bool:
    """:func:`evaluate_auto_allow` が ``allow`` を返すか（述語形）。"""
    matcher = secrets if secrets is not None else SecretMatcher(_DEFAULT_SECRET_PATTERNS)
    return evaluate_auto_allow(command, jail=jail, secrets=matcher).kind == "allow"
