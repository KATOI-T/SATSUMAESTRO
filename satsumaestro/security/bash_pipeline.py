"""bash コマンドの実行前の内容検査。"""

from __future__ import annotations

import ntpath
import re
import shlex
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

from satsumaestro.osdep.host import current_host
from satsumaestro.osdep.paths import windows_system_dirs
from satsumaestro.osdep.shell import command_name, extra_wrappers
from satsumaestro.osdep.shell_glob import may_match
from satsumaestro.security.bash_lex import DEVICE_TARGETS, iter_redirects
from satsumaestro.security.command_words import CommandTooComplex, Token, tokenize
from satsumaestro.security.deletion_guard import (
    ARCH_PICKS_PROGRAM,
    _located_commands,
    arch_command_start,
    arch_picks_program,
    deletes,
    simple_commands,
)
from satsumaestro.security.enforcer import PermissionMode


class Verdict(BaseModel):
    """検査 1 回の結果。"""

    model_config = ConfigDict(frozen=True)

    kind: Literal["allow", "block", "warn"]
    message: str = ""


class CommandKind(StrEnum):
    """コマンドが何をするかの大まかな分類（警告と診断のため。権限には使わない）。"""

    READ = "read"
    MODIFY = "modify"
    DESTROY = "destroy"
    NETWORK = "network"
    PROCESS = "process"
    PACKAGE = "package"
    ADMIN = "admin"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class CommandProfile:
    """コマンド語 1 つの性質。"""

    kind: CommandKind
    mutates: bool


def _group(names: str, kind: CommandKind, *, mutates: bool) -> dict[str, CommandProfile]:
    profile = CommandProfile(kind, mutates)
    return dict.fromkeys(names.split(), profile)


_PROFILES: dict[str, CommandProfile] = {
    **_group(
        "ls cat head tail less more wc sort uniq grep egrep fgrep find which whereis whatis "
        "man info file stat du df free uptime uname hostname whoami id groups env printenv "
        "echo printf date cal bc expr test true false pwd tree diff cmp md5sum sha256sum "
        "sha1sum xxd od hexdump strings readlink realpath basename dirname seq yes tput "
        "column jq yq xargs tr cut paste awk sed",
        CommandKind.READ,
        mutates=False,
    ),
    **_group(
        "cp mv mkdir rmdir touch chmod chown chgrp ln install tee truncate mkfifo mknod dd "
        "gdd dcfldd dc3dd sudoedit",
        CommandKind.MODIFY,
        mutates=True,
    ),
    **_group("rm shred wipefs", CommandKind.DESTROY, mutates=True),
    **_group(
        "curl wget ssh scp rsync ftp sftp nc ncat telnet ping traceroute dig nslookup host "
        "whois ifconfig ip netstat ss nmap",
        CommandKind.NETWORK,
        mutates=False,
    ),
    **_group(
        "ps top htop bg fg jobs nohup disown wait nice renice", CommandKind.PROCESS, mutates=False
    ),
    **_group("kill pkill killall", CommandKind.PROCESS, mutates=True),
    **_group(
        "apt apt-get yum dnf pacman brew pip pip3 npm yarn pnpm bun cargo gem go rustup snap "
        "flatpak",
        CommandKind.PACKAGE,
        mutates=True,
    ),
    **_group("lsblk blkid journalctl dmesg", CommandKind.ADMIN, mutates=False),
    **_group("sudo", CommandKind.ADMIN, mutates=False),
    **_group(
        "su chroot mount umount fdisk parted systemctl service docker modprobe insmod rmmod "
        "iptables ufw firewall-cmd sysctl crontab at useradd userdel usermod groupadd groupdel "
        "passwd visudo reboot shutdown halt poweroff",
        CommandKind.ADMIN,
        mutates=True,
    ),
}

# Windows でだけ足す語。Git Bash からは Windows のコマンドも名前で起こせ、どれも状態を変える
_WINDOWS_PROFILES: dict[str, CommandProfile] = {
    **_group(
        "reg regedit regini setx bcdedit diskpart format schtasks sc net netsh wmic fsutil "
        "vssadmin cipher powercfg runas takeown icacls cacls msiexec winget choco scoop "
        "shutdown logoff wevtutil",
        CommandKind.ADMIN,
        mutates=True,
    ),
    **_group("taskkill", CommandKind.PROCESS, mutates=True),
    **_group("robocopy xcopy mklink attrib", CommandKind.MODIFY, mutates=True),
}
# Windows の入れ子のシェルと、渡された物を何でも起こす入口（中で走るコマンドを読めない）
WINDOWS_SHELLS = frozenset(
    "cmd powershell pwsh wsl start $comspec ${comspec} conhost wt forfiles wscript cscript "
    "mshta rundll32 explorer".split()
)

_GIT_READ_VERBS = frozenset(
    "status log diff show branch tag stash remote fetch ls-files ls-tree cat-file rev-parse "
    "describe shortlog blame bisect reflog config".split()
)

GIT_OPTIONS_WITH_VALUE = frozenset({"-C", "-c", "--git-dir", "--work-tree", "--namespace"})

_EXEC_WRAPPERS = frozenset(
    {"env", "timeout", "xargs", "nice", "nohup", "time", "command", "exec", "builtin", "watch"}
)
_SHELLS = frozenset({"sh", "bash", "zsh", "dash", "ksh"})
_FIND_EXEC = frozenset({"-exec", "-execdir", "-ok", "-okdir"})
_RUNNERS = _EXEC_WRAPPERS | _SHELLS | {"eval", "find"}
_SUBSTITUTION = re.compile(r"[$<>]\(([^()]*)\)|`([^`]*)`")
_MAX_NESTING = 8

_WRITING_REDIRECTS = frozenset({">", ">>", ">|", "<>", "&>", "&>>", ">&"})

_SYSTEM_PREFIXES = (
    "/etc/",
    "/usr/",
    "/var/",
    "/boot/",
    "/sys/",
    "/proc/",
    "/dev/",
    "/sbin/",
    "/lib/",
    "/opt/",
)


@dataclass(frozen=True)
class Hazard:
    """誰が見ても危ない形。"""

    # A string is looked for in the text; a function reads the command
    trigger: str | Callable[[str], bool]
    effect: str

    def found_in(self, command: str) -> bool:
        """``command`` にこの形があるか。"""
        if isinstance(self.trigger, str):
            return self.trigger in command
        return self.trigger(command)


DD_PROGRAMS = frozenset({"dd", "gdd", "dcfldd", "dc3dd"})
_DD_WORD = re.compile(r"(?<![\w.-])(?:g?dd|dcfldd|dc3dd)(?![\w.-])", re.IGNORECASE)
_XARGS_WORD = re.compile(r"(?<![\w.-])xargs(?![\w.-])", re.IGNORECASE)
# A dd word that is no file or tag name after one "<", or the end of any word before if= or of=
_DD_START = re.compile(
    r"(?<![\w.-])(?<!(?<!<)<)(?<!(?<!<)</)(?<!(?<!<)<\\/)(?:g?dd|dcfldd|dc3dd)"
    r"|dd(?=[ \t\\]+(?-i:if|of)=)",
    re.IGNORECASE,
)
# Whole option words with none of the characters below; nothing follows the loop, so a scan
# from a later dd word inside these options would end at the same place
_DD_OPTIONS = re.compile(r"(?:[ \t\\]+-[^\s\\=$`<>*?\[]*(?![^\s\\]))*")
# A word that may be an operand (name=), an expansion, a glob or a redirect
_DD_OPERAND = re.compile(r"[ \t\\]+(?:[^\s=$`<>\\*?\[]+=|[^\s=$`<>\\*?\[]*[$`<>*?\[])|[<>]")
_QUOTING = re.compile(r"[\\'\"]")
# A dd without of= and programs that only show what they read
_PLAIN_PROGRAMS = frozenset(
    {
        *("dd", "gdd", "od", "hexdump", "wc", "head", "tail", "cat", "strings", "cmp"),
        *("grep", "echo", "printf", "true", ":", "md5", "md5sum", "shasum"),
        *("sha1sum", "sha256sum", "sha512sum"),
    }
)
_PLAIN_OPS = frozenset({"|", ";", "&&", "||", "\n"})
# Programs that run nothing they are given: they show, look a name up or change directory
_INERT_PROGRAMS = (_PLAIN_PROGRAMS - DD_PROGRAMS) | frozenset(
    {"ls", "which", "type", "hash", "command", "egrep", "fgrep", "cd", "pwd"}
)
_INERT_KEYWORDS = frozenset({"if", "then", "elif", "else", "fi", "!"})
# A parameter whose expansion runs nothing
_PLAIN_PARAMETER = re.compile(r"\$(?:\w+|\{\w+\}|[?#$!@*-])", re.ASCII)
_PLAIN_NAME = re.compile(r"[\w.+][\w.+-]*", re.ASCII)
_Simple = tuple[list[str], list[tuple[str, str]]]
# A printf directive that stores the count of bytes printed so far in a variable
_PRINTF_SETS = re.compile(r"%[-+ #0'*\d.]*[hjlLtz]*n")
# An escape that the printf of zsh may turn into a percent sign before it reads the format
_PRINTF_CODE_POINT = re.compile(r"\\[uU]")
_GLOB_CHARS = re.compile(r"[*?[]")
_PLAIN_OPERAND = re.compile(r"([a-z]+)=.*", re.DOTALL)


def _dd_writes(command: str) -> bool:
    """dd の仲間を動かしうるコマンドのうち、標準の流れへ読むだけと分かる形のほかか。"""
    text = command.replace("\\\n", "")
    try:
        tokens = tokenize(command)
        names = [name for _, name, _, _, _ in _located_commands(command, Path("/"))]
    except (CommandTooComplex, OSError):
        # OSError: the reader may not look into the directory that a cd names
        bare = _QUOTING.sub("", text)
        return _DD_WORD.search(bare) is not None or _dd_call(text) or _dd_call(bare)
    if not _looks_like_dd(text, tokens, names):
        return False
    return tokens is None or not _plainly_reads(tokens)


def _looks_like_dd(text: str, tokens: list[Token] | None, names: list[str]) -> bool:
    """dd の仲間を動かしうるか（文字列の中も、引用を外した語も見る）。"""
    if any(_may_be(name, program) for name in names for program in DD_PROGRAMS):
        return True
    bare = _QUOTING.sub("", text)
    # A call written in a string runs only if a program of the line may run what it is given
    if (_dd_call(text) or _dd_call(bare)) and (tokens is None or not _runs_no_string(tokens)):
        return True
    if _DD_WORD.search(bare) is None:
        return False
    # A command the reader cannot read may run any dd; xargs may add operands it reads
    xargs = _XARGS_WORD.search(bare) or any(_may_be(name, "xargs") for name in names)
    return tokens is None or bool(xargs)


def _dd_call(text: str) -> bool:
    """dd の語の後に、オプションを挟んで、引数かリダイレクトになりうる語が続く所があるか。"""
    pos = 0
    while (start := _DD_START.search(text, pos)) is not None:
        options = _DD_OPTIONS.match(text, start.end())
        pos = options.end() if options else start.end()
        if _DD_OPERAND.match(text, pos):
            return True
    return False


def _simple_commands(tokens: list[Token]) -> list[_Simple] | None:
    """単純コマンドごとの語とリダイレクト（_PLAIN_OPS でつないだ物だけ。ほかの形は None）。"""
    found: list[_Simple] = [([], [])]
    i = 0
    while i < len(tokens):
        text, kind = tokens[i]
        if kind == "op" and text in _PLAIN_OPS:
            found.append(([], []))
        elif kind == "redirect" and i + 1 < len(tokens) and tokens[i + 1].kind == "word":
            i += 1
            found[-1][1].append((text, tokens[i].text))
        elif kind == "word":
            found[-1][0].append(text)
        else:
            return None
        i += 1
    return found


def _plainly_reads(tokens: list[Token]) -> bool:
    """dd（of= なし）と表示だけのコマンドを、展開もヒアドキュメントも書き込みも無くつないだ物か。"""
    simple = _simple_commands(tokens)
    if simple is None:
        return False
    for words, redirects in simple:
        if any("$" in word or "`" in word for word in words):
            return False
        if not all(_plain_redirect(op, target) for op, target in redirects):
            return False
        if not words:
            continue
        program, args = words[0], words[1:]
        if program not in _PLAIN_PROGRAMS:
            return False
        if program in ("dd", "gdd") and not all(_plain_operand(arg) for arg in args):
            return False
        if program == "printf" and not _plain_printf(args):
            return False
    return True


def _runs_no_string(tokens: list[Token]) -> bool:
    """どのコマンドも、渡された文字列を動かさないプログラム（表示・名前の照会・cd）か。"""
    simple = _simple_commands(tokens)
    if simple is None:
        return False
    for words, redirects in simple:
        if any(op in ("<<", "<<-") for op, _ in redirects):
            return False
        if not all(_plain_parameters(word) for word in (*words, *(t for _, t in redirects))):
            return False
        skip = next((k for k, word in enumerate(words) if word not in _INERT_KEYWORDS), len(words))
        if skip == len(words):
            continue
        program, args = words[skip], words[skip + 1 :]
        if program not in _INERT_PROGRAMS:
            return False
        if program == "printf" and not _plain_printf(args):
            return False
        if program == "command" and args[:1] not in (["-v"], ["-V"]):
            return False
        if program == "hash" and not all(_PLAIN_NAME.fullmatch(arg) for arg in args):
            return False
    return True


def _plain_parameters(word: str) -> bool:
    """語の展開が、何も動かさない変数の参照だけか。"""
    if "`" in word or "$(" in word:
        return False
    return "$" not in _PLAIN_PARAMETER.sub("", word)


def _plain_printf(args: list[str]) -> bool:
    """printf が変数に入れず、書式に展開もグロブも %n も無いか。"""
    # printf -v and a %n format may set BASH_CMDS or PATH, which pick the program that a
    # later word runs; a glob there may expand to a file named -v or %n
    if args[:1] == ["--"]:
        args = args[1:]
    elif args and args[0] != "-" and args[0].startswith("-"):
        return False
    form = args[0] if args else ""
    return not ("$" in form or _GLOB_CHARS.search(form) or _printf_sets(form))


def _printf_sets(form: str) -> bool:
    """printf の書式に、変数へ数を入れる %n か、% になりうる符号位置のエスケープがあるか。"""
    if _PRINTF_CODE_POINT.search(form):
        return True
    return _PRINTF_SETS.search(form.replace("%%", "")) is not None


def _plain_redirect(op: str, target: str) -> bool:
    """リダイレクトが入力（ヒアドキュメントを除く）か、標準の流れか、番号の写しか。"""
    if "$" in target or "`" in target:
        return False
    if op in ("<", "<<<"):
        return True
    if op in (">&", "<&"):
        return (target.isascii() and target.isdigit()) or target == "-"
    return op in (">", ">>", ">|", "&>", "&>>") and target in DEVICE_TARGETS


def _plain_operand(word: str) -> bool:
    """dd の引数が of= でない名前=値か、--help・--version か。"""
    if word in ("--help", "--version"):
        return True
    operand = _PLAIN_OPERAND.fullmatch(word)
    return operand is not None and operand.group(1) != "of"


def _may_be(name: str, program: str) -> bool:
    """コマンドの名前（グロブの名前も）が ``program`` になりうるか。"""
    if name == program:
        return True
    return any(c in name for c in "*?[") and may_match(program, name)


_HAZARDS: tuple[Hazard, ...] = (
    Hazard(
        "rm -rf /", "removes everything under the filesystem root and leaves the system unbootable"
    ),
    Hazard("rm -rf ~", "removes the whole home directory, including dotfiles and keys"),
    Hazard("rm -rf *", "removes every file and folder in the current directory"),
    Hazard("rm -rf .", "removes the current directory and everything below it"),
    Hazard("mkfs", "formats a device, erasing all data stored on it"),
    Hazard(_dd_writes, "copies raw bytes to its target and can overwrite a disk or partition"),
    Hazard("> /dev/sd", "writes directly to a disk device"),
    Hazard("chmod -R 777", "makes an entire tree readable and writable by every user"),
    Hazard("chmod -R 000", "strips all permissions from an entire tree"),
    Hazard(":(){ :|:& };:", "spawns processes without limit until the machine stops responding"),
)

_PASS = Verdict(kind="allow")


def _stop(reason: str) -> Verdict:
    return Verdict(kind="block", message=reason)


def _flag(message: str) -> Verdict:
    return Verdict(kind="warn", message=message)


def _tokens(command: str) -> list[str]:
    """シェルの単語に分ける。"""
    try:
        return shlex.split(command, comments=False, posix=True)
    except ValueError:
        return []


def _is_assignment(token: str) -> bool:
    """`NAME=value` の形か。"""
    name, sep, _ = token.partition("=")
    return (
        bool(sep)
        and bool(name)
        and (name[0].isalpha() or name[0] == "_")
        and all(ch.isalnum() or ch == "_" for ch in name)
    )


def leading_command(command: str) -> str:
    """先頭の `NAME=value` の前置を飛ばした、最初のコマンド語。"""
    for token in _tokens(command):
        if not _is_assignment(token):
            return token
    return ""


def _git_verb(command: str) -> str | None:
    """`git` の後ろでオプションを飛ばした最初の語（サブコマンド）。"""
    return _git_verb_of(command.split()[1:])


def _git_verb_of(words: list[str]) -> str | None:
    """git の引数から、オプション（値を取るものは値ごと）を飛ばした最初の語。"""
    i = 0
    while i < len(words):
        word = words[i]
        if not word.startswith("-"):
            return word
        i += 2 if word in GIT_OPTIONS_WITH_VALUE else 1
    return None


def _name(word: str) -> str:
    """文の先頭の語を、語彙と照らす形にする（POSIX は書かれたまま）。"""
    # POSIX で名前に直すと、置き場所（/usr/bin/cp）をシステムのパスに数え、引数の名前にも当たる
    host = current_host()
    return command_name(word, host) if host.is_windows else word


def _profile(command: str) -> CommandProfile | None:
    return _profile_of(_name(leading_command(command)))


def _profile_of(name: str) -> CommandProfile | None:
    """コマンドの名前の性質（Windows は Windows の語彙も見る）。"""
    profile = _PROFILES.get(name)
    if profile is None and current_host().is_windows:
        profile = _WINDOWS_PROFILES.get(name)
    return profile


def windows_shell(name: str) -> bool:
    """Windows で、``name`` が中を読めない入れ子のシェルか（POSIX は常に False）。"""
    return current_host().is_windows and name in WINDOWS_SHELLS


def windows_destructive(name: str) -> bool:
    """Windows で、``name`` が Windows の状態を変えるコマンドか（POSIX は常に False）。"""
    if not current_host().is_windows:
        return False
    profile = _WINDOWS_PROFILES.get(name)
    return profile is not None and profile.mutates


def exec_wrapper(name: str) -> bool:
    """``name`` が後ろの引数をコマンドとして起こす包みか（Windows は ``winpty`` も）。"""
    return name in _EXEC_WRAPPERS or name in extra_wrappers()


def _has_inplace_flag(command: str) -> bool:
    return _inplace(_tokens(command)[1:])


def _inplace(args: list[str]) -> bool:
    return any(t.startswith("-i") or t == "--in-place" for t in args)


def review_read_only(command: str, mode: PermissionMode) -> Verdict:
    """read-only モードで、状態を変えるコマンド・書き込みのリダイレクト・変更系の git を止める。"""
    if mode is not PermissionMode.READ_ONLY:
        return _PASS
    return _review_read_only(command, 0)


def _review_read_only(command: str, depth: int) -> Verdict:
    if depth > _MAX_NESTING:
        return _stop(_TOO_DEEP)
    commands = simple_commands(command)
    if commands is None:
        return _stop("could not parse command: unbalanced quotes")
    for privileged, name, args in commands:
        if privileged and not name:
            return _stop(
                "could not tell which command 'sudo' runs; read-only mode does not allow it"
            )
        verdict = _review_simple(name, args, depth)
        if verdict.kind != "allow":
            return verdict
    inner = list(_SUBSTITUTION.finditer(command))
    opened = command.count("<(") + command.count(">(") + command.count("$(")
    if opened > sum(1 for m in inner if m.group(1) is not None):
        return _stop(
            "could not parse a substitution like '<(…)' in this command; read-only mode does "
            "not allow it"
        )
    for match in inner:
        verdict = _review_read_only(match.group(1) or match.group(2) or "", depth + 1)
        if verdict.kind != "allow":
            return verdict
    try:
        redirects = list(iter_redirects(command))
    except ValueError as e:
        return _stop(f"could not parse command: {e}")
    for op, target in redirects:
        if op in _WRITING_REDIRECTS and target not in DEVICE_TARGETS:
            return _stop(
                f"the redirection '{op}' would write to a file; read-only mode does not allow it"
            )
    return _PASS


_TOO_DEEP = "the command nests other commands too deeply to check; read-only mode does not allow it"


def _review_simple(name: str, args: list[str], depth: int) -> Verdict:
    """単純コマンド 1 つ（``simple_commands`` が前置きを剥がした名前と引数）の read-only 検査。"""
    if depth > _MAX_NESTING:
        return _stop(_TOO_DEEP)
    if windows_shell(name):
        return _stop(
            f"'{name}' runs commands in another shell that cannot be checked; read-only mode "
            "does not allow it"
        )
    profile = _profile_of(name)
    if profile is not None and profile.mutates:
        if profile.kind in (CommandKind.MODIFY, CommandKind.DESTROY):
            return _stop(
                f"'{name}' writes to the filesystem; read-only mode allows only commands that "
                "leave files untouched"
            )
        return _stop(
            f"'{name}' changes system state (packages, services, processes or users); "
            "read-only mode does not allow it"
        )
    if deletes(name, args):
        return _stop(
            f"'{name}' deletes files here; read-only mode allows only commands that leave files "
            "untouched"
        )
    if name == "sed" and _inplace(args):
        return _stop(
            "sed -i rewrites the file in place; read-only mode does not allow it "
            "(drop -i to print to stdout instead)"
        )
    if name == "git":
        verb = _git_verb_of(args)
        if verb is not None and verb not in _GIT_READ_VERBS:
            return _stop(
                f"'git {verb}' changes the repository; read-only mode allows only git commands "
                "that read"
            )
    if name in _SHELLS and "-c" in args:
        at = args.index("-c") + 1
        return _review_read_only(args[at], depth + 1) if at < len(args) else _PASS
    if name == "eval":
        return _review_read_only(" ".join(args), depth + 1)
    if name == "find":
        for i, word in enumerate(args[:-1]):
            if word in _FIND_EXEC:
                verdict = _review_simple(command_name(args[i + 1]), args[i + 2 :], depth + 1)
                if verdict.kind != "allow":
                    return verdict
    if name == "arch":
        # arch runs only the command after its options; the words after it are its arguments
        start = arch_command_start(args)
        if start >= len(args):
            return _PASS
        if arch_picks_program(args):
            return _stop(
                f"{ARCH_PICKS_PROGRAM}; read-only mode does not allow it (add an architecture "
                "option such as -arm64)"
            )
        return _review_simple(command_name(args[start]), args[start + 1 :], depth + 1)
    if exec_wrapper(name) or name.startswith("-"):
        for i, word in enumerate(args):
            if word.startswith("-"):
                continue
            base = command_name(word)
            verdict = _review_simple(base, args[i + 1 :], depth + 1)
            if verdict.kind != "allow" or base in _RUNNERS or exec_wrapper(base):
                return verdict
    return _PASS


def hazard_warning(command: str) -> Verdict:
    """誰が見ても危ない形（root の削除・ディスクへの直書き・fork bomb …）を確認に回す。"""
    for hazard in _HAZARDS:
        if hazard.found_in(command):
            return _flag(f"This command {hazard.effect}. Check the target before allowing it.")
    first = _name(leading_command(command))
    profile = _profile_of(first)
    if profile is not None and profile.kind is CommandKind.DESTROY and first != "rm":
        return _flag(f"'{first}' destroys data by design; there is no undo once it runs.")
    if _is_recursive_forced_rm(command):
        return _flag(
            "rm with both -r and -f removes a whole tree without asking. "
            "Check that the path is the one you mean."
        )
    return _PASS


def _is_recursive_forced_rm(command: str) -> bool:
    """`rm` に再帰（-r / -R）と強制（-f）の旗が別々に付いているか。"""
    words = command.split()
    names = [_name(w) for w in words]
    if "rm" not in names:
        return False
    flags = [
        w for w in words[names.index("rm") + 1 :] if w.startswith("-") and not w.startswith("--")
    ]
    recursive = any(w.startswith(("-r", "-R")) for w in flags)
    forced = any(w.startswith("-f") for w in flags)
    return recursive and forced


def review_for_mode(command: str, mode: PermissionMode) -> Verdict:
    """モードごとの検査。"""
    if mode is PermissionMode.READ_ONLY:
        return review_read_only(command, mode)
    if mode is PermissionMode.WORKSPACE_WRITE:
        profile = _profile(command)
        if profile is not None and profile.mutates and _touches_system_path(command):
            first = _name(leading_command(command))
            return _flag(
                f"'{first}' targets a system path outside the workspace; this needs permission "
                "beyond workspace-write"
            )
    return _PASS


def _touches_system_path(command: str) -> bool:
    """コマンドの文がシステムのパスに触れているか（字句の手掛かり）。"""
    if any(p in command for p in _SYSTEM_PREFIXES):
        return True
    if not current_host().is_windows:
        return False
    text = command.replace("\\", "/").lower()
    return any(p in text for p in _windows_system_prefixes())


def _windows_system_prefixes() -> list[str]:
    """Windows のシステムのパスの書き方（小文字・``/`` 区切り・Git Bash の形と変数も）。"""
    # 変数は $name・${name}（${name:-x} なども）・%name% の書き方を見る
    names = ("systemroot", "windir", "programfiles", "programdata")
    prefixes = [form for name in names for form in (f"${name}", f"${{{name}", f"%{name}%")]
    for path in windows_system_dirs():
        drive, rest = ntpath.splitdrive(path)
        slashed = rest.replace("\\", "/").lower()
        prefixes.append(f"{drive.lower()}{slashed}")
        if len(drive) == 2 and drive[1] == ":":
            prefixes.append(f"/{drive[0].lower()}{slashed}")
    return prefixes


@dataclass(frozen=True)
class WindowsCommand:
    """文の中に見つけた、Windows の入れ子のシェルか状態を変えるコマンド。"""

    # complex は、読み切れない文（名前はない）
    kind: Literal["shell", "state", "complex"]
    name: str = ""


def windows_command(command: str, workspace: Path) -> WindowsCommand | None:
    """Windows で、文のどこかにある入れ子のシェルか状態を変えるコマンド（POSIX は ``None``）。"""
    if not current_host().is_windows:
        return None
    # 削除の守りと同じ範囲（包み・sh -c・eval・関数・シェルへの入力・置き換えの中）の名前を見る
    try:
        names = [found[1] for found in _located_commands(command, workspace)]
    except CommandTooComplex:
        return WindowsCommand("complex")
    for name in names:
        if windows_shell(name):
            return WindowsCommand("shell", name)
        if windows_destructive(name):
            return WindowsCommand("state", name)
    return None


def _windows_warning(found: WindowsCommand | None) -> Verdict:
    """Windows で、入れ子のシェルと Windows の状態を変えるコマンドを確認に回す（POSIX は通す）。"""
    if found is None:
        return _PASS
    if found.kind == "complex":
        return _flag(
            "the command is too complex to check for other shells and Windows commands. Check "
            "the whole command before allowing it."
        )
    if found.kind == "shell":
        return _flag(
            f"'{found.name}' runs commands in another shell that SATSUMAESTRO cannot check "
            "(deletion limits, workspace limits and read-only checks do not apply inside "
            "it). Check the whole command before allowing it."
        )
    return _flag(
        f"'{found.name}' changes Windows system state or files without the usual checks. "
        "Check the target before allowing it."
    )


def _windows_in_read_only(found: WindowsCommand | None, mode: PermissionMode) -> Verdict:
    """read-only で、文のどこかにある Windows のシェルと状態を変えるコマンドを止める。"""
    # read-only の検査が読まない所（シェルへの入力・env -S の中）にある名前も、同じ理由で止める
    if mode is not PermissionMode.READ_ONLY or found is None:
        return _PASS
    if found.kind == "complex":
        # 読み切れない文は、中にシェルやコマンドがあっても見えないので、確認に回さずに止める
        return _stop(
            "the command is too complex to check for other shells and Windows commands; "
            "read-only mode does not allow it"
        )
    return _review_simple(found.name, [], 0)


def review_sed(command: str, mode: PermissionMode) -> Verdict:
    """read-only モードで `sed -i`（その場で書き換える）を止める。"""
    if (
        mode is PermissionMode.READ_ONLY
        and _name(leading_command(command)) == "sed"
        and _has_inplace_flag(command)
    ):
        return _stop(
            "sed -i rewrites the file in place; read-only mode does not allow it "
            "(drop -i to print to stdout instead)"
        )
    return _PASS


def review_paths(command: str, workspace: Path) -> Verdict:
    """作業ディレクトリの外を指す手掛かり（`../` / `~/` / `$HOME`）を確認に回す。"""
    if "../" in command and str(workspace) not in command:
        return _flag(
            "the path climbs out of the current directory with '../'; make sure it still "
            "resolves inside the workspace"
        )
    if "~/" in command or "$HOME" in command:
        return _flag(
            "the command points at the home directory ('~/' or $HOME); make sure it stays "
            "inside the workspace scope"
        )
    return _PASS


def command_kind(command: str) -> CommandKind:
    """先頭のコマンド語から分類する（警告と診断のため）。"""
    first = _name(leading_command(command))
    if first == "sed":
        return CommandKind.MODIFY if _has_inplace_flag(command) else CommandKind.READ
    if first == "git":
        verb = _git_verb(command)
        return CommandKind.READ if verb is None or verb in _GIT_READ_VERBS else CommandKind.MODIFY
    profile = _profile_of(first)
    return profile.kind if profile is not None else CommandKind.UNKNOWN


def review_command(command: str, mode: PermissionMode, workspace: Path) -> Verdict:
    """全部の検査を順に掛け、最初に通らなかった結果を返す（全部通れば allow）。"""
    windows = windows_command(command, workspace)
    for verdict in (
        review_for_mode(command, mode),
        _windows_in_read_only(windows, mode),
        review_sed(command, mode),
        hazard_warning(command),
        _windows_warning(windows),
        review_paths(command, workspace),
    ):
        if verdict.kind != "allow":
            return verdict
    return _PASS
