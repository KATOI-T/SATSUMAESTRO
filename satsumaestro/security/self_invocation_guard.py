"""エージェント自身の入れ子起動を絶対禁止にする。"""

from __future__ import annotations

import re
import shlex
from collections.abc import Mapping
from pathlib import Path
from typing import Literal, NamedTuple

from satsumaestro.osdep.process import process_alive
from satsumaestro.osdep.shell_glob import may_match
from satsumaestro.security import command_words
from satsumaestro.security.deletion_guard import (
    _located_commands,
    command_name,
    followed_programs,
    reads_input,
)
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
_HASH = frozenset({"hash"})
# The name where it is not read: not after $, ${, ${! or ${#, though after the letters of an
# option (env -uNAME), and in ${!NAME@} or ${!NAME*}, which give the name and not its value
_MARKER_NAME = re.compile(
    rf"(?:(?<![$\w])(?<!\${{)(?<!\${{[!#])|(?<![$\w-])-[A-Za-z0-9]+){AGENT_PID_VAR}(?!\w)"
    rf"|\${{!{AGENT_PID_VAR}[@*]}}",
    re.IGNORECASE,
)
# An expansion that may give nothing: $name, $1, $@, $*, $!, $- and ${...} of a line or less
_EXPANSION = re.compile(r"\$(?:[A-Za-z_]\w*|[0-9@*!-]|\{[^{}]{0,200}\})")
_MAX_EXPANSIONS = 4
_MARKER_PART = re.compile(r"satsuma|agent", re.IGNORECASE)
_QUOTING = re.compile(r"[\"'\\]")
_MAX_CARRIED = 8
_MAX_FORMATS = 16
# Options that take a value (directory, environment, name, session, target) in every tmux
# command that runs a shell command
_TMUX_VALUES = frozenset("censt")
# tmux commands with an argument that is a tmux command, and the aliases no name starts with
_TMUX_TAKERS = (
    "bind-key",
    "choose-buffer",
    "choose-client",
    "choose-tree",
    "command-prompt",
    "confirm-before",
    "display-menu",
    "display-panes",
    "if-shell",
    "run-shell",
    "set-hook",
    "displayp",
    "menu",
)
# Those, and the tmux commands given a shell command, keys to type, a paste or an option
_TMUX_RUNNERS = (
    *_TMUX_TAKERS,
    "detach-client",
    "display-popup",
    "new-session",
    "new-window",
    "pipe-pane",
    "respawn-pane",
    "respawn-window",
    "send-keys",
    "set-buffer",
    "set-option",
    "set-window-option",
    "split-window",
    "neww",
    "pipep",
    "popup",
    "respawnp",
    "respawnw",
    "setb",
    "setw",
    "splitw",
)
# The characters OpenSSH takes as space in a setting
_SSH_SPACE = " \t\r\n"
# Settings whose value is a command: the first runs on the other machine, the rest on this
# one, where they may start a carrier
_SSH_COMMANDS = frozenset({"remotecommand", "proxycommand", "localcommand", "knownhostscommand"})
# The one command setting whose command gets what ssh reads from its standard input
_SSH_REMOTE = frozenset({"remotecommand"})
# Settings whose text OpenSSH puts in place of a % token without checking it
_SSH_UNCHECKED = frozenset({"hostname", "hostkeyalias"})
_SSH_TOKEN = re.compile(r"%([%A-Za-z])")
_SSH_PLAIN = re.compile(r"[A-Za-z0-9_.:%-]*")
# Stands for the text of a token: a variable, so a command that it names cannot be told
_SSH_FILLED = "${ssh}"
# A script that is run somewhere else, and the texts that it gets on its standard input
_Handed = tuple[str, tuple[str, ...]]


class _Carrier(NamedTuple):
    values: str
    long_values: frozenset[str]
    scripts: str
    long_scripts: frozenset[str]
    # login: an optional -, the user and then arguments for the login shell of the user (su)
    rest: Literal["shell", "argv", "each", "tmux", "login"]
    skip_first: bool = False
    # Options after the first operand: GNU getopt reads them anywhere, OpenSSH up to the command
    after: Literal["stop", "anywhere", "again"] = "stop"
    # Option letters whose value is a setting that may name a command to run (ssh -o),
    # or the program to start in place of the shell of the user (su -s)
    settings: str = ""
    long_settings: frozenset[str] = frozenset()
    # Options that make the words after the options a command to run, as runuser -u does
    command_options: frozenset[str] = frozenset()
    # Option letters whose value, if any, is glued to them (GNU d:: and t::)
    optional: str = ""
    # Option letters that take a value where a BSD program reads the options, when they differ
    bsd_values: str | None = None


# util-linux su and runuser read the same options, and su refuses -u
_SU_VALUES = frozenset({"--group", "--supp-group", "--shell", "--user", "--whitelist-environment"})
_SU_SCRIPTS = frozenset({"--command", "--session-command"})
_SU_SHELLS = frozenset({"--shell"})
_CARRIERS = {
    "ssh": _Carrier(
        "BbcDEeFIiJLlmOoPpQRSWw", frozenset(), "", frozenset(), "shell", True, "again", "o"
    ),
    "su": _Carrier(
        "gGsuw",
        _SU_VALUES,
        "c",
        _SU_SCRIPTS,
        "login",
        after="anywhere",
        settings="s",
        long_settings=_SU_SHELLS,
    ),
    "runuser": _Carrier(
        "gGsuw",
        _SU_VALUES,
        "c",
        _SU_SCRIPTS,
        "login",
        after="anywhere",
        settings="s",
        long_settings=_SU_SHELLS,
        command_options=frozenset({"-u", "--user"}),
    ),
    "script": _Carrier(
        "BEIOTmo",
        frozenset(
            {
                "--echo",
                "--log-in",
                "--log-io",
                "--log-out",
                "--log-timing",
                "--logging-format",
                "--output-limit",
            }
        ),
        "c",
        frozenset({"--command"}),
        "argv",
        True,
        "anywhere",
        optional="t",
        bsd_values="tT",
    ),
    "screen": _Carrier("ceEhpRrSstTx", frozenset(), "", frozenset(), "each"),
    "tmux": _Carrier("LSfT", frozenset(), "c", frozenset(), "tmux"),
    "watch": _Carrier(
        "nq",
        frozenset({"--interval", "--equexit"}),
        "",
        frozenset(),
        "shell",
        optional="d",
    ),
}


def nested_start(env: Mapping[str, str]) -> str | None:
    """bash から起こされ、起こした SATSUMAESTRO が生きていれば、止める理由を返す。"""
    value = env.get(AGENT_PID_VAR, "")
    if not (value.isascii() and value.isdigit()):
        return None
    # No process ID has more than ten digits, and int() refuses strings past 4,300 digits
    digits = value.lstrip("0")
    if len(digits) > 10:
        return None
    pid = int(digits or "0")
    if not process_alive(pid):
        return None
    return (
        f"{PROHIBITED_SELF_INVOCATION_PREFIX} this command was started from the bash tool of "
        f"SATSUMAESTRO (process {pid}), so it cannot start another copy of it\n"
        f"{PROHIBITED_SELF_INVOCATION_GUIDANCE}"
    )


def check_bash(command: str) -> str | None:
    """bash コマンドが自身の起動か、起動を止める印に触れるなら理由（1 行目の文言）を返す。"""
    return _refusal(command, 0, (), set())


def _refusal(command: str, depth: int, stdin: tuple[str, ...], read: set[_Handed]) -> str | None:
    """標準入力に ``stdin`` を受ける文 ``command`` を断る理由（``read`` は読み終えた組）。"""
    if _names_marker(command):
        return (
            f"{PROHIBITED_SELF_INVOCATION_PREFIX} this command names {AGENT_PID_VAR}, which "
            "SATSUMAESTRO sets so that the commands it runs cannot start it again"
        )
    # 作業場所は名前の判定に使わないので、cd をたどる起点は何でもよい
    for _privileged, name, args, _base, inputs in _located_commands(command, Path("/")):
        found = _self_invocation(name, args)
        if found is None:
            fed = (*inputs, *stdin)
            for handed in [*_carried(name, args, inputs, stdin), *_glob_readings(name, args, fed)]:
                if handed in read:
                    continue
                if depth >= _MAX_CARRIED:
                    raise command_words.CommandTooComplex("commands are carried too deeply")
                read.add(handed)
                reason = _refusal(handed[0], depth + 1, handed[1], read)
                if reason is not None:
                    return reason
            continue
        shown, expanded = found
        if expanded:
            return (
                f"{PROHIBITED_SELF_INVOCATION_PREFIX} cannot tell which command this starts: "
                "the shell expands the command name, so write the name out"
            )
        return f"{PROHIBITED_SELF_INVOCATION_PREFIX} {shown} cannot be started from inside itself"
    return None


def _names_marker(script: str, depth: int = 0) -> bool:
    """文が印の変数を名前で書いているか（``$`` で読むだけの形は除く）。"""
    # A backslash at the end of a line joins the lines, and $"..." is a string in quotes
    plain = _QUOTING.sub("", script.replace("\\\n", "").replace('$"', '"'))
    if _MARKER_NAME.search(plain) or _MARKER_NAME.search(_without_expansions(plain)):
        return True
    if depth >= _MAX_CARRIED or not _may_hide_marker(script, plain):
        return False
    try:
        texts = _handed_texts(script)
    except command_words.CommandTooComplex:
        # A text may be no script at all, so its size alone is no reason to refuse: read each
        # piece between spaces by itself, and leave a piece that is too large as it is
        texts = script.split()
    return any(text != script and _names_marker(text, depth + 1) for text in texts)


def _handed_texts(script: str) -> list[str]:
    """文の語と入力（どちらも、渡した先で文として読まれ得る）。"""
    tokens = command_words.tokenize(script, complete_lines=True)
    if tokens is None:
        return []
    found = command_words.commands(tokens)
    return [text for command in found for text in (*command.words, *command.inputs)]


def _without_expansions(plain: str) -> str:
    """``$`` の展開を取り除いた文（展開は空になり得るので、前後の字がつながる）。"""
    for _ in range(_MAX_EXPANSIONS):
        plain, found = _EXPANSION.subn("", plain)
        if not found:
            break
    return plain


def _may_hide_marker(script: str, plain: str) -> bool:
    """``$'…'`` かブレースを解くと、印の名前が現れ得るか。"""
    return "$'" in script or ("{" in plain and _MARKER_PART.search(plain) is not None)


def _carried(
    name: str, args: list[str], inputs: list[str], stdin: tuple[str, ...]
) -> list[_Handed]:
    """環境を継がない先で動かす文と、その文が標準入力に受ける文の組（``inputs`` は自分の入力）。"""
    fed = (*inputs, *stdin)
    found = _run_by_runner(name, args, fed)
    carriers = _carriers(name)
    if not carriers:
        # A shell with no script of its own runs the input that the carrier above it was given
        if stdin and reads_input(name, args):
            found += [(text, ()) for text in stdin]
        return list(dict.fromkeys(found))
    found += [handed for carrier in carriers for handed in _carried_by(carrier, args, fed)]
    return list(dict.fromkeys(found))


def _glob_readings(name: str, args: list[str], fed: tuple[str, ...]) -> list[_Handed]:
    """グロブの名前が、中のコマンドまで読むプログラムになりうるなら、その名前で書き直した文。"""
    if not _expands(name):
        return []
    # The shell runs what the glob expands to, so s[h] may be sh and ev[a]l the builtin eval
    readers = sorted(known for known in followed_programs() if may_match(known, name))
    return [(shlex.join([known, *args]), fed) for known in readers]


def _run_by_runner(name: str, args: list[str], fed: tuple[str, ...]) -> list[_Handed]:
    """ランナー（``uv run`` など）が動かすコマンドを、文として読める形にした組。"""
    if not _may_be(command_name(name), _RUNNERS):
        return []
    words = _runner_words(args)
    # The runner starts the program itself, so its words are read as they are, with no shell
    return [(shlex.join(words), fed)] if words else []


def _carriers(name: str) -> list[_Carrier]:
    """名前 ``name`` で動き得る運び手（グロブで書いた名前は、当たる運び手のすべて）。"""
    if _expands(name):
        return [carrier for known, carrier in _CARRIERS.items() if may_match(known, name)]
    return [_CARRIERS[name]] if name in _CARRIERS else []


def _carried_by(carrier: _Carrier, args: list[str], fed: tuple[str, ...]) -> list[_Handed]:
    """運び手 ``carrier`` が引数 ``args`` で動かす文と、その文が標準入力に受ける文の組。"""
    # BSD getopt stops at the first operand, so a GNU carrier is read both ways
    found: list[_Handed] = []
    for anywhere in (False, True) if carrier.after == "anywhere" else (False,):
        scripts, settings, rest, seen = _carrier_options(carrier, args, anywhere=anywhere)
        # OpenSSH reads no option after the destination once -- has ended them before it
        if carrier.after == "again" and rest and "--" not in seen:
            more, set_later, later, _seen = _carrier_options(carrier, rest[1:])
            scripts, settings, rest = scripts + more, settings + set_later, [rest[0], *later]
        shells, settings = (settings, []) if carrier.rest == "login" else ([], settings)
        remote = scripts + _ssh_scripts(settings, _SSH_REMOTE)
        runs = _operand_scripts(carrier, remote, rest, seen, shells)
        found += [(script, fed) for script in runs]
        found += [(script, ()) for script in _ssh_scripts(settings, _SSH_COMMANDS - _SSH_REMOTE)]
        # With no command to run, the shell that the carrier starts runs its input as a script,
        # and a program that -s names in its place is taken to be a shell too
        told = _operand_scripts(carrier, remote, rest, seen, []) if shells else runs
        if not told or carrier.rest == "tmux":
            found += [(text, ()) for text in fed]
        if carrier.rest == "tmux":
            found += [(script, ()) for text in fed for script in _tmux_input(text)]
    return found


def _operand_scripts(
    carrier: _Carrier, scripts: list[str], rest: list[str], seen: set[str], shells: list[str]
) -> list[str]:
    """オプションの値の文 ``scripts`` に、オプションの後ろの語 ``rest`` が動かす文を足す。"""
    if carrier.skip_first:
        rest = rest[1:]
    if carrier.rest == "login" and not seen & carrier.command_options:
        if rest[:1] == ["-"]:
            rest = rest[1:]
        # The shell of the user gets the words after the user, so su u -- -c CMD runs CMD,
        # and a program that -s names in its place gets -c and its command before them
        given = [word for script in scripts for word in ("-c", script)]
        named = [shlex.join([shell, *given, *rest[1:]]) for shell in shells]
        return [*scripts, *([shlex.join(["sh", *rest[1:]])] if rest[1:] else []), *named]
    if carrier.rest == "tmux":
        scripts = scripts + _tmux_scripts(rest)
        rest = [word for _name, operands in _tmux_commands(rest) for word in operands]
    if not rest:
        return scripts
    if carrier.rest == "each" and "-X" in seen and "eval" in rest:
        # The eval command of screen reads each word after it as a line of screen commands
        lines = rest[rest.index("eval") + 1 :]
        listed = [words for line in lines for words in _word_lists(line)]
        scripts = scripts + [shlex.join(["screen", "-X", *words]) for words in listed]
    if carrier.rest in ("each", "tmux"):
        scripts = scripts + rest
    if carrier.rest in ("shell", "tmux"):
        scripts = [*scripts, " ".join(rest)]
    # A first word with a space is a line for a shell and not the name of a program to start
    if carrier.rest == "shell" or (carrier.rest == "tmux" and any(map(str.isspace, rest[0]))):
        return scripts
    return [*scripts, shlex.join(rest)]


def _carrier_options(
    carrier: _Carrier, args: list[str], *, anywhere: bool = False
) -> tuple[list[str], list[str], list[str], set[str]]:
    """運び手のオプションの値の文・ssh の設定・オプションの後の語・使ったオプション（-- も）。"""
    # A GNU carrier read the BSD way uses the BSD letters, when they differ (script)
    bsd = not anywhere and carrier.bsd_values is not None
    values = (carrier.bsd_values or "") if bsd else carrier.values
    optional = "" if bsd else carrier.optional
    scripts: list[str] = []
    settings: list[str] = []
    rest: list[str] = []
    seen: set[str] = set()
    i = 0
    while i < len(args):
        word = args[i]
        i += 1
        if word == "--":
            rest += args[i:]
            seen.add(word)
            break
        if word.startswith("--"):
            option, eq, value = word.partition("=")
            option = _long_option(carrier, option)
            seen.add(option)
            takes = option in carrier.long_values or option in carrier.long_scripts
            if takes and not eq and i < len(args):
                value, i = args[i], i + 1
            if option in carrier.long_scripts:
                scripts.append(value)
            elif option in carrier.long_settings:
                settings.append(value)
        elif word.startswith("-") and len(word) > 1:
            for at, letter in enumerate(word[1:], 2):
                seen.add(f"-{letter}")
                if letter in optional:
                    break
                if letter in values or letter in carrier.scripts:
                    value = word[at:]
                    if not value and i < len(args):
                        value, i = args[i], i + 1
                    if letter in carrier.scripts:
                        scripts.append(value)
                    elif letter in carrier.settings:
                        settings.append(value)
                    break
        elif anywhere:
            rest.append(word)
        else:
            rest += args[i - 1 :]
            break
    return scripts, settings, rest, seen


def _long_option(carrier: _Carrier, option: str) -> str:
    """値を取る長いオプションを、getopt_long と同じく縮めた形からも正式な名前で読む。"""
    # A prefix that another option shares makes getopt_long stop the program instead
    names = carrier.long_values | carrier.long_scripts
    if option in names:
        return option
    found = [name for name in names if name.startswith(option)]
    return found[0] if len(found) == 1 else option


def _tmux_commands(words: list[str]) -> list[tuple[str, list[str]]]:
    """tmux のコマンド列の、コマンドごとの名前と、オプションを除いた語（動かす文とその引数）。"""
    found: list[tuple[str, list[str]]] = []
    state = "name"
    for word in words:
        # tmux ends a command at a word that ends in ; and takes \; at the end as a plain ;
        ends = word.endswith(";") and not word.endswith("\\;")
        if ends:
            word = word[:-1]
        elif word.endswith("\\;"):
            word = word[:-2] + ";"
        if ends and not word:
            state = "name"
            continue
        if state == "name":
            found.append((word, []))
            state = "options"
        elif state == "value":
            state = "options"
        elif state == "options" and word.startswith("-") and len(word) > 1:
            letters = word[1:]
            at = next((k for k, c in enumerate(letters) if c in _TMUX_VALUES), None)
            if at == len(letters) - 1:
                state = "value"
        else:
            state = "operands"
            found[-1][1].append(word)
        if ends:
            state = "name"
    return found


def _tmux_scripts(words: list[str]) -> list[str]:
    """tmux の語のうち、書式の ``#(…)`` の文と、コマンドを取るコマンドの引数の中のコマンド列。"""
    scripts = [script for word in words for script in _tmux_formats(word)]
    for name, operands in _tmux_commands(words):
        if _tmux_names(name, _TMUX_TAKERS):
            scripts += [script for operand in operands for script in _tmux_text(operand)]
    return scripts


def _tmux_input(text: str) -> list[str]:
    """tmux が標準入力から読むコマンド列の中の、書式の文と、何かを動かすコマンド。"""
    # Control mode reads a line at a time and source-file - reads the whole text
    parts = dict.fromkeys([text, *text.split("\n")])
    return [script for part in parts for script in _tmux_text(part)]


def _tmux_text(text: str) -> list[str]:
    """tmux のコマンド列として読んだ文の中の、書式の ``#(…)`` の文と、何かを動かすコマンド。"""
    scripts: list[str] = []
    for inner in _word_lists(text):
        scripts += [script for word in inner for script in _tmux_formats(word)]
        if _tmux_names(inner[0], _TMUX_RUNNERS):
            # A ; inside a word is not the end of the command, so it goes on as \;
            kept = [w.removesuffix(";") + "\\;" * w.endswith(";") for w in inner]
            scripts.append(shlex.join(["tmux", *kept]))
    return scripts


def _tmux_names(word: str, names: tuple[str, ...]) -> bool:
    """tmux が ``word`` を ``names`` のコマンドとして読み得るか（名前は頭の何字かでも通る）。"""
    return _expands(word) or any(name.startswith(word) for name in names)


def _word_lists(text: str) -> list[list[str]]:
    """tmux か screen のコマンド列として読んだ文の、コマンドごとの語（閉じない引用は無し）。"""
    tokens = command_words.tokenize(text)
    found: list[list[str]] = [[]]
    for token in tokens or []:
        if token.kind == "word":
            found[-1].append(token.text)
        elif token.kind == "op":
            found.append([])
    return [words for words in found if words]


def _tmux_formats(word: str) -> list[str]:
    """tmux の書式の ``#(…)`` の中の、サーバがシェルで動かす文（かっこが対で閉じるものだけ）。"""
    found: list[str] = []
    opened: list[int] = []
    for at, char in enumerate(word):
        if char == "(":
            # tmux counts every ( up to the ) that closes the format; -1 is a ( of another kind
            opened.append(at + 1 if word[at - 1 : at] == "#" else -1)
        elif char == ")" and opened:
            start = opened.pop()
            if start < 0:
                continue
            if len(found) == _MAX_FORMATS:
                raise command_words.CommandTooComplex("too many tmux formats run a command")
            found.append(word[start:at])
    return found


def _ssh_scripts(settings: list[str], wanted: frozenset[str]) -> list[str]:
    """ssh の ``-o`` の ``wanted`` の設定が動かす文（トークンは中身の分からない変数として読む）。"""
    read = [_ssh_setting(setting) for setting in settings]
    # A ; or a quote in these two would split the command that a token puts them in
    loose = any(key in _SSH_UNCHECKED and not _SSH_PLAIN.fullmatch(rest) for key, rest in read)
    scripts: list[str] = []
    for key, rest in read:
        # OpenSSH skips every space and = before a command and keeps the quotes of the command
        value = rest.lstrip(_SSH_SPACE + "=")
        if key not in wanted or not value or value.lower() == "none":
            continue
        token = any(found[1] != "%" for found in _SSH_TOKEN.finditer(value))
        filled = _SSH_TOKEN.sub(lambda found: "%" if found[1] == "%" else _SSH_FILLED, value)
        scripts.append(_SSH_FILLED if token and loose else filled)
    return scripts


def _ssh_setting(setting: str) -> tuple[str, str]:
    """ssh の ``-o`` の設定を、OpenSSH と同じ切り方でキーワード（小文字）と残りに分ける。"""
    keyword, rest = _ssh_word(setting.rstrip(_SSH_SPACE + "\f"))
    if keyword == "":
        keyword, rest = _ssh_word(rest)
    return (keyword or "").lower(), rest


def _ssh_word(line: str) -> tuple[str | None, str]:
    """OpenSSH が設定の行から切り出す最初の語と残り（引用符を閉じていなければ語は None）。"""
    at = next((k for k, c in enumerate(line) if c in _SSH_SPACE + '"='), None)
    if at is None:
        return line, ""
    if line[at] == '"':
        # A quoted part joins the text before it and ends the word, as in Remote"Command"
        end = line.find('"', at + 1)
        if end < 0:
            return None, ""
        return line[:at] + line[at + 1 : end], line[end + 1 :].lstrip(_SSH_SPACE)
    rest = line[at + 1 :].lstrip(_SSH_SPACE)
    if line[at] != "=" and rest.startswith("="):
        rest = rest[1:].lstrip(_SSH_SPACE)
    return line[:at], rest


def _self_invocation(name: str, args: list[str]) -> tuple[str, bool] | None:
    """単純コマンドが自身の起動かもしれないなら、画面に出す表記と、名前をシェルが展開するか。"""
    if _is_self(name):
        return _describe(name, args), _expands(command_name(name))
    # A glob may name a python, a runner and hash at once, so every reading of the name is checked
    if _may_be(command_name(name), _PYTHON_NAMES):
        for i, tok in enumerate(args):
            if tok == "-m" and i + 1 < len(args) and _module_is_self(args[i + 1]):
                return f"python -m {args[i + 1]}", _expands(args[i + 1])
            if not tok.startswith("-"):
                break
    if _may_be(command_name(name), _HASH):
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
        return any(may_match(known, name) for known in names)
    return name in names


def _expands(word: str) -> bool:
    """シェルが変数かグロブで名前を書き替えるか。"""
    return any(c in word for c in "$*?[")


def _module_is_self(module: str) -> bool:
    """``python -m`` の語が、自身のパッケージを動かし得るか。"""
    folded = module.casefold()
    if "$" in folded:
        return True
    # A glob may become a name with a dot anywhere, so only the part before the first glob is sure
    cut = next((i for i, c in enumerate(folded) if c in ".*?["), len(folded))
    if cut == len(folded) or folded[cut] == ".":
        return folded[:cut] in _SELF_COMMANDS
    return any(known.startswith(folded[:cut]) for known in _SELF_COMMANDS)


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


def _runner_words(args: list[str]) -> list[str]:
    """``uv run [オプション] <コマンド> …`` の ``<コマンド>`` 以降の語（無ければ空）。"""
    i = 0
    while i < len(args):
        tok = args[i]
        if tok in _RUNNER_VALUE_OPTIONS:
            i += 2
            continue
        if tok.startswith("-") or tok in ("run", "tool", "exec", "shell"):
            i += 1
            continue
        return args[i:]
    return []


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
