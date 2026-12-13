"""エージェント自身の入れ子起動を絶対禁止にする。"""

from __future__ import annotations

import fnmatch
from collections.abc import Mapping
from pathlib import Path

from satsumaestro.osdep.process import process_alive
from satsumaestro.security.deletion_guard import _located_commands, command_name
from satsumaestro.security.sandbox import AGENT_PID_VAR

PROHIBITED_SELF_INVOCATION_PREFIX = "self-invocation prohibited:"

PROHIBITED_SELF_INVOCATION_GUIDANCE = (
    "You are SATSUMAESTRO: this session is the agent itself, so starting another copy of it is "
    "prohibited and cannot be done by any tool, regardless of permissions or user approval. "
    "A nested run would hold the GPU, hang on interactive input, and write over this session's "
    "own state. Do not retry it with another command, flag, or path spelling. Do the work with "
    "the tools you already have in this session; if a run of the CLI is really needed, ask the "
    "user to do it themselves in another terminal."
)

PROHIBITED_SELF_INVOCATION_REPEAT = (
    "This is the second blocked attempt in this turn: the check you are trying cannot be done "
    "from here in any form. If you need to know something, use the read-only tools "
    "(read_file, grep_search, list_directory) instead."
)

_SELF_COMMANDS = frozenset({"satsumaestro", "satsuma", "stro"})
_RUNNERS = frozenset({"uv", "uvx", "poetry", "pdm", "hatch", "pipx", "rye"})
_RUNNER_VALUE_OPTIONS = frozenset(
    {"--project", "--directory", "--with", "--python", "-p", "--from", "--index", "--extra"}
)
_PYTHON_NAMES = frozenset(
    {"python", "python3", "python3.12", "python3.13", "python3.14", "python3.15", "py"}
)


def nested_start(env: Mapping[str, str]) -> str | None:
    """bash から起こされ、起こした SATSUMAESTRO が生きていれば、止める理由を返す。"""
    value = env.get(AGENT_PID_VAR, "")
    if not (value.isascii() and value.isdigit()) or not process_alive(int(value)):
        return None
    return (
        f"{PROHIBITED_SELF_INVOCATION_PREFIX} this command was started from the bash tool of "
        f"SATSUMAESTRO (process {value}), so it cannot start another copy of it\n"
        f"{PROHIBITED_SELF_INVOCATION_GUIDANCE}"
    )


def check_bash(command: str) -> str | None:
    """bash コマンドが自身の起動なら理由（1 行目の文言）を返す。"""
    # 作業場所は名前の判定に使わないので、cd をたどる起点は何でもよい
    for _privileged, name, args, _base in _located_commands(command, Path("/")):
        found = _self_invocation(name, args)
        if found is None:
            continue
        shown, expanded = found
        if expanded:
            return (
                f"{PROHIBITED_SELF_INVOCATION_PREFIX} cannot tell which command this starts: "
                "the shell expands the command name, so write the name out"
            )
        return f"{PROHIBITED_SELF_INVOCATION_PREFIX} {shown} cannot be started from inside itself"
    return None


def _self_invocation(name: str, args: list[str]) -> tuple[str, bool] | None:
    """単純コマンドが自身の起動かもしれないなら、画面に出す表記と、名前をシェルが展開するか。"""
    if _is_self(name):
        return _describe(name, args), _expands(command_name(name))
    if _may_be(command_name(name), _PYTHON_NAMES):
        for i, tok in enumerate(args):
            if tok == "-m" and i + 1 < len(args) and _module_is_self(args[i + 1]):
                return f"python -m {args[i + 1]}", _expands(args[i + 1])
            if not tok.startswith("-"):
                break
        return None
    if _may_be(command_name(name), _RUNNERS):
        inner = _runner_target(args)
        return None if inner is None else _self_invocation(*inner)
    if command_name(name) == "hash":
        path = _hashed_path(args)
        if path is not None and _is_self(path):
            return _describe(path, []), _expands(command_name(path))
    return None


def _is_self(name: str) -> bool:
    """コマンド名（パス起動も名前だけで見る）が自身か、自身かもしれないか。"""
    return _may_be(command_name(name), _SELF_COMMANDS)


def _may_be(name: str, names: frozenset[str]) -> bool:
    """プログラム名 ``name`` が ``names`` のどれかを動かし得るか（展開する名前は分からない）。"""
    if "$" in name:
        return True
    if _expands(name):
        return any(fnmatch.fnmatchcase(known, name) for known in names)
    return name in names


def _expands(word: str) -> bool:
    """シェルが変数かグロブで名前を書き替えるか。"""
    return any(c in word for c in "$*?[")


def _module_is_self(module: str) -> bool:
    return _may_be(module.split(".")[0].casefold(), _SELF_COMMANDS)


def _hashed_path(args: list[str]) -> str | None:
    """``hash -p パス 名前`` で名前に結びつけるパス。"""
    for i, word in enumerate(args):
        if word == "--" or not word.startswith("-"):
            return None
        at = word.find("p", 1)
        if at > 0:
            value = word[at + 1 :]
            return value or (args[i + 1] if i + 1 < len(args) else None)
    return None


def _runner_target(args: list[str]) -> tuple[str, list[str]] | None:
    """``uv run [オプション] <コマンド> …`` の ``<コマンド>`` 以降を返す。"""
    i = 0
    while i < len(args):
        tok = args[i]
        if tok in _RUNNER_VALUE_OPTIONS:
            i += 2
            continue
        if tok.startswith("-"):
            i += 1
            continue
        if tok in ("run", "tool", "exec", "shell"):
            i += 1
            continue
        rest = args[i + 1 :]
        if _is_self(tok):
            return tok, rest
        if _may_be(command_name(tok), _PYTHON_NAMES):
            for j, inner in enumerate(rest):
                if inner == "-m" and j + 1 < len(rest) and _module_is_self(rest[j + 1]):
                    return tok, rest
                if not inner.startswith("-"):
                    break
        return None
    return None


def _describe(name: str, args: list[str]) -> str:
    """拒否の 1 行目に出す表記（``satsumaestro eval`` のようにサブコマンドまで）。"""
    base = command_name(name)
    if base in _PYTHON_NAMES:
        for i, tok in enumerate(args):
            if tok == "-m" and i + 1 < len(args):
                return f"{base} -m {args[i + 1]}"
        return base
    sub = next((a for a in args if not a.startswith("-")), None)
    return f"{base} {sub}" if sub else base
