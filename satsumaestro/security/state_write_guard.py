"""エージェント自身の状態ディレクトリへの書き込みの絶対禁止。"""

from __future__ import annotations

import shlex
from collections.abc import Iterable
from pathlib import Path, PurePath

from satsumaestro.osdep.paths import foreign_share
from satsumaestro.security import command_words
from satsumaestro.security.auto_allow import (
    _AUTO_ALLOW_COMMANDS,
    _RULES,
    _git_candidates,
    split_command_segments,
)
from satsumaestro.security.deletion_guard import (
    _DIR_ACTIONS,
    _GLOB_CHARS,
    _absolute,
    _as_read,
    _directory_change,
    _expand,
    _find_actions,
    _find_reaches_state,
    _GlobReadings,
    _Here,
    _in_agent_state,
    _in_shell,
    _located_commands,
    _may_name,
    _moved,
    _named_state_dirs,
    _place,
    _runs_deleter,
    _scripts,
    _sets_cdpath,
    _settled,
    _target,
    _unwrap,
    _where,
    arch_command_start,
    arch_picks_program,
    arch_sets_variable,
    script_places,
    start_places,
)
from satsumaestro.tools.mkdir_hint import pure_mkdir_targets
from satsumaestro.util.paths import AGENT_DIRNAME

PROHIBITED_STATE_WRITE_PREFIX = "write prohibited:"

PROHIBITED_STATE_WRITE_GUIDANCE = (
    f"{AGENT_DIRNAME}/ holds this agent's own settings, permission policy and session records. No "
    "tool or command can change it, regardless of permissions or user approval. Do not retry "
    "with another command, flag, or path spelling. If the user wants a setting changed, tell "
    "them which file to edit themselves."
)

PLAN_DIR_WRITE_GUIDANCE = (
    "{plan_dir}/ only takes this conversation's plan file, `{plan_file}`. The path above is not "
    "that file (compare the file name character by character). Write the plan to `{plan_file}`."
)

AGENT_CONFIG_FILES = frozenset({f"{AGENT_DIRNAME}.json", ".env"})

_CANNOT_WRITE = frozenset({"grep", "egrep", "fgrep"})
# Operators after which a newline goes on with the same command
_GOES_ON = frozenset({"&&", "||", "|"})
_NEWLINE = command_words.Token("\n", "op")

# 値がパスでなく名前の型の、find の語（中身に届くかは式を読んで見る）
_FIND_PATTERNS = frozenset(
    {
        "-name",
        "-iname",
        "-path",
        "-ipath",
        "-wholename",
        "-iwholename",
        "-regex",
        "-iregex",
        "-lname",
        "-ilname",
    }
)


_WRITE_TOOL_PATH_FIELDS = {
    "write_file": "path",
    "edit_file": "path",
    "append_file": "path",
    "notebook_edit": "notebook_path",
}


def check_tool(name: str, path: str, cwd: Path, *, visible: Iterable[Path] = ()) -> str | None:
    """ファイル書き込みツールの対象が状態ディレクトリなら理由を返す。"""
    if name not in _WRITE_TOOL_PATH_FIELDS or not path:
        return None
    workspace = cwd.resolve()
    for target in _tool_targets(path, workspace):
        if _guarded(target, workspace, visible):
            return _reason(target)
    return None


def _tool_targets(path: str, workspace: Path) -> list[Path]:
    """書き込みツールが書く対象（ツールはグロブを展開しないので、書いたとおりのパス）。"""
    target = _target(path, workspace)
    return [] if target is None else [target]


def plan_dir_guidance(name: str, path: str, cwd: Path, plan_file: str) -> str | None:
    """書き込みツールの対象が計画ファイルの置き場の中なら、:data:`PLAN_DIR_WRITE_GUIDANCE`。"""
    if name not in _WRITE_TOOL_PATH_FIELDS or not path:
        return None
    workspace = cwd.resolve()
    plan_dir = Path(plan_file).parent
    resolved = (workspace / plan_dir).resolve()
    if not any(target.parent == resolved for target in _tool_targets(path, workspace)):
        return None
    return PLAN_DIR_WRITE_GUIDANCE.format(plan_dir=plan_dir.as_posix(), plan_file=plan_file)


def tool_path_field(name: str) -> str | None:
    """書き込みツールのパス入力の名前（対象外のツールは ``None``）。"""
    return _WRITE_TOOL_PATH_FIELDS.get(name)


def check_bash(command: str, cwd: Path, *, visible: Iterable[Path] = ()) -> str | None:
    """bash が状態ディレクトリを書き換え得るなら理由を返す。"""
    workspace = cwd.resolve()
    if _read_only(command, workspace):
        return None
    mentioned = _mentioned_paths(command, workspace, find_patterns=False)
    touched = [t for t in mentioned if _guarded(t, workspace, visible)]
    made = pure_mkdir_targets(command, workspace) if touched else None
    if touched and (made is None or not all(t.is_dir() for t in made)):
        return _reason(touched[0])
    hit = _find_writes_state(command, workspace)
    return None if hit is None else _reason(hit)


def config_file_tool(name: str, path: str, cwd: Path) -> Path | None:
    """ファイル書き込みツールの対象がエージェントの設定ファイルなら、そのパス。"""
    if name not in _WRITE_TOOL_PATH_FIELDS or not path:
        return None
    workspace = cwd.resolve()
    return next((t for t in _tool_targets(path, workspace) if is_config_file(t, workspace)), None)


def config_file_bash(command: str, cwd: Path) -> Path | None:
    """bash がエージェントの設定ファイルを書き換え得るなら、そのパス。"""
    workspace = cwd.resolve()
    paths, unplaced = _mentions(command, workspace, True)
    placed = paths + _named_state_dirs(unplaced, workspace)
    touched = [t for t in placed if is_config_file(t, workspace)]
    # 場所の決まらない語（行き先の読めないリンクの先など）は、どこにも当てはめず、書かれた名前で見る
    touched += [Path(raw) for raw in unplaced if _names_config_file(raw)]
    if not touched or _read_only(command, workspace):
        return None
    return touched[0]


def is_config_file(target: Path, workspace: Path) -> bool:
    """エージェントの設定ファイル（リンクならリンク先も見る）か。"""
    names = {target.name.lower()}
    # 別の共有には触れない（触れると接続する）
    if not foreign_share(target, workspace):
        names.add(target.resolve().name.lower())
    return bool(names & AGENT_CONFIG_FILES)


def _names_config_file(raw: str) -> bool:
    """場所の決まらない語 ``raw`` の最後の名前（グロブでもよい）が、設定ファイルを指し得るか。"""
    leaf = PurePath(raw).name
    return any(_may_name(leaf, name) for name in AGENT_CONFIG_FILES)


def _reason(target: Path) -> str:
    return (
        f"{PROHIBITED_STATE_WRITE_PREFIX} the agent's state directory ({AGENT_DIRNAME}/) "
        f"cannot be changed: {target}"
    )


def _guarded(target: Path, workspace: Path, visible: Iterable[Path]) -> bool:
    return _in_agent_state(target, workspace) and target not in {v.resolve() for v in visible}


def _find_writes_state(command: str, workspace: Path) -> Path | None:
    """find が -exec などで動かす書き込みが、起点の下の状態ディレクトリに届き得るなら、その場所。"""

    def writes(words: list[str]) -> bool:
        # 削除は削除の守りが同じ式で見る
        return not _runs_deleter(words) and not _read_only(shlex.join(words), workspace)

    for _, name, args, base, _inputs in _located_commands(command, workspace):
        if name == "find":
            hit = _find_reaches_state(args, base, workspace, writes)
            if hit is not None:
                return hit
    return None


def _mentioned_paths(command: str, workspace: Path, *, find_patterns: bool = True) -> list[Path]:
    """コマンドに出てくるパスらしい語（引数・リダイレクト先・``of=`` の右辺）を絶対パスにする。"""
    paths, unplaced = _mentions(command, workspace, find_patterns)
    return paths + _named_state_dirs(unplaced, workspace)


def _mentions(command: str, workspace: Path, find_patterns: bool) -> tuple[list[Path], list[str]]:
    """パスらしい語の絶対パスと、場所の決まらない語（書かれたまま）。"""
    unplaced: list[str] = []
    tokens = command_words.tokenize(command, complete_lines=True)
    if tokens is None:
        return [], []
    starts = start_places(workspace)
    globs = _GlobReadings()
    return _paths_and_place(tokens, starts, find_patterns, 0, unplaced, globs)[0], unplaced


def _paths_and_place(
    tokens: list[command_words.Token],
    starts: list[_Here],
    find_patterns: bool,
    depth: int,
    unplaced: list[str],
    globs: _GlobReadings,
    *,
    functions: command_words.Functions | None = None,
    cdpath: bool = False,
) -> tuple[list[Path], list[_Here]]:
    """コマンドに出てくるパスらしい語と、読み終えた場所の候補（cd と eval の中の cd をたどる）。"""
    # 場所の分からない所（find -execdir の中・cd - の後など）の相対のパスは、どこに届くかが
    # 決まらないので unplaced に足す（状態ディレクトリの名前を通るかを後で見る）
    cdpath = cdpath or _sets_cdpath(tokens)
    paths: list[Path] = []
    places: dict[command_words.Scope | None, list[_Here]] = {None: starts}
    scope: command_words.Scope | None = None
    heres = starts
    words: list[str] = []
    conditional = False
    here_strings: list[str] = []
    heredocs = 0
    # ヒアドキュメントの本文は改行の後に来るので、渡す先のコマンドとその場所を順に控えておく
    owners: list[tuple[str, list[str], list[_Here], list[_Here]]] = []

    def read(script: str | list[command_words.Token], bases: list[_Here]) -> list[_Here]:
        if depth >= command_words.MAX_DEPTH:
            limit = command_words.MAX_DEPTH
            raise command_words.CommandTooComplex(f"commands are nested more than {limit} deep")
        inner = (
            command_words.tokenize(script, complete_lines=True)
            if isinstance(script, str)
            else script
        )
        found, ends = _paths_and_place(
            inner or [],
            bases,
            find_patterns,
            depth + 1,
            unplaced,
            globs,
            functions=known,
            cdpath=cdpath,
        )
        paths.extend(found)
        return ends

    def mention(written: str) -> None:
        for here in dict.fromkeys(map(_where, heres)):
            reads = _as_read(written, here)
            if reads is None:
                # 行き先の読めないリンクを通る書き方は、通る名前だけを見る
                unplaced.append(written)
                continue
            for raw, place in reads:
                # A write may make the name as written, so it counts before it is there
                if place is not None:
                    paths.extend(_expand(raw, place, missing=True))
                elif _absolute(raw) or raw.startswith("$"):
                    paths.extend(_expand(raw, Path("/"), missing=True))
                else:
                    unplaced.append(raw)

    def flush() -> None:
        nonlocal heres, here_strings, heredocs
        start = command_words.command_start(words)
        moves: list[str] = []
        _, inner, inner_args = _unwrap(start, moves=moves)
        # 呼んだ関数の本体は、呼んだ所のシェルで動く（同じ名前の組み込みは動かない）
        body = known.called(start)
        own, own_args = _in_shell(start) if body is None else ("", [])
        bases = list(dict.fromkeys(to for here in heres for to in _moved(here, moves)))
        moved_to = None
        for script in _scripts(inner, inner_args, here_strings):
            end = read(script, script_places(inner, bases))
            moved_to = end if own == "eval" else None
        # find の -exec などが動かすコマンドも読む（{} で渡す物は _find_writes_state が見る）
        for action, action_words in _find_actions(inner_args) if inner == "find" else []:
            read(shlex.join(action_words), [None] if action in _DIR_ACTIONS else bases)
        # A glob name is read again as each wrapper, shell, cd or eval it may expand to
        globbed = [
            to for text in globs.texts(inner, inner_args, here_strings) for to in read(text, bases)
        ]
        owners.extend([(inner, inner_args, bases, heres)] * heredocs)
        here_strings, heredocs = [], 0
        if not words:
            return
        _, name, args = _unwrap(start)
        if name == "find" and not find_patterns:
            args = [a for i, a in enumerate(args) if not i or args[i - 1] not in _FIND_PATTERNS]
        for arg in args:
            raw = arg.split("=", 1)[1] if "=" in arg and not arg.startswith("/") else arg
            if raw and not raw.startswith("-"):
                mention(raw)
        # 動かないかもしれない移動の後は、前の場所も候補に残す
        change = _directory_change(own, own_args, heres, conditional, cdpath)
        if change is not None:
            places[scope] = heres = change
        elif moved_to is not None:
            places[scope] = heres = _settled(heres, moved_to, conditional)
        elif body is not None:
            places[scope] = heres = _settled(heres, read(body, heres), True)
        elif any(c in own for c in _GLOB_CHARS):
            places[scope] = heres = _settled(heres, globbed, True)
        words.clear()

    redirect: str | None = None
    shape = command_words.shape(tokens, functions)
    known = command_words.Functions() if functions is None else functions
    for i, (tok, tok_scope, tok_known, tok_conditional) in enumerate(
        zip(tokens, shape.scopes, shape.functions, shape.conditional, strict=True)
    ):
        known = tok_known
        if i in shape.names:
            continue
        if tok.kind == "word" and redirect is None and tok_scope is not scope:
            # 関数の本体の始めと終わり（{ や } などの語）で環境が替わる
            flush()
            scope = tok_scope
            heres = _place(places, scope)
        if tok.kind == "redirect":
            redirect = tok.text
            heredocs += tok.text in ("<<", "<<-")
        elif tok.kind == "op":
            redirect = None
            flush()
            # ( … ) の中の cd は外へ効かせない
            scope = tok_scope
            heres = _place(places, scope)
        elif tok.kind == "word" and redirect is not None:
            if redirect == "<<<":
                here_strings.append(tok.text)
            elif redirect not in ("<<", "<<-"):
                mention(tok.text)
            redirect = None
        elif tok.kind == "word":
            words.append(tok.text)
            conditional = tok_conditional
        elif tok.kind in ("heredoc", "heredoc-literal"):
            owner = owners.pop(0) if owners else None
            if owner is not None:
                for script in _scripts(owner[0], owner[1], [tok.text]):
                    read(script, owner[2])
                for text in globs.texts(owner[0], owner[1], [tok.text]):
                    read(text, owner[2])
            if tok.kind == "heredoc":
                # 本文の置き換えは、渡す先のコマンドが動く前に、その場所で動く
                for inner in command_words.substitutions(tok.text):
                    read(inner, heres if owner is None else owner[3])
        elif tok.kind == "substitution":
            read(tok.text, heres)
    flush()
    return paths, places[None]


def _read_only(command: str, workspace: Path) -> bool:
    """bash 自動許可と同じ語彙・規則で、読み取り専用と言えるか（パスの検査はしない）。"""
    tokens = command_words.tokenize(command)
    if tokens is None or any(t.kind == "substitution" for t in tokens):
        return False
    # The auto-allow split reads a newline as a space, so each line is judged on its own.
    # A command with a newline that is not a separator (in quotes, a here-document) is not read-only
    ends = _before_newlines(tokens)
    if len(ends) != command.count("\n"):
        return False
    pieces = command.split("\n")
    lines = [pieces[0]]
    for piece, end in zip(pieces[1:], ends, strict=True):
        if end is not None and end.kind == "op" and end.text in _GOES_ON:
            lines[-1] += " " + piece
        else:
            lines.append(piece)
    lines = [line for line in lines if line.strip()]
    return bool(lines) and all(_line_read_only(line, workspace) for line in lines)


def _before_newlines(tokens: list[command_words.Token]) -> list[command_words.Token | None]:
    """区切りの改行ごとに、その前の語。空行と、行の分け方が空白と読む CR だけの語は飛ばす。"""
    ends: list[command_words.Token | None] = []
    last = None
    for tok in tokens:
        if tok == _NEWLINE:
            ends.append(last)
        elif tok.kind != "word" or set(tok.text) != {"\r"}:
            last = tok
    return ends


def _line_read_only(line: str, workspace: Path) -> bool:
    """改行の無い 1 行が、自動許可の規則で読み取り専用と言えるか。"""
    segments = split_command_segments(line)
    if isinstance(segments, str):
        return False
    return all(_words_read_only(seg.words, workspace) for seg in segments)


def _words_read_only(words: list[str], workspace: Path) -> bool:
    """1 つのコマンドが読み取り専用か。機種を書いた arch は、動かすコマンドで見る。"""
    i = 0
    while True:
        head = words[i]
        if "/" in head or "=" in head or head not in _AUTO_ALLOW_COMMANDS:
            return False
        if head != "arch":
            break
        # arch runs only the command after its options; the words after it are its arguments
        start = arch_command_start(words, i + 1)
        if start >= len(words):
            return True
        # -e hands the command a variable, as an assignment written before it does
        if arch_picks_program(words, i + 1) or arch_sets_variable(words, i + 1):
            return False
        i = start
    args = words[i + 1 :]
    rule = None if head in _CANNOT_WRITE else _RULES.get(head)
    # An option that only reads file names from a file leaves the command a read
    if rule is not None and rule.violation(args, workspace, writes_only=True) is not None:
        return False
    return not (head == "git" and _git_candidates(args)[1] is not None)
