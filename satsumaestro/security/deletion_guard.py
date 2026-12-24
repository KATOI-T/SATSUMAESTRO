"""削除の絶対禁止。"""

from __future__ import annotations

import glob
import os
import re
import shlex
import stat
from collections.abc import Callable, Generator, Iterator
from pathlib import Path, PurePath
from typing import NamedTuple

from satsumaestro.osdep.host import effective_uid
from satsumaestro.osdep.paths import (
    foreign_share,
    names_component,
    shell_cd_names,
    shell_link,
    shell_names,
    shell_readings,
    windows_anchored,
    windows_system_dirs,
)
from satsumaestro.osdep.shell import command_name as written_name
from satsumaestro.osdep.shell import (
    expands_like_shell,
    extra_wrappers,
    host_path,
    name_separators,
    program_name,
    shell_root,
    shell_temp,
)
from satsumaestro.osdep.shell_glob import may_match, path_globs, written_glob
from satsumaestro.security import command_words
from satsumaestro.security.find_expr import FindExpression, exec_actions
from satsumaestro.util.paths import AGENT_DIRNAME, default_config_home, in_state_dir, inside_entry

PROHIBITED_DELETION_PREFIX = "deletion prohibited:"

PROHIBITED_DELETION_GUIDANCE = (
    "This deletion is prohibited by SATSUMAESTRO and cannot be performed by any tool, "
    "regardless of permissions or user approval. Do not retry it or rephrase it with another "
    "command, flag, or path spelling. Tell the user it cannot be done here; if it is really "
    "needed, the user must do it themselves."
)

_DELETE_COMMANDS = frozenset({"rm", "rmdir", "unlink"})
_PRIVILEGE_COMMANDS = frozenset({"sudo", "doas"})
_WRAPPERS = frozenset({"command", "builtin", "exec", "nice", "nohup", "time"})
# 今のシェルの中で動かす前置き（ほかの包みの後ろの cd と eval は子のプロセスで動く）
_IN_SHELL = frozenset({"command", "builtin", "time"})
# 動かないかもしれない cd などの後に、シェルがいるかもしれない場所の数の上限
_MAX_PLACES = 16
# その場所をシェルが呼ぶ名前まで分けた候補の数の上限（場所ごとに、リンクを通る呼び方 3 つまでの分）
_MAX_CALLED = 4 * _MAX_PLACES
# 見つけたファイルのディレクトリで動かす find の動作
_DIR_ACTIONS = frozenset({"-execdir", "-okdir"})
_ENV_ESCAPES = {"f": "\f", "n": "\n", "r": "\r", "t": "\t", "v": "\v", "_": " "}
# 削除の判定で剥がす包みと、値を次の語で取るオプション（短い形の字・長い形）
_WRAPPER_OPTIONS: dict[str, tuple[str, frozenset[str]]] = {
    "arch": ("", frozenset()),
    "builtin": ("", frozenset()),
    "caffeinate": ("tw", frozenset()),
    "command": ("", frozenset()),
    "env": ("uCPSa", frozenset({"--unset", "--chdir", "--split-string", "--argv0"})),
    "exec": ("a", frozenset()),
    "nice": ("n", frozenset({"--adjustment"})),
    "nohup": ("", frozenset()),
    "setsid": ("", frozenset()),
    "stdbuf": ("ioe", frozenset({"--input", "--output", "--error"})),
    "time": ("fo", frozenset({"--format", "--output"})),
    "timeout": ("sk", frozenset({"--signal", "--kill-after"})),
    "xargs": (
        "adEILnPsJRS",
        frozenset(
            {
                "--arg-file",
                "--delimiter",
                "--max-args",
                "--max-chars",
                "--max-procs",
                "--process-slot-var",
            }
        ),
    ),
}
# The options of the macOS arch are whole words, a second leading dash is ignored,
# and only these take a value, as the next word or after "="
_ARCH_VALUE_OPTIONS = frozenset({"-arch", "-d", "-e"})
# The options that add no architecture (-32 adds none on Apple silicon); with only these,
# ARCHPREFERENCE or an archSettings file can make arch run another program than the one written
_ARCH_OTHER_OPTIONS = frozenset({"-32", "-c", "-d", "-e", "-h"})
# 文を読んで動かすシェルと、値を次の語で取るオプション
_SHELLS = frozenset({"sh", "bash", "zsh", "dash", "ksh", "mksh", "ash", "yash", "fish"})
_SHELL_VALUE_OPTIONS = frozenset({"-o", "+o", "-O", "+O", "--rcfile", "--init-file"})
_SHELL_SCRIPT_OPTIONS = frozenset({"--command", "--init-command"})
_PRIVILEGE_VALUE_SHORT = frozenset("aCDghprRtTUu")
_PRIVILEGE_VALUE_LONG = frozenset(
    {
        "--chdir",
        "--chroot",
        "--close-from",
        "--command-timeout",
        "--group",
        "--host",
        "--other-user",
        "--prompt",
        "--role",
        "--type",
        "--user",
    }
)
_GLOB_CHARS = frozenset("*?[")
# The builtins a glob command name is read as when it may expand to them, besides the wrappers,
# shells and deleters (the shell runs a builtin such as eval or cd that a glob expands to)
_GLOB_READ_AS = frozenset({"eval", "alias", "find", "cd", "pushd", "popd"})
# The most readings of glob command names in one command, so that globs in a row stay cheap
_MAX_GLOB_READINGS = 64
_ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\+?=")
# 起点の前に置ける find のオプション（GNU と BSD）と、-f で始まる式の語
_FIND_FLAGS = frozenset("EHLPXdsx")
_FIND_F_PRIMARIES = frozenset(
    {
        "-false",
        "-files0-from",
        "-flags",
        "-fls",
        "-follow",
        "-fprint",
        "-fprint0",
        "-fprintf",
        "-fstype",
    }
)


# コマンドが読まれる場所。None はコマンドから決められない場所（find -execdir の中・cd - の後など）
_Place = Path | None


class _Called(NamedTuple):
    """リンクを通る名前で呼ばれている場所（cd は、この名前の上で ``..`` を畳む）。"""

    place: Path
    name: str


# シェルがいる場所の候補。シェルの呼ぶ名前が、場所から読めるものと違うときだけ、名前を添える
_Here = Path | _Called | None


class _Deletion(NamedTuple):
    privileged: bool
    name: str
    args: list[str]
    base: _Place
    targets: list[Path]
    unplaced: str = ""


class _GlobReadings:
    """1 つのコマンドを読む間に、グロブで書いたコマンド名を、展開されうる名前で読み直した文。"""

    def __init__(self) -> None:
        self.count = 0

    def names(self, name: str) -> list[str]:
        """グロブの ``name`` が展開されうる、包み・シェル・削除・cd などの名前。"""
        if not any(c in name for c in _GLOB_CHARS):
            return []
        # The reading follows the options of these wrappers, which include each of _WRAPPERS
        wrappers = _PRIVILEGE_COMMANDS | frozenset(_WRAPPER_OPTIONS) | extra_wrappers()
        known = wrappers | _SHELLS | _DELETE_COMMANDS | _GLOB_READ_AS
        found = sorted(k for k in known if may_match(k, name))
        self.count += len(found)
        if self.count > _MAX_GLOB_READINGS:
            raise command_words.CommandTooComplex(
                f"the glob command names of this command have over {_MAX_GLOB_READINGS} readings"
                " in all; write the names out or split the command"
            )
        return found

    def texts(self, name: str, args: list[str], inputs: list[str]) -> list[str]:
        """``name`` を、展開されうる包み・シェル・削除・cd などの名前に替えた文（入力も渡す）。"""
        given = "".join(f" <<< {shlex.quote(text)}" for text in inputs)
        return [shlex.join([known, *args]) + given for known in self.names(name)]


class _FindParts(NamedTuple):
    follow: bool
    depth: bool
    roots: list[str]
    expression: list[str]


def check_path(path: str, cwd: Path) -> str | None:
    """``path``（作業ディレクトリ基準）の削除が禁止なら理由（1 行目の文言）を返す。"""
    target = _target(path, cwd)
    return None if target is None else _forbidden(target, cwd.resolve())


def check_bash(command: str, cwd: Path) -> str | None:
    """bash コマンド中の削除が禁止なら理由を返す。"""
    workspace = cwd.resolve()
    for found in _deletions(command, workspace):
        if found.unplaced:
            return _unplaced_reason(found.unplaced, found.base)
        for target in found.targets:
            reason = _forbidden(target, workspace, allow_workspace=found.name == "find")
            if reason is not None:
                return reason
            if found.privileged:
                return f"{PROHIBITED_DELETION_PREFIX} cannot delete with sudo ({target})"
        if found.privileged and not found.targets:
            return f"{PROHIBITED_DELETION_PREFIX} cannot delete with sudo"
        if found.name == "find":
            hit = _find_reaches_state(found.args, found.base, workspace)
            if hit is not None:
                return _state_reason(hit)
    return None


def _unplaced_reason(raw: str, base: _Place) -> str:
    if _as_read(raw, base) != [(raw, base)]:
        why = (
            "the shell reads it through a link under /proc or /dev, and the command does not "
            "show where that link leads"
        )
    else:
        why = (
            "it is read from a directory the command does not name (find -execdir or "
            "-okdir, or a cd, pushd or popd whose destination is not written out)"
        )
    return f"{PROHIBITED_DELETION_PREFIX} cannot tell which path {raw!r} names: {why}"


def path_targets(path: str, cwd: Path) -> list[Path]:
    """``delete_path`` の削除対象（絶対パス）。"""
    target = _target(path, cwd.resolve())
    return [] if target is None else [target]


def bash_targets(command: str, cwd: Path) -> list[Path]:
    """bash コマンドが消すパス（絶対パス）。"""
    return [t for found in _deletions(command, cwd.resolve()) for t in found.targets]


def simple_commands(command: str) -> list[tuple[bool, str, list[str]]] | None:
    """単純コマンドごとの (特権付きか, コマンド名, 引数)。読めなければ ``None``。"""
    try:
        tokens = command_words.tokenize(command)
        segments = None if tokens is None else command_words.segments(tokens)
    except command_words.CommandTooComplex:
        return None
    return None if segments is None else [_unwrap(words, fold=False) for words in segments]


def deletes(name: str, args: list[str]) -> bool:
    """単純コマンド ``name args`` がファイルを消すか（``rm`` / ``find -delete`` など）。"""
    return _deletion_targets(name, args) is not None


def _deletions(command: str, workspace: Path) -> Iterator[_Deletion]:
    """削除コマンドごとに、特権付きか・名前・引数・基準の場所・対象の絶対パスを返す。"""
    # find の -exec などが動かすコマンドも、_located_commands がその場所で返す
    for privileged, name, args, base, _inputs in _located_commands(command, workspace):
        paths = _deletion_targets(name, args)
        if paths is not None:
            targets, unplaced = _placed(paths, base, workspace, roots=name == "find")
            yield _Deletion(privileged, name, args, base, targets, unplaced)


def _placed(
    raws: list[str], base: _Place, workspace: Path, *, roots: bool = False
) -> tuple[list[Path], str]:
    """削除の対象の絶対パスと、どこを指すか決められない書き方（あれば）。"""
    # 場所の分からない相対パスは、上へ辿るか . なら決められない。状態ディレクトリの名前を
    # 通るなら、その状態ディレクトリとみなす。find の起点は _find_reaches_state が見る
    targets: list[Path] = []
    for written in raws:
        reads = _as_read(written, base)
        if reads is None:
            return [], written
        for raw, here in reads:
            if here is not None:
                targets += _expand(raw, here)
            elif _absolute(raw) or "$" in raw:
                targets += _expand(raw, workspace)
            elif not roots and (
                any(_climbs(one) for one in _glob_forms(raw)) or os.path.normpath(raw) == "."
            ):
                return [], written
            else:
                targets += _named_state_dirs([raw], workspace)
    return targets, ""


# リンクの先をたどり直す回数の上限（超えたら、行き先を読めないものとして扱う）
_MAX_LINKS = 8


def _as_read(raw: str, here: _Place, depth: int = 0) -> list[tuple[str, _Place]] | None:
    """シェルが ``raw`` を読み得る（書き方, 場所）の一覧。行き先を読めなければ None。"""
    # POSIX は書かれたまま。Windows の Git Bash は、/proc/self/cwd/x をその場所からの x と読み、
    # 相対の .. を自分の名前空間で畳む（置き場所の外へ上がる書き方と、シェルの根を通る書き方は、
    # 根からの書き方に直す）
    roots = [str(root) for root in _shell_roots()]
    spot = None if here is None else str(here)
    texts = [raw]
    if spot is not None:
        texts = shell_readings(raw, here=spot, roots=roots, temp=shell_temp())
    found: list[tuple[str, _Place]] = []
    for text in texts:
        link = shell_link(text, here=spot, roots=roots)
        if link is None:
            found.append((text, here))
            continue
        if link.rest is None or depth >= _MAX_LINKS:
            return None
        inner = _as_read(link.rest, here if link.here else None, depth + 1)
        if inner is None:
            return None
        found += inner
    return list(dict.fromkeys(found))


def _named_state_dirs(raws: list[str], workspace: Path) -> list[Path]:
    """場所の決まらない相対パスのうち、状態ディレクトリの名前を通るものが届き得る状態ディレクトリ。"""
    home = _config_home()
    places = {AGENT_DIRNAME: workspace / AGENT_DIRNAME, home.name: home}
    return [
        place
        for raw in raws
        for name, place in places.items()
        if name and any(_may_name(part, name) for part in PurePath(raw).parts)
    ]


def _may_name(part: str, name: str) -> bool:
    """パスの成分 ``part``（グロブでもよい）が ``name`` を指し得るか（大小は区別しない）。"""
    folded, wanted = part.casefold(), name.casefold()
    if folded == wanted:
        return True
    if not any(c in part for c in _GLOB_CHARS):
        return False
    # シェルのグロブは、. で始まる名前に . で始まらない型を当てない
    if wanted.startswith(".") and not folded.startswith("."):
        return False
    return may_match(wanted, folded)


def _absolute(raw: str) -> bool:
    raw = host_path(raw.replace("${HOME}", "~").replace("$HOME", "~"))
    return os.path.isabs(os.path.expanduser(raw))


def _remote(path: Path | str, near: _Place) -> bool:
    """触れるとそのサーバへ接続する、別の共有のパスか（``near`` と同じ共有なら触れてよい）。"""
    return foreign_share(path, "" if near is None else near)


def _climbs(raw: str) -> bool:
    return not raw.startswith(("/", "~", "$")) and ".." in Path(raw).parts


def _glob_forms(raw: str) -> list[str]:
    """``raw`` と、シェルがそのグロブを展開しうるパスを拾う glob（``.`` と ``..`` の段も）。"""
    if not any(c in raw for c in _GLOB_CHARS):
        return [raw]
    globs = path_globs(raw)
    if globs is None:
        raise command_words.CommandTooComplex(f"the glob may stand for too many paths: {raw}")
    return globs


def _shell_matches(pattern: str, base: Path) -> list[str]:
    """シェルがグロブ ``pattern`` を展開しうる名前（相対の型なら ``base`` からの相対の名前）。"""
    found: list[str] = []
    for one in _glob_forms(pattern):
        try:
            found += glob.glob(host_path(one), root_dir=base)
        except ValueError:
            continue
    return sorted(dict.fromkeys(found))


_Located = Generator[tuple[bool, str, list[str], _Place, list[str]], None, list[_Here]]


def _located_commands(command: str, workspace: Path) -> _Located:
    """単純コマンドごとの (特権付きか, 名前, 引数, 基準の場所, ``<<`` と ``<<<`` の入力)。"""
    starts = start_places(workspace)
    return (yield from _located_script(command, starts, 0, False, None, False, _GlobReadings()))


def start_places(workspace: Path) -> list[_Here]:
    """コマンドが始まる場所の候補。"""
    # 環境の PWD がその場所を指していれば、シェルはその名前で呼ぶ（リンクを通る名前でも）
    named = _called_ends([os.environ.get("PWD", "")], workspace, False)
    return [workspace, *(end for end in named if end != workspace and _where(end) == workspace)]


def _where(here: _Here) -> _Place:
    """候補 ``here`` の場所（cd のほかのコマンドは、名前でなく場所から読む）。"""
    return here.place if isinstance(here, _Called) else here


def _located_script(
    script: str,
    starts: list[_Here],
    depth: int,
    privileged: bool,
    functions: command_words.Functions | None,
    cdpath: bool,
    globs: _GlobReadings,
) -> _Located:
    """文の中の単純コマンド。読み終えた場所の候補を返す。"""
    tokens = command_words.tokenize(script, complete_lines=True)
    if tokens is None:
        return starts
    return (yield from _located_tokens(tokens, starts, depth, privileged, functions, cdpath, globs))


def _located_tokens(
    tokens: list[command_words.Token],
    starts: list[_Here],
    depth: int,
    privileged: bool,
    functions: command_words.Functions | None,
    cdpath: bool,
    globs: _GlobReadings,
) -> _Located:
    """字句の並びの :func:`_located_script`。"""
    # cd・pushd・popd・env -C・eval の中の cd・呼んだ関数の中の cd をたどる。( … ) と置き換えの
    # 中の cd は外へ効かせない。動かないかもしれない移動の後は、前の場所も候補に残す
    # sh -c や find -exec・呼んだ関数の本体が動かすコマンドも、その後に続けて返す
    cdpath = cdpath or _sets_cdpath(tokens)
    places: dict[command_words.Scope | None, list[_Here]] = {None: starts}
    for found in command_words.commands(tokens, functions=functions):
        heres = _place(places, found.scope)
        moves: list[str] = []
        inner_privileged, name, args = _unwrap(found.words, moves=moves)
        # 呼んだ関数の本体は、呼んだ所のシェルで動く（同じ名前の組み込みは動かない）
        body = found.functions.called(found.words)
        own, own_args = _in_shell(found.words) if body is None else ("", [])
        moved = _directory_change(own, own_args, heres, found.conditional, cdpath)
        if moved is not None:
            places[found.scope] = moved
            continue
        bases = list(dict.fromkeys(to for here in heres for to in _moved(here, moves)))
        ends = yield from _with_inner(
            privileged or inner_privileged,
            name,
            args,
            bases,
            found.inputs,
            depth,
            globs,
            found.functions,
            cdpath,
        )
        if body is not None:
            _deeper(depth)
            ends = yield from _located_tokens(
                body, heres, depth + 1, privileged, found.functions, cdpath, globs
            )
        # 関数は定義が動いていないかもしれないので、呼ぶ前の場所も残す
        if own == "eval" or body is not None:
            places[found.scope] = _settled(heres, ends, found.conditional or body is not None)
        elif any(c in own for c in _GLOB_CHARS):
            # A glob may expand to cd or eval and move the shell, or to neither
            places[found.scope] = _settled(heres, ends, True)
    return places[None]


def _settled(before: list[_Here], after: list[_Here], conditional: bool) -> list[_Here]:
    """動いた後の場所の候補。動かないかもしれなければ、前の場所も残す。"""
    # 動いた後の場所を先に置く（断る理由には、先に当たった場所の対象が出る）
    places = list(dict.fromkeys([*after, *before] if conditional else after))
    # 同じ場所の呼び方の違いは、場所の数に数えない（リンクを通る名前で始まった作業場所でも、
    # 読める cd の数が変わらない）
    if len(set(map(_where, places))) > _MAX_PLACES:
        raise command_words.CommandTooComplex(f"the shell may be in more than {_MAX_PLACES} places")
    if len(places) > _MAX_CALLED:
        reason = f"the shell may call its place by more than {_MAX_CALLED} names"
        raise command_words.CommandTooComplex(reason)
    return places


def _directory_change(
    name: str, args: list[str], heres: list[_Here], conditional: bool, cdpath: bool
) -> list[_Here] | None:
    """cd・pushd・popd なら、その後の場所の候補。ほかのコマンドなら None。"""
    if name == "cd":
        return _cd_places(args, heres, conditional, cdpath)
    if name not in ("pushd", "popd"):
        return None
    if "-n" in args:
        return heres
    if name == "pushd" and args and not re.fullmatch(r"[+-][0-9]+", args[-1]):
        return _cd_places(args[-1:], heres, conditional, cdpath)
    # 引数なしの pushd・+N・-N・popd は、積んだ場所のどれかへ移る（積んでいなければ失敗する）
    return _settled(heres, [None], True)


def _cd_places(args: list[str], heres: list[_Here], conditional: bool, cdpath: bool) -> list[_Here]:
    """cd の後の場所の候補。行き先が今ディレクトリでなければ、失敗して残る場所も含める。"""
    operands = _cd_operands(args)
    after: list[_Here] = []
    for here in heres:
        place = _where(here)
        ends = _cd(operands, place, cdpath)
        to = ends[0] if len(ends) == 1 else None
        sure = to is not None and len(operands) <= 1 and to.is_dir() and _read_alike(operands)
        # 読み方ごとに行き先が違えば、そのすべてを候補にする（後のコマンドをどの行き先でも判定する）
        split = ends if len(ends) > 1 else []
        after += [to] if sure else [*split, here, to]
        # シェルは、今の場所の名前の上で .. を畳んで移る。その行き先も候補にする
        after += _called_ends(operands, here, cdpath)
        if operands and _climbs_from_link(operands[0], place):
            after += [here, None]
    return _settled(heres, after, conditional)


def _read_alike(operands: list[str]) -> bool:
    """どのシェルも cd の行き先を同じ名前に読むか（違えば、移らないシェルもある）。"""
    return not operands or _glob_forms(operands[0]) == [written_glob(operands[0])]


def _climbs_from_link(raw: str, here: _Place) -> bool:
    """リンクの先から上へ辿る行き先か（``/proc/self/cwd/..`` など）。"""
    # cd は .. を字面で畳んでから移るので、リンクの先の親でなく /proc の中へ移ることがある
    reads = _as_read(raw, here)
    return reads is not None and reads != [(raw, here)] and any(_climbs(r) for r, _ in reads)


def _cd_operands(args: list[str]) -> list[str]:
    """cd のオプション（-L・-P など。-- まで）を除いた引数。"""
    for i, arg in enumerate(args):
        if arg == "--":
            return args[i + 1 :]
        if arg == "-" or not arg.startswith("-"):
            return args[i:]
    return []


def _sets_cdpath(tokens: list[command_words.Token]) -> bool:
    """cd の相対の行き先を CDPATH から探すかもしれないか（環境にあるか、コマンドに書いてある）。"""
    return "CDPATH" in os.environ or any("CDPATH" in token.text for token in tokens)


def _deeper(depth: int) -> None:
    if depth >= command_words.MAX_DEPTH:
        limit = command_words.MAX_DEPTH
        raise command_words.CommandTooComplex(f"commands are nested more than {limit} deep")


def _place(
    places: dict[command_words.Scope | None, list[_Here]], scope: command_words.Scope | None
) -> list[_Here]:
    """環境 ``scope`` の今の場所の候補。初めて見る環境は、外の環境の今の場所から始まる。"""
    unseen: list[command_words.Scope] = []
    while scope is not None and scope not in places:
        unseen.append(scope)
        scope = scope.outer
    here = places[scope]
    for inner in unseen:
        places[inner] = here
    return here


def _in_shell(words: list[str]) -> tuple[str, list[str]]:
    """今のシェルの中で動くコマンドの (名前, 引数)。子のプロセスで動く包みの後ろなら、その包み。"""
    i = 0
    while i < len(words) and (_ASSIGNMENT.match(words[i]) or words[i] in _IN_SHELL):
        i += 1
        while i < len(words) and words[i] in ("-p", "--"):
            i += 1
    return (words[i], words[i + 1 :]) if i < len(words) else ("", [])


def _with_inner(
    privileged: bool,
    name: str,
    args: list[str],
    bases: list[_Here],
    inputs: list[str],
    depth: int,
    globs: _GlobReadings,
    functions: command_words.Functions | None = None,
    cdpath: bool = False,
) -> _Located:
    """コマンドと、それが動かすコマンド。文を読んだなら、その文を読み終えた場所の候補を返す。"""
    for place in dict.fromkeys(_where(base) for base in bases):
        yield privileged, name, args, place, inputs
    scripts = _scripts(name, args, inputs)
    actions = _find_actions(args) if name == "find" else []
    readings = globs.texts(name, args, inputs)
    if scripts or actions or readings:
        _deeper(depth)
    end = bases
    for script in scripts:
        places = script_places(name, bases)
        end = yield from _located_script(
            script, places, depth + 1, privileged, functions, cdpath, globs
        )
    for action, words in actions:
        moves: list[str] = []
        inner_privileged, inner, inner_args = _unwrap(words, moves=moves)
        # -execdir と -okdir は、見つけたファイルのディレクトリで動く
        starts: list[_Here] = [None] if action in _DIR_ACTIONS else bases
        inner_bases = list(dict.fromkeys(to for base in starts for to in _moved(base, moves)))
        yield from _with_inner(
            privileged or inner_privileged,
            inner,
            inner_args,
            inner_bases,
            [],
            depth + 1,
            globs,
            cdpath=cdpath,
        )
    # The places after a reading as cd or eval; a reading as another program leaves them
    for text in readings:
        moved = yield from _located_script(
            text, bases, depth + 1, privileged, functions, cdpath, globs
        )
        end = list(dict.fromkeys([*end, *moved]))
    return end


def script_places(name: str, bases: list[_Here]) -> list[_Here]:
    """``name`` が動かす文を読む場所。alias の値は、後で使う所で動くので決めない。"""
    return [None] if name == "alias" else bases


def _moved(base: _Here, moves: list[str]) -> list[_Here]:
    """``env -C`` などの移動を順にたどった後の場所の候補。"""
    # 読み方ごとに行き先が違えば、そのすべてと、決められない場所を候補にする
    if not moves:
        return [base]
    places: list[_Here] = [_where(base)]
    for move in moves:
        after: list[_Here] = []
        for place in places:
            ends = _destinations(move, _where(place))
            after += ends if len(ends) == 1 else [*ends, None]
        places = _settled([], after, False)
    # 子のシェルは、前の名前が移った先を指すときだけ、その名前で呼ぶ（/proc/self/cwd はいつも指す）
    if isinstance(base, _Called):
        kept = [to for to in map(_where, places) if to and _destinations(base.name, to) == [to]]
        places += [_Called(to, base.name) for to in kept]
    return places


def _scripts(name: str, args: list[str], inputs: list[str]) -> list[str]:
    """``name args`` がシェルの文として動かすもの（``sh -c``・``eval``・入力・alias の値）。"""
    if name == "eval":
        return [" ".join(args)] if args else []
    if name == "alias":
        return [arg.partition("=")[2] for arg in args if "=" in arg]
    if name not in _SHELLS:
        return []
    scripts, reads = _shell_scripts(args)
    # The shell uses its last input, but every one is read so that none is missed
    return scripts + inputs if reads else scripts


def reads_input(name: str, args: list[str]) -> bool:
    """``name args`` が、標準入力をシェルの文として読むシェルか。"""
    return name in _SHELLS and _shell_scripts(args)[1]


def _shell_scripts(args: list[str]) -> tuple[list[str], bool]:
    """シェルの引数が動かす文（``-c`` の値）と、シェルが入力を文として読むか。"""
    scripts: list[str] = []
    command = inline = from_stdin = False
    i = 0
    while i < len(args):
        word = args[i]
        if word in ("-", "--"):
            i += 1
            break
        option, eq, value = word.partition("=")
        if option in _SHELL_SCRIPT_OPTIONS:
            scripts.append(value if eq else (args[i + 1] if i + 1 < len(args) else ""))
            inline = inline or option == "--command"
            i += 1 if eq else 2
        elif word in _SHELL_VALUE_OPTIONS:
            i += 2
        elif word[:1] in "-+" and len(word) > 1:
            if word[0] == "-" and not word.startswith("--"):
                command = command or "c" in word
                from_stdin = from_stdin or "s" in word
            i += 1
        else:
            break
    rest = args[i:]
    # -c なら最初の引数が文。どちらもなければ、引数のファイルか入力を文として読む
    if command and not inline and rest:
        scripts.append(rest[0])
    return scripts, not command and not inline and (from_stdin or not rest)


def _find_actions(args: list[str]) -> list[tuple[str, list[str]]]:
    """find の -exec などの動作と、それが動かすコマンドの語。"""
    return exec_actions(_find_parts(args).expression)


def _find_reaches_state(
    args: list[str],
    base: _Place,
    workspace: Path,
    exec_changes: Callable[[list[str]], bool] | None = None,
) -> Path | None:
    """find の動作が、起点の下にある状態ディレクトリ（とその中）に届き得るなら、その場所。"""
    # exec_changes を渡すと、削除でなく -exec でそれが真になるコマンドだけを見る
    parts = _find_parts(args)
    expression = FindExpression(
        parts.expression,
        exec_changes or _may_run_deleter,
        follow=parts.follow,
        depth=parts.depth,
        deleting=exec_changes is None,
    )
    if not expression.acts:
        return None
    states = _state_dirs(workspace)
    walked: set[tuple[Path, Path, bool, str]] = set()
    for raw in parts.roots or ["."]:
        # 行き先の読めない起点は、場所の分からない . と同じに読む。リンクを通る起点は、
        # find が出すパスの頭が読み替えた形と違うので、パスの型は照らさない
        reads = _as_read(raw, base)
        exact = _shown_as_written(raw) and reads == [(raw, base)]
        for seen, place in [(".", None)] if reads is None else reads:
            for state in states:
                for written, root in _find_roots(seen, place, state):
                    if state != root and state.is_relative_to(root):
                        # Start points that the expression cannot tell apart get one walk
                        walk = (root, state, exact, expression.start_seen(written))
                        if walk in walked:
                            continue
                        walked.add(walk)
                        hit = expression.first_changed(written, root, state, exact=exact)
                        if hit is not None:
                            return hit
    return None


def _find_roots(raw: str, base: _Place, state: Path) -> list[tuple[str, Path]]:
    """find の起点の書き方と絶対パス。場所の分からない相対なら、``state`` に届く最も近い置き方。"""
    if base is None and not _absolute(raw):
        # A glob is placed by each path the shell may expand it to, so work/.? is work/.. as well
        near: list[tuple[str, Path]] = []
        for one in _glob_forms(raw):
            above = _nearest_above(PurePath(os.path.normpath(one)).parts, state)
            if above is not None and (one, above) not in near:
                near.append((one, above))
        return near
    here = Path("/") if base is None else base
    roots: list[tuple[str, Path]] = []
    for written in _written_roots(raw, here):
        target = _target(written, here)
        if target is not None:
            roots.append((written, target if _remote(target, base) else target.resolve()))
    return roots


def _nearest_above(parts: tuple[str, ...], state: Path) -> Path | None:
    """場所の分からない相対の起点 ``parts`` を、``state`` に届く最も近い所に置いた絶対パス。"""
    if ".." in parts:
        return state.parent
    for above in state.parents:
        tail = above.parts[len(above.parts) - len(parts) :] if parts else ()
        if len(tail) == len(parts) and all(map(_may_name, parts, tail)):
            return above
    return None


def _state_dirs(workspace: Path) -> list[Path]:
    """作業ディレクトリの ``.satsuma`` と ``~/.satsuma``（あるものだけ。リンクなら指す先も）。"""
    home = _config_home()
    places = [workspace / AGENT_DIRNAME]
    if not _within(workspace, home):
        places.append(home)
    found: list[Path] = []
    for place in places:
        for path in (place, place.resolve()):
            if os.path.lexists(path) and path not in found:
                found.append(path)
    return found


def _written_roots(raw: str, base: Path) -> list[str]:
    """シェルが展開した後の起点の書き方（find が出すパスの頭になる）。"""
    written = os.path.expanduser(raw.replace("${HOME}", "~").replace("$HOME", "~"))
    # 探すのは OS が読む形で（Windows は Git Bash の形を写す）。別の共有には触れない
    if any(c in written for c in _GLOB_CHARS) and not _remote(host_path(written), base):
        matches = _shell_matches(written, base)
        if matches:
            return matches
    return [written]


def _shown_as_written(raw: str) -> bool:
    """find が出すパスの頭が、起点の書き方 ``raw`` から決まるか。"""
    changed = "~" in raw or "$HOME" in raw or "${HOME}" in raw or bool(_GLOB_CHARS & set(raw))
    return expands_like_shell() or not changed


def _forbidden(target: Path, workspace: Path, *, allow_workspace: bool = False) -> str | None:
    if any(target == root or target.parent == root for root in _roots(target)):
        return (
            f"{PROHIBITED_DELETION_PREFIX} cannot delete a path directly under the filesystem "
            f"root ({target})"
        )
    if (target == workspace and not allow_workspace) or (
        target != workspace and workspace.is_relative_to(target)
    ):
        return (
            f"{PROHIBITED_DELETION_PREFIX} cannot delete the working directory itself or a "
            f"directory above it ({target})"
        )
    if _in_agent_state(target, workspace):
        return _state_reason(target)
    if _needs_privilege(target, workspace):
        if effective_uid() is None:
            return (
                f"{PROHIBITED_DELETION_PREFIX} cannot delete a Windows system location or one "
                f"that needs administrator rights ({target})"
            )
        return f"{PROHIBITED_DELETION_PREFIX} cannot delete a location that needs sudo ({target})"
    return None


def _roots(target: Path) -> set[Path]:
    """削除を断る根（ファイルシステムの根と、シェルが ``/`` と読む場所）。"""
    # Windows の Git Bash は Git の入れ先を / と読むので、rm -rf / はそこを消す
    return {Path(target.anchor or "/"), *_shell_roots()}


def _shell_roots() -> list[Path]:
    """シェルが ``/`` と読む場所（リンクなら指す先も。無ければ空）。"""
    shell = shell_root()
    return [] if shell is None else [Path(shell), _real(shell)]


def _real(path: str) -> Path:
    """``path`` のリンクを辿った先（入れ先がジャンクションの Git でも、対象と同じ形で比べる）。"""
    # 覚えずに毎回辿る（動いている間にリンクの先が替わっても、対象と同じ先で比べる）
    try:
        return Path(path).resolve()
    except (OSError, ValueError):
        return Path(path)


def _state_reason(target: Path) -> str:
    return (
        f"{PROHIBITED_DELETION_PREFIX} cannot delete the agent's state directory "
        f"({AGENT_DIRNAME}/): {target}"
    )


def _in_agent_state(target: Path, workspace: Path) -> bool:
    """作業ディレクトリの ``.satsuma`` か ``~/.satsuma``（とその中身）か。"""
    if target.is_relative_to(workspace) and in_state_dir(target.relative_to(workspace), workspace):
        return True
    home = _config_home()
    if _within(workspace, home):
        return False
    if _within(target, home):
        return True
    # 置き場所の名前を別の書き方（``~/.SATSUMA`` など）で書いても、同じ場所として守る
    parent = home.parent
    if not home.name or target == parent or not target.is_relative_to(parent):
        return False
    return names_component(Path(target.relative_to(parent).parts[0]), home.name, parent)


def _config_home() -> Path:
    """ユーザー設定の置き場所（親だけ実体をたどった絶対パス）。"""
    home = default_config_home().expanduser()
    return home.parent.resolve() / home.name if home.name else home.resolve()


def _within(path: Path, home: Path) -> bool:
    """``path`` が ``home`` そのものかその中か（``home`` がリンクなら指す先でも見る）。"""
    if path == home or path.is_relative_to(home):
        return True
    if foreign_share(path, home):
        return False
    top = Path(path.anchor)
    return home.is_symlink() and inside_entry(path.relative_to(top), home, top)


def _needs_privilege(target: Path, workspace: Path) -> bool:
    """現在のユーザーでは消せない（削除に root 権限が要る）か。"""
    # 別の共有には触れない（触れると接続する）。消せるかは OS が決める
    if foreign_share(target, workspace):
        return False
    try:
        info = target.lstat()
        parent = target.parent.stat()
    except (OSError, ValueError):
        return False
    if not os.access(target.parent, os.W_OK | os.X_OK):
        return True
    uid = effective_uid()
    if uid is None:
        # Windows は ACL で決まる（OS が断る）。システムの置き場所の下は、管理者でも消させない
        return any(target.is_relative_to(Path(d)) for d in windows_system_dirs())
    return bool(parent.st_mode & stat.S_ISVTX) and uid not in (info.st_uid, parent.st_uid)


def _target(path: str, base: Path) -> Path | None:
    """削除対象の絶対パス。"""
    if not path:
        return None
    path = host_path(path)
    try:
        expanded = os.path.expanduser(path.replace("${HOME}", "~").replace("$HOME", "~"))
        if "$" in expanded:
            return None
        if "\x00" in expanded:
            return None
        if foreign_share(expanded, base):
            # 別の共有は解決しない（触れると接続する）。書かれた形のまま判定する
            return Path(os.path.normpath(expanded))
        joined = Path(
            os.path.normpath(Path(expanded) if os.path.isabs(expanded) else base / expanded)
        )
        if joined.name in ("", ".", ".."):
            return joined.resolve()
        return joined.parent.resolve() / joined.name
    except ValueError:
        return None


def _expand(raw: str, base: Path, *, missing: bool = False) -> list[Path]:
    """シェルが ``raw`` を読んで指しうる対象（グロブなら合う名前と、書いたままの名前）。"""
    # The name as written counts when it is there, and for a write (missing) when it is not yet
    matches = _glob_targets(raw, base)
    if matches:
        return matches + _as_written(raw, base, matches, missing=missing)
    target = _target(host_path(raw), base)
    return [] if target is None else [target]


def _glob_targets(raw: str, base: Path) -> list[Path]:
    """グロブ ``raw`` をシェルが展開しうる対象（グロブでないか、別の共有なら空）。"""
    if not any(c in raw for c in _GLOB_CHARS) or foreign_share(host_path(raw), base):
        return []
    matches = _shell_matches(os.path.expanduser(raw), base)
    return [t for m in matches if (t := _target(m, base)) is not None]


def _as_written(raw: str, base: Path, matches: list[Path], *, missing: bool = False) -> list[Path]:
    """グロブ ``raw`` を引用していれば指す、書いたままの名前（``matches`` に無いとき）。"""
    # The checks do not see quotes, and a quoted glob names the path as written.
    # A name that is not there counts only for a write, which may make it (missing)
    target = _target(host_path(raw), base)
    if target is None or target in matches or not (missing or os.path.lexists(target)):
        return []
    return [target]


def _unwrap(
    words: list[str], *, moves: list[str] | None = None, fold: bool = True
) -> tuple[bool, str, list[str]]:
    """``FOO=1`` / ``sudo -u x`` / ``command`` などを剥がし、(特権付きか, 名前, 引数) を返す。"""
    # moves を渡すと、包みのオプションも正しく飛ばし、env -C の移り先をそこへ足す
    # fold を外すと名前の大小を畳まない（読み取りだけの判定と永続の許可は名前を広げない）
    privileged = False
    wrappers = extra_wrappers()
    i = 0
    while i < len(words):
        word = words[i]
        name = command_name(word) if fold else written_name(word)
        if _ASSIGNMENT.match(word):
            i += 1
        elif name in _PRIVILEGE_COMMANDS:
            privileged = True
            i += 1
            while i < len(words) and words[i].startswith("-"):
                word = words[i]
                if word == "--":
                    i += 1
                    break
                if _privilege_edits(word):
                    return True, "sudoedit", words[i + 1 :]
                i += _option_width(word, _PRIVILEGE_VALUE_SHORT, _PRIVILEGE_VALUE_LONG)
        elif moves is not None and (name in _WRAPPER_OPTIONS or name in wrappers):
            words, i = _skip_wrapper(name, words, i + 1, moves)
        elif name in _WRAPPERS:
            i += 1
        else:
            return privileged, name, words[i + 1 :]
    return privileged, "", []


def command_name(word: str) -> str:
    """コマンドの語のプログラム名（パスの最後。${…} の中の / では切らない。大小は畳む）。"""
    # macOS などの大小を区別しないファイルシステムでは、RM も SH も同じプログラムを動かす
    # Windows は \ でも切り、.exe などを外す（RM.exe も rm）
    separators = name_separators()
    depth = cut = 0
    i = 0
    while i < len(word):
        if word.startswith("${", i):
            depth += 1
            i += 1
        elif word[i] == "}" and depth:
            depth -= 1
        elif word[i] in separators and not depth:
            cut = i + 1
        i += 1
    return program_name(word[cut:].casefold())


class UnknownProgram(command_words.CommandTooComplex):
    """書いた名前と違うプログラムが動きうるので、守りが読めないコマンド。"""


ARCH_PICKS_PROGRAM = (
    "arch with no architecture option runs the program that ARCHPREFERENCE or an archSettings "
    "file names, which may not be the one written"
)


def arch_picks_program(words: list[str], i: int = 0) -> bool:
    """arch のオプションに機種が無く、動かすプログラムを ARCHPREFERENCE か設定が選びうるか。"""
    while i < len(words) and words[i].startswith("-") and words[i] not in ("-", "--"):
        option = words[i][1:] if words[i].startswith("--") else words[i]
        name, attached, _ = option.partition("=")
        # arch takes "=" only after an option with a value, and runs nothing for any other
        if name not in _ARCH_OTHER_OPTIONS or (attached and name not in _ARCH_VALUE_OPTIONS):
            return False
        i += 2 if name in _ARCH_VALUE_OPTIONS and not attached else 1
    return True


def arch_command_start(words: list[str], i: int = 0) -> int:
    """arch のオプション（``--d`` は ``-d``）を ``i`` から飛ばした、動かすコマンドの位置。"""
    while i < len(words) and words[i].startswith("-") and words[i] not in ("-", "--"):
        option = words[i][1:] if words[i].startswith("--") else words[i]
        i += 2 if option in _ARCH_VALUE_OPTIONS else 1
    return i


def arch_sets_variable(words: list[str], i: int = 0) -> bool:
    """arch のオプションに、動かすコマンドへ環境変数を渡す ``-e`` があるか。"""
    while i < len(words) and words[i].startswith("-") and words[i] not in ("-", "--"):
        option = words[i][1:] if words[i].startswith("--") else words[i]
        if option.partition("=")[0] == "-e":
            return True
        i += 2 if option in _ARCH_VALUE_OPTIONS else 1
    return False


def _skip_wrapper(name: str, words: list[str], i: int, moves: list[str]) -> tuple[list[str], int]:
    """包み ``name`` のオプション（timeout は時間も）を飛ばした語の並びと、中のコマンドの位置。"""
    # この OS でだけの包み（winpty）のオプションは値を取らない
    short, long = _WRAPPER_OPTIONS.get(name, ("", frozenset()))
    if (
        name == "arch"
        and arch_picks_program(words, i)
        and arch_command_start(words, i) < len(words)
    ):
        raise UnknownProgram(f"{ARCH_PICKS_PROGRAM}; add an architecture option such as -arm64")
    while i < len(words) and words[i].startswith("-") and (words[i] != "-" or name == "env"):
        word = words[i]
        if word == "--":
            i += 1
            break
        if name == "arch":
            i = arch_command_start(words, i)
            continue
        if name == "command" and not word.startswith("--") and {"v", "V"} & set(word[1:]):
            # command -v と -V は名前を調べるだけで、何も動かさない
            return words, len(words)
        if name == "env":
            # -S は値を語に分けて env の引数として読み直す。-C は作業場所を移す
            split = _option_value(word, words, i, "S", "--split-string", (short, long))
            if split is not None:
                words = [*words[:i], *_env_split(split[0]), *words[split[1] :]]
                continue
            move = _option_value(word, words, i, "C", "--chdir", (short, long))
            if move is not None:
                moves.append(move[0])
        i += _option_width(word, short, long)
    if name == "timeout" and i < len(words):
        i += 1
    return words, i


def _env_split(text: str) -> list[str]:
    """``env -S`` の値を env と同じに語へ分ける（``;``・括弧・ブレースは語のまま）。"""
    found: list[str] = []
    word: list[str] = []
    started = False
    quote = ""

    def end_word() -> None:
        nonlocal started
        if started:
            found.append("".join(word))
        word.clear()
        started = False

    i = 0
    while i < len(text):
        c, nxt = text[i], text[i + 1 : i + 2]
        i += 1
        if quote == "'":
            # 一重引用の中で解くのは \' と \\ だけ
            if c == "\\" and nxt in ("'", "\\"):
                word.append(nxt)
                i += 1
            elif c == "'":
                quote = ""
            else:
                word.append(c)
        elif c == "\\" and nxt == "c":
            break
        elif c == "\\" and nxt == "_" and not quote:
            end_word()
            i += 1
        elif c == "\\" and nxt:
            word.append(_ENV_ESCAPES.get(nxt, nxt))
            started = True
            i += 1
        elif c == '"' or (c == "'" and not quote):
            quote = "" if quote else c
            started = True
        elif c in " \t\n" and not quote:
            end_word()
        elif c == "#" and not quote and not started:
            break
        else:
            word.append(c)
            started = True
    end_word()
    return found


def _option_value(
    word: str,
    words: list[str],
    i: int,
    letter: str,
    long: str,
    values: tuple[str, frozenset[str]],
) -> tuple[str, int] | None:
    """``word`` が字 ``letter``（長い形 ``long``）のオプションなら、その値と次の語の位置。"""
    if word.startswith("--"):
        name, eq, value = word.partition("=")
        if _long_option(name, values[1]) != long:
            return None
        if eq:
            return value, i + 1
        return (words[i + 1], i + 2) if i + 1 < len(words) else ("", i + 1)
    at = next((n for n, ch in enumerate(word[1:], start=1) if ch in values[0]), None)
    if at is None or word[at] != letter:
        return None
    if at < len(word) - 1:
        return word[at + 1 :], i + 1
    return (words[i + 1], i + 2) if i + 1 < len(words) else ("", i + 1)


def _option_width(word: str, short: frozenset[str] | str, long: frozenset[str]) -> int:
    """オプション 1 つが占める語の数（値を次の語で取るなら 2）。"""
    if word.startswith("--"):
        return 1 if "=" in word or _long_option(word, long) is None else 2
    for at, ch in enumerate(word[1:], start=1):
        if ch in short:
            return 2 if at == len(word) - 1 else 1
    return 1


def _long_option(name: str, long: frozenset[str]) -> str | None:
    """値を取る長いオプションのうち ``name`` が指すもの（一意な前方一致の省略形も）。"""
    # 値を取らないオプションとも重なる省略形は、コマンド自身が曖昧として断る
    if name in long:
        return name
    found = [option for option in long if option.startswith(name) and len(name) > 2]
    return found[0] if len(found) == 1 else None


def _privilege_edits(word: str) -> bool:
    """sudo の ``-e`` / ``--edit``（束ねた形も。値を取る文字より後ろは値なので見ない）。"""
    if word.startswith("--"):
        return word == "--edit"
    for ch in word[1:]:
        if ch == "e":
            return True
        if ch in _PRIVILEGE_VALUE_SHORT:
            return False
    return False


def _deletion_targets(name: str, args: list[str]) -> list[str] | None:
    """削除コマンドなら対象パスの一覧、削除コマンドでなければ ``None``。"""
    if name in _DELETE_COMMANDS:
        paths: list[str] = []
        after_dashdash = False
        for tok in args:
            if after_dashdash or not tok.startswith("-") or tok == "-":
                paths.append(tok)
            elif tok == "--":
                after_dashdash = True
        return paths
    if name == "find" and ("-delete" in args or _exec_deletes(args)):
        return _find_parts(args).roots or ["."]
    return None


def _exec_deletes(args: list[str]) -> bool:
    """``find … -exec rm …`` か（``-execdir``・``-ok``・``-okdir`` と、包みの語を挟んでも）。"""
    return any(_may_run_deleter(words) for _, words in _find_actions(args))


def _runs_deleter(words: list[str]) -> bool:
    """find の動作のコマンドが、書いた名前のとおり rm などを動かすか。"""
    try:
        return _unwrap(words, moves=[])[1] in _DELETE_COMMANDS
    except UnknownProgram:
        # the callers read the find actions themselves and refuse that arch there
        return False


def _may_run_deleter(words: list[str], globs: _GlobReadings | None = None) -> bool:
    """find の動作のコマンドが rm などを動かしうるか（グロブの名前は展開されうる名前で読む）。"""
    globs = _GlobReadings() if globs is None else globs
    try:
        _, name, args = _unwrap(words, moves=[])
    except UnknownProgram:
        return False
    if name in _DELETE_COMMANDS:
        return True
    return any(_may_run_deleter([known, *args], globs) for known in globs.names(name))


def _find_parts(args: list[str]) -> _FindParts:
    """find の引数を、起点の前のオプション（-L・-d・-f など）・起点・式に分ける。"""
    follow = depth = False
    roots: list[str] = []
    i = 0
    while i < len(args):
        word = args[i]
        if word == "--":
            i += 1
            break
        if word == "-D" or (word.startswith("-O") and word[2:].isdigit()):
            i += 2 if word == "-D" else 1
            continue
        flags, f, path = word[1:].partition("f")
        if not word.startswith("-") or not flags + f or not set(flags) <= _FIND_FLAGS:
            break
        if f and word in _FIND_F_PRIMARIES:
            break
        for ch in flags:
            follow = ch == "L" if ch in "HLP" else follow
            depth = depth or ch == "d"
        i += 1
        if f:
            if not path and i < len(args):
                path, i = args[i], i + 1
            roots.append(path)
    while i < len(args) and not args[i].startswith("-") and args[i] not in ("(", "!", ")", ","):
        roots.append(args[i])
        i += 1
    return _FindParts(follow, depth, roots, args[i:])


def _cd(operands: list[str], here: _Place, cdpath: bool) -> list[_Place]:
    """cd の行き先の候補（bash 3.2 は最初の引数へ移る）。決められなければ [None]。"""
    # ほかのコマンドと同じに、リンクの先から辿る読み方（cd -P と set -P の動き）。シェルが名前の
    # 上で .. を畳んで移る行き先は、_called_ends が返す
    if not operands:
        return [Path(os.path.expanduser("~")).resolve()]
    raw = operands[0]
    if not raw:
        return [here]
    return [None] if _unwritten(raw, cdpath) else _destinations(raw, here)


def _unwritten(raw: str, cdpath: bool) -> bool:
    """cd の行き先がコマンドに書かれていないか。"""
    # cd - は前の場所へ戻る。CDPATH は / ./ ../ で始まらない相対の行き先を先に探す
    beside = raw.startswith(("/", "./", "../", "~")) or raw in (".", "..")
    return raw == "-" or (cdpath and not (beside or windows_anchored(raw)))


def _called_ends(operands: list[str], here: _Here, cdpath: bool) -> list[_Here]:
    """cd が、今の場所の名前に行き先を継ぎ ``..`` を名前の上で畳んで移る行き先。"""
    # リンクを通って来た場所では、リンクの先の親でなく、通って来た名前の上へ戻る
    raw = operands[0] if operands else "~"
    if not raw:
        return [here]
    if _unwritten(raw, cdpath):
        return []
    word = raw.replace("${HOME}", "~").replace("$HOME", "~")
    if word.startswith("~"):
        word = os.path.expanduser(word)
    names = shell_cd_names(word, names=_names(here), roots=_root_names(), temp=shell_temp())
    place = _where(here)
    return [_called(end, name) for name in names for end in _destinations(name, place)]


def _names(here: _Here) -> list[str]:
    """シェルが ``here`` を呼び得る名前（決められない場所なら空）。"""
    if here is None:
        return []
    if isinstance(here, _Called):
        return [here.name]
    return shell_names(str(here), roots=_root_names(), temp=shell_temp())


def _called(place: _Place, name: str) -> _Here:
    """``name`` と呼ばれて着いた ``place``。その場所から読める名前なら、場所だけを返す。"""
    if place is None or any(PurePath(name) == PurePath(known) for known in _names(place)):
        return place
    return _Called(place, name)


def _root_names() -> list[str]:
    return [str(root) for root in _shell_roots()]


def _destination(raw: str, here: _Place) -> _Place:
    """移り先の絶対パス。分からない場所からの相対・変数・決まらないグロブなら None。"""
    # 読み方ごとの行き先が 1 つにそろわなければ、決められない
    ends = _destinations(raw, here)
    return ends[0] if len(ends) == 1 else None


def _destinations(raw: str, here: _Place) -> list[_Place]:
    """シェルの読み方ごとの移り先（読み方の順。重なりは除く）。読めなければ [None]。"""
    reads = _as_read(raw, here)
    if reads is None:
        return [None]
    return list(dict.fromkeys(end for text, place in reads for end in _ends(text, place)))


def _ends(raw: str, here: _Place) -> list[_Place]:
    """シェルの読み方の 1 つ（書き方, 場所）が指す移り先の候補。"""
    if here is None and not _absolute(raw):
        return [None]
    base = Path("/") if here is None else here
    found = _glob_targets(raw, base)
    if not found:
        return [_end(raw, base, here)]
    ends: list[_Place] = [_end(str(found[0]), base, here)]
    if len(found) > 1:
        # A shell that reads the glob as written may match one folder alone and move there
        alone = _written_matches(raw, base)
        ends = [None, _end(str(alone[0]), base, here)] if len(alone) == 1 else [None]
    if _as_written(raw, base, found):
        ends.append(_end(raw, base, here))
    return ends


def _end(raw: str, base: Path, here: _Place) -> _Place:
    """``base`` から読んだ ``raw`` が指す移り先（読めなければ None）。"""
    target = _target(raw, base)
    # 別の共有へ移った先は、触れずに済むよう、決められない場所として読む
    if target is None or _remote(target, here):
        return None
    try:
        return target.resolve()
    except ValueError:
        return None


def _written_matches(raw: str, base: Path) -> list[Path]:
    """グロブ ``raw`` を書かれたとおりに読んで合う対象（広げた読みは足さない）。"""
    try:
        found = glob.glob(host_path(written_glob(os.path.expanduser(raw))), root_dir=base)
    except ValueError:
        return []
    return [target for one in found if (target := _target(one, base)) is not None]
