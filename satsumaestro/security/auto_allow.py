"""bash 読み取り自動許可の判定。"""

from __future__ import annotations

import fnmatch
import glob
import os
import re
import shlex
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from satsumaestro.config.models import PermissionConfig
from satsumaestro.osdep.paths import foreign_share
from satsumaestro.osdep.shell import child_homes, host_path
from satsumaestro.osdep.shell_glob import path_globs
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
    # Options that read the names of the files to open from a file. They write nothing, and are
    # refused because those names are never checked against the workspace and the secret patterns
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


_RG_VALUE_OPTS = frozenset(
    {
        "-e",
        "--regexp",
        "-f",
        "--file",
        "-g",
        "--glob",
        "--iglob",
        "-t",
        "--type",
        "-T",
        "--type-not",
        "--type-add",
        "-A",
        "--after-context",
        "-B",
        "--before-context",
        "-C",
        "--context",
        "-m",
        "--max-count",
        "-M",
        "--max-columns",
        "-j",
        "--threads",
        "-E",
        "--encoding",
        "-r",
        "--replace",
        "--color",
        "--colors",
        "--sort",
        "--sortr",
        "--max-depth",
        "--max-filesize",
        "--ignore-file",
        "--context-separator",
        "--path-separator",
    }
)


def _rg_rule(args: list[str], cwd: Path) -> str | None:
    positionals = _positionals(args, _RG_VALUE_OPTS)
    if len(positionals) < 2:
        return "rg requires explicit file arguments (directory search is recursive)"
    for tok in positionals[1:]:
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


_GIT_CONDITIONAL: dict[str, Callable[[list[str]], bool]] = {
    "branch": _git_branch_ok,
    "tag": _git_tag_ok,
    "remote": _git_remote_ok,
    "stash": _git_stash_ok,
    "worktree": _git_worktree_ok,
    "reflog": _git_reflog_ok,
}
_GIT_INDEX_PREFIX = re.compile(r":(?:\d+:)?")


def _git_path_forms(t: str) -> list[str]:
    """git の位置引数から検査すべきパス形を返す。"""
    forms = [t]
    if t.startswith(":"):
        rest = _GIT_INDEX_PREFIX.sub("", t, count=1)
        if rest.startswith("(") and ")" in rest:
            rest = rest.split(")", 1)[1]
        if rest:
            forms.append(rest)
    elif ":" in t:
        forms.append(t.split(":", 1)[1])
    return forms


def _git_candidates(args: list[str]) -> tuple[list[str], str | None]:
    """git 引数を検査し、(パス候補, 不許可理由) を返す。"""
    paths: list[str] = []
    i = 0
    while i < len(args) and args[i].startswith("-"):
        tok = args[i]
        if tok == "-C":
            if i + 1 >= len(args):
                return paths, "git -C without a path"
            paths.append(args[i + 1])
            i += 2
            continue
        if tok in _GIT_GLOBAL_NOARG:
            i += 1
            continue
        if tok == "--version":
            return paths, None
        return paths, f"git global option {tok}"
    if i >= len(args):
        return paths, "bare git"
    sub, rest = args[i], args[i + 1 :]
    for t in rest:
        if t in _GIT_FORBIDDEN_EXACT or _forbidden_option(t, _GIT_FORBIDDEN_PREFIXES, frozenset()):
            return paths, f"git option {t}"
        if sub == "grep" and _forbidden_option(t, _GIT_GREP_FORBIDDEN_PREFIXES, _GIT_GREP_SHORT):
            return paths, f"git grep option {t}"
    for t in _option_values(rest):
        paths.extend(_git_path_forms(t))
    if sub in _GIT_UNCONDITIONAL:
        for t in _positionals(rest):
            paths.extend(_git_path_forms(t))
        return paths, None
    check = _GIT_CONDITIONAL.get(sub)
    if check is None:
        return paths, f"git subcommand {sub}"
    if not check(rest):
        return paths, f"git {sub} with non-listing arguments"
    for t in _positionals(rest):
        paths.extend(_git_path_forms(t))
    return paths, None


@dataclass
class _Segment:
    words: list[str] = field(default_factory=list)
    extra_paths: list[str] = field(default_factory=list)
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
            i += 2
            continue
        if tok == ">&" and nxt is not None and nxt.isdigit():
            _drop_trailing_fd(cur)
            i += 2
            continue
        if tok == ">" and nxt == "/dev/null":
            _drop_trailing_fd(cur)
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


def _check_path(
    tok: str,
    cwd: Path,
    jail: WorkspaceJail,
    secrets: SecretMatcher,
    hits: list[str],
    unusable: list[str],
) -> str | None:
    """``tok`` が workspace 内へ解決されるか検査し、秘密該当を ``hits`` へ積む。"""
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
        found = _check_reading(text, place, jail, secrets, hits, unusable)
        why = why or found
    return why


def _check_reading(
    text: str,
    cwd: Path,
    jail: WorkspaceJail,
    secrets: SecretMatcher,
    hits: list[str],
    unusable: list[str],
) -> str | None:
    """``cwd`` で読んだ ``text`` を検査する（:func:`_check_path` の読み方 1 つ分）。"""
    # Windows は、展開の前に Git Bash の読み方で写す（写さずに /c/proj/.en* を展開すると 0 件）。
    # 別の共有を指す語は、触れずに外として断る
    word = host_path(text)
    if foreign_share(word, jail.root):
        return f"outside workspace: {word}"
    if any(c in word for c in _GLOB_CHARS):
        targets = glob.glob(word, root_dir=str(cwd)) or [word]
    else:
        targets = [word]
    for t in targets:
        candidate = _word_path(t, cwd)
        try:
            resolved = jail.resolve(candidate)
        except UnusablePathError:
            # Windows が読み替える名前（.env. は .env）。断るのは、読み替えた先の秘密を見てから
            unusable.append(t)
            read_as = _as_windows_reads(candidate)
            if read_as is None or not read_as.is_relative_to(jail.root):
                continue
            resolved = read_as
        except PathEscapeError:
            return f"outside workspace: {t}"
        rel = "" if resolved == jail.root else resolved.relative_to(jail.root).as_posix()
        if secrets.matches(rel) or secrets.matches(os.path.basename(t)):
            hits.append(rel or t)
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
# grep が値を取るオプション（-e・-f は検索語を渡す形なので、_unopened が先に見る）
_GREP_VALUE_OPTS = frozenset(
    {
        "-A",
        "--after-context",
        "-B",
        "--before-context",
        "-C",
        "--context",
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


def _unopened(head: str, args: list[str], count: int) -> Sequence[int]:
    """``_path_candidates(args)`` の語のうち、コマンドがファイルとして開かない語の位置。"""
    # tr は全部（文字の集合）。grep・rg は最初の位置引数（検索語）。検索語をオプションで渡す形
    # （-e・-f と長い名前・まとめ書き）・単独の -・rg --files では、位置引数は全部開く語とみなす
    if head == "tr":
        return range(count)
    if head not in _PATTERN_FIRST:
        return ()
    options = args[: args.index("--")] if "--" in args else args
    for tok in options:
        if tok == "-" or (head == "rg" and tok == "--files"):
            return ()
        if tok.startswith("--"):
            name = tok[2:].split("=", 1)[0]
            if name and ("regexp".startswith(name) or "file".startswith(name)):
                return ()
        elif tok.startswith("-") and ("e" in tok or "f" in tok):
            return ()
    # 候補はオプションに付いた値が先に並び、その次に位置引数が並ぶ（_path_candidates）。
    # 検索語は、オプションが次の語で取る値（-A 1 の 1）を飛ばした最初の位置引数
    takes = _RG_VALUE_OPTS if head == "rg" else _GREP_VALUE_OPTS
    slot = sum(1 for _ in _option_values(args))
    value_next: bool | None = False
    for tok in options:
        if value_next:
            # 値は - で始まっていても値（--label -A）。候補に並ぶのは、- で始まらない値だけ
            value_next = False
            if not tok.startswith("-"):
                slot += 1
        elif tok.startswith("-"):
            value_next = _value_follows(tok, takes)
            if value_next is None:
                return ()
        else:
            break
    return (slot,) if slot < count else ()


def _value_follows(tok: str, takes: frozenset[str]) -> bool | None:
    """オプション ``tok`` の値が次の語か（決められなければ None）。``takes`` は値を取る名前。"""
    if tok.startswith("--"):
        # --opt=value は値を持っている
        if "=" in tok:
            return False
        if tok in takes:
            return True
        # GNU の長い名前は途中まででも通る。値を取るオプションの省略かもしれない語は決めない
        return None if any(name.startswith(tok) for name in takes) else False
    # まとめ書き（-nA）は、値を取る字が最後にあるときだけ、次の語が値
    for i, letter in enumerate(tok[1:], start=1):
        if f"-{letter}" in takes:
            return i == len(tok) - 1
    return False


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
    for seg in segments:
        head = seg.words[0]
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
        if head == "cd":
            new_cwd, names, why = _apply_cd(seg, cwd, names, jail, env)
            if new_cwd is None:
                return _reject(f"cd: {why}")
            if why is not None:
                unresolved = unresolved or f"cd: {why}"
            cwd = new_cwd
        elif head == "git":
            paths, why = _git_candidates(args)
            if why is not None:
                return _reject(why)
            candidates.extend(paths)
        elif head in _PATH_ARG_COMMANDS:
            words = list(_path_candidates(args))
            first = len(candidates)
            unopened = frozenset(first + i for i in _unopened(head, args, len(words)))
            candidates.extend(words)
        for i, tok in enumerate(candidates):
            # 開かない語（検索語・文字の集合）は、Windows が読み替える名前の形でも断らない。
            # 外と秘密の検査は、ほかの語と同じに掛ける
            refused = [] if i in unopened else unusable
            why = _check_path(tok, cwd, jail, secrets, hits, refused)
            unresolved = unresolved or why
    if hits:
        unique = tuple(dict.fromkeys(hits))
        return AutoAllowVerdict(kind="secret", reason="secret file", paths=unique)
    if unresolved is not None:
        return _reject(unresolved)
    if unusable:
        return _reject(f"path not usable on Windows: {unusable[0]}")
    return AutoAllowVerdict(kind="allow")


def is_provably_read_only(
    command: str, *, jail: WorkspaceJail, secrets: SecretMatcher | None = None
) -> bool:
    """:func:`evaluate_auto_allow` が ``allow`` を返すか（述語形）。"""
    matcher = secrets if secrets is not None else SecretMatcher(_DEFAULT_SECRET_PATTERNS)
    return evaluate_auto_allow(command, jail=jail, secrets=matcher).kind == "allow"
