"""削除の絶対禁止。"""

from __future__ import annotations

import glob
import os
import re
import stat
from collections.abc import Callable, Generator, Iterator
from pathlib import Path
from typing import NamedTuple

from satsumaestro.security import command_words
from satsumaestro.security.find_expr import FindExpression, action_end
from satsumaestro.util.paths import (
    AGENT_DIRNAME,
    default_config_home,
    in_state_dir,
    inside_entry,
    names_component,
)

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
_ENV_ESCAPES = {"f": "\f", "n": "\n", "r": "\r", "t": "\t", "v": "\v", "_": " "}
# 削除の判定で剥がす包みと、値を次の語で取るオプション（短い形の字・長い形）
_WRAPPER_OPTIONS: dict[str, tuple[str, frozenset[str]]] = {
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
_ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\+?=")
# 起点の前に置ける find のオプション（GNU と BSD）と、-f で始まる式の語
_FIND_FLAGS = frozenset("EHLPXdsx")
_FIND_EXEC = frozenset({"-exec", "-execdir", "-ok", "-okdir"})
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


class _Deletion(NamedTuple):
    privileged: bool
    name: str
    args: list[str]
    base: Path
    targets: list[Path]
    unplaced: str = ""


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
            return (
                f"{PROHIBITED_DELETION_PREFIX} cannot tell which path {found.unplaced!r} names: "
                "-execdir and -okdir run the command in the directory of each file found"
            )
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
    return None if segments is None else [_unwrap(words) for words in segments]


def deletes(name: str, args: list[str]) -> bool:
    """単純コマンド ``name args`` がファイルを消すか（``rm`` / ``find -delete`` など）。"""
    return _deletion_targets(name, args) is not None


def _deletions(command: str, workspace: Path) -> Iterator[_Deletion]:
    """削除コマンドごとに、特権付きか・名前・引数・基準の場所・対象の絶対パスを返す。"""
    for privileged, name, args, base in _located_commands(command, workspace):
        paths = _deletion_targets(name, args)
        if paths is not None:
            targets = [t for raw in paths for t in _expand(raw, base)]
            yield _Deletion(privileged, name, args, base, targets)
        if name == "find":
            yield from _exec_deletions(args, base, privileged)


def _exec_deletions(args: list[str], base: Path, privileged: bool) -> Iterator[_Deletion]:
    """find の -exec などが動かす rm の、``{}`` を含まずに書いた対象。"""
    for action, words in _find_actions(args):
        moves: list[str] = []
        inner_privileged, name, inner = _unwrap(words, moves=moves)
        paths = _deletion_targets(name, inner) if name in _DELETE_COMMANDS else None
        if paths is None:
            continue
        written = [raw for raw in paths if "{}" not in raw]
        here = base
        for move in moves:
            here = _cd([move], here)
        if action in ("-execdir", "-okdir"):
            # 相対のパスは見つけたファイルのディレクトリから読まれる。上へ辿るものは行き先を決めない
            climbing = next((raw for raw in written if _climbs(raw)), "")
            if climbing:
                yield _Deletion(privileged, name, inner, here, [], unplaced=climbing)
                continue
        targets = [t for raw in written for t in _expand(raw, here)]
        yield _Deletion(privileged or inner_privileged, name, inner, here, targets)


def _climbs(raw: str) -> bool:
    return not raw.startswith(("/", "~", "$")) and ".." in Path(raw).parts


_Located = Generator[tuple[bool, str, list[str], Path], None, list[Path]]


def _located_commands(command: str, workspace: Path) -> _Located:
    """単純コマンドごとの (特権付きか, 名前, 引数, 基準の場所)。"""
    return (yield from _located_script(command, [workspace], 0, False, None))


def _located_script(
    script: str,
    starts: list[Path],
    depth: int,
    privileged: bool,
    functions: command_words.Functions | None,
) -> _Located:
    """文の中の単純コマンド。読み終えた場所の候補を返す。"""
    tokens = command_words.tokenize(script, complete_lines=True)
    if tokens is None:
        return starts
    return (yield from _located_tokens(tokens, starts, depth, privileged, functions))


def _located_tokens(
    tokens: list[command_words.Token],
    starts: list[Path],
    depth: int,
    privileged: bool,
    functions: command_words.Functions | None,
) -> _Located:
    """字句の並びの :func:`_located_script`。"""
    # cd・env -C・eval の中の cd・呼んだ関数の中の cd をたどる。( … ) と置き換えの中の cd は
    # 外へ効かせない。動かないかもしれない移動の後は、前の場所も候補に残し、どの候補でも調べる
    # sh -c や find -exec・呼んだ関数の本体が動かすコマンドも、その後に続けて返す
    places: dict[command_words.Scope | None, list[Path]] = {None: starts}
    for found in command_words.commands(tokens, functions=functions):
        heres = _place(places, found.scope)
        moves: list[str] = []
        inner_privileged, name, args = _unwrap(found.words, moves=moves)
        # 呼んだ関数の本体は、呼んだ所のシェルで動く（同じ名前の組み込みは動かない）
        body = found.functions.called(found.words)
        own, own_args = _in_shell(found.words) if body is None else ("", [])
        if own == "cd":
            places[found.scope] = _cd_places(own_args, heres, found.conditional)
            continue
        bases = list(dict.fromkeys(_moved(here, moves) for here in heres))
        ends = yield from _with_inner(
            privileged or inner_privileged, name, args, bases, found.inputs, depth, found.functions
        )
        if body is not None:
            _deeper(depth)
            ends = yield from _located_tokens(body, heres, depth + 1, privileged, found.functions)
        # 関数は定義が動いていないかもしれないので、呼ぶ前の場所も残す
        if own == "eval" or body is not None:
            places[found.scope] = _settled(heres, ends, found.conditional or body is not None)
    return places[None]


def _settled(before: list[Path], after: list[Path], conditional: bool) -> list[Path]:
    """動いた後の場所の候補。動かないかもしれなければ、前の場所も残す。"""
    places = list(dict.fromkeys([*before, *after] if conditional else after))
    if len(places) > _MAX_PLACES:
        raise command_words.CommandTooComplex(f"the shell may be in more than {_MAX_PLACES} places")
    return places


def _cd_places(args: list[str], heres: list[Path], conditional: bool) -> list[Path]:
    """cd の後の場所の候補。行き先が今ディレクトリでなければ、失敗して残る場所も含める。"""
    after: list[Path] = []
    for here in heres:
        to = _cd(args, here)
        after += [to] if to.is_dir() else [here, to]
    return _settled(heres, after, conditional)


def _deeper(depth: int) -> None:
    if depth >= command_words.MAX_DEPTH:
        limit = command_words.MAX_DEPTH
        raise command_words.CommandTooComplex(f"commands are nested more than {limit} deep")


def _place(
    places: dict[command_words.Scope | None, list[Path]], scope: command_words.Scope | None
) -> list[Path]:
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
    bases: list[Path],
    inputs: list[str],
    depth: int,
    functions: command_words.Functions | None = None,
) -> _Located:
    """コマンドと、それが動かすコマンド。文を読んだなら、その文を読み終えた場所の候補を返す。"""
    for base in bases:
        yield privileged, name, args, base
    scripts = _scripts(name, args, inputs)
    actions = _exec_commands(args) if name == "find" else []
    if scripts or actions:
        _deeper(depth)
    end = bases
    for script in scripts:
        end = yield from _located_script(script, bases, depth + 1, privileged, functions)
    for words in actions:
        moves: list[str] = []
        inner_privileged, inner, inner_args = _unwrap(words, moves=moves)
        inner_bases = list(dict.fromkeys(_moved(base, moves) for base in bases))
        yield from _with_inner(
            privileged or inner_privileged, inner, inner_args, inner_bases, [], depth + 1
        )
    return end


def _moved(base: Path, moves: list[str]) -> Path:
    for move in moves:
        base = _cd([move], base)
    return base


def _scripts(name: str, args: list[str], inputs: list[str]) -> list[str]:
    """``name args`` がシェルの文として動かすもの（``sh -c``・``eval``・シェルへ渡す入力）。"""
    if name == "eval":
        return [" ".join(args)] if args else []
    if name not in _SHELLS:
        return []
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
    # シェルが使うのは最後の入力だが、どれを使っても見落とさないよう全部を読む
    if command and not inline and rest:
        scripts.append(rest[0])
    elif not command and not inline and (from_stdin or not rest):
        scripts.extend(inputs)
    return scripts


def _exec_commands(args: list[str]) -> list[list[str]]:
    """find の -exec・-execdir・-ok・-okdir が動かすコマンドの語。"""
    return [words for _, words in _find_actions(args)]


def _find_actions(args: list[str]) -> Iterator[tuple[str, list[str]]]:
    """find の -exec などの動作と、それが動かすコマンドの語。"""
    # 動作の引数の中の -exec は、次の動作として読まない
    i = 0
    while i < len(args):
        if args[i] in _FIND_EXEC:
            end = action_end(args, i + 1)
            yield args[i], args[i + 1 : end]
            i = end
        i += 1


def _find_reaches_state(
    args: list[str],
    base: Path,
    workspace: Path,
    exec_changes: Callable[[list[str]], bool] | None = None,
) -> Path | None:
    """find の動作が、起点の下にある状態ディレクトリ（とその中）に届き得るなら、その場所。"""
    # exec_changes を渡すと、削除でなく -exec でそれが真になるコマンドだけを見る
    parts = _find_parts(args)
    expression = FindExpression(
        parts.expression,
        exec_changes or _runs_deleter,
        follow=parts.follow,
        depth=parts.depth,
        deleting=exec_changes is None,
    )
    if not expression.acts:
        return None
    states = _state_dirs(workspace)
    for raw in parts.roots or ["."]:
        for written in _written_roots(raw, base):
            target = _target(written, base)
            if target is None:
                continue
            root = target.resolve()
            for state in states:
                if state != root and state.is_relative_to(root):
                    hit = expression.first_changed(written, root, state)
                    if hit is not None:
                        return hit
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
    if any(c in written for c in _GLOB_CHARS):
        try:
            matches = sorted(glob.glob(written, root_dir=base))
        except ValueError:
            matches = []
        if matches:
            return matches
    return [written]


def _forbidden(target: Path, workspace: Path, *, allow_workspace: bool = False) -> str | None:
    root = Path(target.anchor or "/")
    if target == root or target.parent == root:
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
    if _needs_privilege(target):
        return f"{PROHIBITED_DELETION_PREFIX} cannot delete a location that needs sudo ({target})"
    return None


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
    top = Path(path.anchor)
    return home.is_symlink() and inside_entry(path.relative_to(top), home, top)


def _needs_privilege(target: Path) -> bool:
    """現在のユーザーでは消せない（削除に root 権限が要る）か。"""
    try:
        info = target.lstat()
        parent = target.parent.stat()
    except (OSError, ValueError):
        return False
    if not os.access(target.parent, os.W_OK | os.X_OK):
        return True
    uid = os.geteuid()
    return bool(parent.st_mode & stat.S_ISVTX) and uid not in (info.st_uid, parent.st_uid)


def _target(path: str, base: Path) -> Path | None:
    """削除対象の絶対パス。"""
    if not path:
        return None
    try:
        expanded = os.path.expanduser(path.replace("${HOME}", "~").replace("$HOME", "~"))
        if "$" in expanded:
            return None
        if "\x00" in expanded:
            return None
        joined = Path(
            os.path.normpath(Path(expanded) if os.path.isabs(expanded) else base / expanded)
        )
        if joined.name in ("", ".", ".."):
            return joined.resolve()
        return joined.parent.resolve() / joined.name
    except ValueError:
        return None


def _expand(raw: str, base: Path) -> list[Path]:
    if any(c in raw for c in _GLOB_CHARS):
        try:
            pattern = os.path.expanduser(raw)
            matches = glob.glob(pattern if os.path.isabs(pattern) else str(base / pattern))
        except ValueError:
            matches = []
        if matches:
            return [t for m in matches if (t := _target(m, base)) is not None]
    target = _target(raw, base)
    return [] if target is None else [target]


def _unwrap(words: list[str], *, moves: list[str] | None = None) -> tuple[bool, str, list[str]]:
    """``FOO=1`` / ``sudo -u x`` / ``command`` などを剥がし、(特権付きか, 名前, 引数) を返す。"""
    # moves を渡すと、包みのオプションも正しく飛ばし、env -C の移り先をそこへ足す
    privileged = False
    i = 0
    while i < len(words):
        word = words[i]
        name = os.path.basename(word)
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
        elif moves is not None and name in _WRAPPER_OPTIONS:
            words, i = _skip_wrapper(name, words, i + 1, moves)
        elif name in _WRAPPERS:
            i += 1
        else:
            return privileged, name, words[i + 1 :]
    return privileged, "", []


def _skip_wrapper(name: str, words: list[str], i: int, moves: list[str]) -> tuple[list[str], int]:
    """包み ``name`` のオプション（timeout は時間も）を飛ばした語の並びと、中のコマンドの位置。"""
    short, long = _WRAPPER_OPTIONS[name]
    while i < len(words) and words[i].startswith("-") and (words[i] != "-" or name == "env"):
        word = words[i]
        if word == "--":
            i += 1
            break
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
    return any(tok in _FIND_EXEC and _runs_deleter(args[i + 1 :]) for i, tok in enumerate(args))


def _runs_deleter(words: list[str]) -> bool:
    return _unwrap(words, moves=[])[1] in _DELETE_COMMANDS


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


def _cd(args: list[str], here: Path) -> Path:
    targets = [a for a in args if not a.startswith("-")]
    if len(targets) != 1:
        return Path(os.path.expanduser("~")).resolve() if not targets else here
    target = _target(targets[0], here)
    if target is None:
        return here
    try:
        return target.resolve()
    except ValueError:
        return here
