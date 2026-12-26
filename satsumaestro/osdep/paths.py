"""パスの表し方と照らし方（モデルに見せる形・名前の同値・policy・MSYS・Windows の名前・LSP）。"""

from __future__ import annotations

import ntpath
import os
from collections.abc import Mapping, Sequence
from pathlib import Path, PurePath, PureWindowsPath
from typing import NamedTuple
from urllib.parse import unquote, urlparse

from satsumaestro.osdep.host import Host, current_host
from satsumaestro.osdep.shell_glob import may_match


def display(rel: PurePath) -> str:
    """モデルに見せるパス（どの OS でも ``/`` で区切る）。"""
    return rel.as_posix()


def names_component(relative: PurePath, name: str, root: Path | None = None) -> bool:
    """``relative`` の成分が ``name`` か（大小は区別せず、``root`` があれば同じ実体かも見る）。"""
    folded = name.casefold()
    if any(part.casefold() == folded for part in relative.parts):
        return True
    if root is None:
        return False
    here = str(root)
    for part in relative.parts:
        sibling = os.path.join(here, name)
        here = os.path.join(here, part)
        try:
            # たいていの親には ``name`` が無いので、先にそちらを見て 1 回の stat で次へ進む
            target = os.stat(sibling)
            if os.path.samestat(os.stat(here), target):
                return True
        except (OSError, ValueError):
            continue
    return False


def resolve_from(path: str, root: Path) -> Path | None:
    """``path`` を ``root`` 起点で解決した絶対パス（リンクも辿る。解決できなければ ``None``）。"""
    # 別の共有を指すパスは、触れるだけでそのサーバへ接続するので解決しない
    if foreign_share(path, root):
        return None
    try:
        candidate = Path(path)
        return (candidate if candidate.is_absolute() else root / candidate).resolve()
    except (OSError, ValueError, RuntimeError):
        return None


def rule_form(path: str, root: Path) -> str:
    """policy のパスの規則と照らす形（``root`` からの相対パス。外は絶対パス・区切りは ``/``）。"""
    resolved = resolve_from(path, root)
    if resolved is None:
        return path
    if resolved == root:
        return "."
    if resolved.is_relative_to(root):
        return resolved.relative_to(root).as_posix()
    head = _root_written_otherwise(resolved, root)
    if head is not None:
        return resolved.relative_to(head).as_posix()
    return resolved.as_posix()


def _root_written_otherwise(resolved: Path, root: Path) -> Path | None:
    """``resolved`` の先頭が ``root`` と同じ実体（大小などの書き方だけ違う）ならその先頭。"""
    if len(resolved.parts) < len(root.parts):
        return None
    head = Path(*resolved.parts[: len(root.parts)])
    try:
        return head if os.path.samestat(os.stat(head), os.stat(root)) else None
    except (OSError, ValueError):
        return None


def msys_to_windows(word: str, *, root: str | None, temp: str | None) -> str:
    """Git Bash（MSYS）が読む形の ``/`` 始まりのパスを Windows のパスにする（ほかはそのまま）。"""
    # /c/x はドライブ、/tmp は temp、/bin は root/usr/bin、//server/share は UNC、ほかは root の下。
    # /cygdrive/c と /mnt/c はドライブに写さない（Git for Windows も root の下と読む）。
    # root・temp が分からないときは、その形を書かれたまま返す
    if not word.startswith("/"):
        return word
    if word.startswith("//") and not word.startswith("///"):
        return str(PureWindowsPath(word))
    rest = _msys_parts(word)
    if rest and len(rest[0]) == 1 and rest[0].isalpha():
        return ntpath.join(f"{rest[0].upper()}:\\", *rest[1:])
    # /tmp のマウントは名前の大小を区別しない（/TMP も temp）。/bin は区別する
    if rest and rest[0].lower() == "tmp" and temp:
        return ntpath.join(temp, *rest[1:])
    if not root:
        return word
    if rest and rest[0] == "bin":
        rest = ["usr", *rest]
    return ntpath.join(root, *rest) if rest else root


def _msys_parts(word: str) -> list[str]:
    """``/`` 始まりの ``word`` を、根からの名前の列に畳む（``/`` の別名に来たら根に戻す）。"""
    # .. は字面で畳む。Git Bash は無い名前の後の .. を誤りにするが、検査を外さない側に読む
    parts: list[str] = []
    for name in word.split("/"):
        if name in ("", "."):
            continue
        if name == "..":
            if parts:
                parts.pop()
            continue
        parts.append(name)
        if _is_root_alias(parts):
            parts = []
    return parts


def _is_root_alias(parts: list[str]) -> bool:
    # 行き先が文字列から決まる /proc の下の別名だけ（/proc/self/cwd などは決まらない）
    if parts == ["proc", "cygdrive"]:
        return True
    if len(parts) != 3 or parts[0] != "proc" or parts[2] != "root":
        return False
    return parts[1] == "self" or _is_pid(parts[1])


def _is_pid(name: str) -> bool:
    return name.isascii() and name.isdigit()


class LinkRead(NamedTuple):
    """シェルがリンクを通して読むパスの読み方（``rest`` が None なら行き先を読めない）。"""

    rest: str | None
    here: bool


_GLOB_CHARS = frozenset("*?[")
# 開いているファイルへのリンク（/dev/fd は /proc/self/fd、ほかは /proc/self/fd/0〜2 を指す）
_OPEN_FILE_LINKS = ("stdin", "stdout", "stderr")


def shell_link(
    word: str, *, here: str | None = None, roots: Sequence[str] = (), host: Host | None = None
) -> LinkRead | None:
    """Git Bash が ``/proc``・``/dev/fd`` のリンクを通して読むパスの読み方（ほかは None）。"""
    # rest は読み替えた書き方。here が真なら、コマンドの動く場所（here）から読む（/proc/self/cwd）。
    # 偽なら、書かれていない場所から読む（/proc/<pid>/cwd）。roots はシェルが / と読む場所
    if not (host or current_host()).is_windows:
        return None
    text = word.replace("\\", "/")
    parts = _link_start(text, here, roots)
    if parts is None:
        return None
    names = [name for name in text.split("/") if name not in ("", ".")]
    for index, name in enumerate(names):
        # /dev/fd の先は、番号でも .. でも、リンクの先（/proc/self/fd）から辿る
        if _open_file_link([*parts, name]):
            return LinkRead(None, False)
        if name == "..":
            del parts[-1:]
            continue
        parts.append(name)
        rest = "/".join(names[index + 1 :])
        if _is_root_alias(parts):
            # / の別名を相対で通ったら、残りは根からのパス（/ で始まる書き方は host_path が写す）
            if not text.startswith("/"):
                return LinkRead(f"/{rest}", True)
            parts = []
            continue
        kind = _proc_link(parts)
        if kind == "unread":
            return LinkRead(None, False)
        if kind is not None:
            return LinkRead(rest or ".", kind == "here")
    return LinkRead(None, False) if _open_file_link(parts) else None


def shell_readings(
    word: str,
    *,
    here: str,
    roots: Sequence[str] = (),
    temp: str | None = None,
    host: Host | None = None,
) -> list[str]:
    """``here`` での相対の ``word`` を Git Bash が読み得る書き方（そのままか、根からの形）。"""
    # Git Bash は .. を自分の名前空間で畳む（/c/.. は /、/ の上は /）。根のすぐ下の名前は、相対で
    # 通ってもマウントと読む（根での c/x は C:\x、tmp/x は temp の x）。Windows の規則と答えが
    # 違い得るのは、場所の置き場所（ドライブ・シェルの根・/tmp）の外へ上がるときと、根を通るとき
    if not (host or current_host()).is_windows:
        return [word]
    if word.startswith(("/", "~")) or "$" in word or "\\" in word or ntpath.splitdrive(word)[0]:
        return [word]
    names = [name for name in word.split("/") if name not in ("", ".")]
    readings = [
        "/" + "/".join([*parts, *names]) if _leaves_its_mount(parts, names, floor) else word
        for parts, floor in _shell_views(here, roots, temp)
    ]
    return list(dict.fromkeys(readings)) or [word]


def shell_names(
    here: str, *, roots: Sequence[str] = (), temp: str | None = None, host: Host | None = None
) -> list[str]:
    """シェルが ``here`` を呼び得る名前（根からの形。リンクを通らない呼び方だけ）。"""
    # POSIX はパスそのまま。Git Bash は、マウント（/tmp・/bin）・根・ドライブからの呼び方のどれか
    if not (host or current_host()).is_windows:
        return [here]
    return ["/" + "/".join(parts) for parts, _ in _shell_views(here, roots, temp)]


def shell_cd_names(
    word: str,
    *,
    names: Sequence[str],
    roots: Sequence[str] = (),
    temp: str | None = None,
    host: Host | None = None,
) -> list[str]:
    """``names`` と呼ばれる場所での ``cd word`` の後に、シェルが自分の場所を呼ぶ名前。"""
    # cd は、今の場所の名前に word を継ぎ、.. を名前の上で畳んでから移る（リンク l の中からの ..
    # は l のある場所、/proc/cygdrive/.. は /proc）。ほかのコマンドと cd -P は、リンクの先から辿る。
    # グロブの名前は、何に当たっても 1 つの名前なので、そのまま畳む。変数と ~ は読まない
    windows = (host or current_host()).is_windows
    text = word.replace("\\", "/") if windows else word
    if "$" in text or text.startswith("~"):
        return []
    parts = text.split("/")
    if text.startswith("/"):
        # //server/share は別の機械の共有
        if windows and text.startswith("//") and not text.startswith("///"):
            return []
        starts: list[Sequence[str]] = [[]]
    elif windows and ntpath.splitdrive(text)[0]:
        # ドライブからの書き方は、その場所の呼び方のどれか（C:x は読まない）
        if not text.startswith(":/", 1):
            return []
        spot = ntpath.join(text[:2] + "\\", *_folded([], parts[1:]))
        return shell_names(spot, roots=roots, temp=temp, host=host)
    else:
        starts = [name.split("/") for name in names]
    found = ["/" + "/".join(_folded(start, parts)) for start in starts]
    return list(dict.fromkeys(found))


def _folded(start: Sequence[str], names: Sequence[str]) -> list[str]:
    """``start`` に ``names`` を継ぎ、``..`` を名前の上で畳んだ名前の列。"""
    parts = [name for name in start if name]
    for name in names:
        if name == "..":
            del parts[-1:]
        elif name not in ("", "."):
            parts.append(name)
    return parts


def _shell_views(here: str, roots: Sequence[str], temp: str | None) -> list[tuple[list[str], int]]:
    """``here`` をシェルが呼び得る名前の列と、その置き場所の深さ（マウントと、シェルの根）。"""
    # どの呼び方になるかは、そこへの移り方で決まるので、当たる物をすべて返す。順は、マウント
    # （/tmp、/bin）、根、ドライブ。先の読み方が、断る理由に出る
    spot = PureWindowsPath(here)
    views: list[tuple[list[str], int]] = []
    below = None if not temp else _below(spot, PureWindowsPath(temp))
    if below is not None:
        views.append((["tmp", *below], 1))
    for root in roots:
        top = PureWindowsPath(root)
        # 根の下の usr\bin は /bin とも呼ばれる（/bin からの .. は /usr でなく /）
        below = _below(spot, top / "usr" / "bin")
        if below is not None:
            views.append((["bin", *below], 1))
        below = _below(spot, top)
        if below is not None:
            views.append((below, 0))
    drive = spot.drive
    if len(drive) == 2 and drive[0].isalpha() and drive[1] == ":":
        views.append(([drive[0].lower(), *spot.parts[1:]], 1))
    return views


def _below(spot: PureWindowsPath, top: PureWindowsPath) -> list[str] | None:
    """``top`` から ``spot`` までの名前の列（``top`` の下でなければ None）。"""
    if spot == top or top in spot.parents:
        return list(spot.parts[len(top.parts) :])
    return None


def _leaves_its_mount(parts: list[str], names: list[str], floor: int) -> bool:
    """``parts`` から ``names`` をたどると、深さ ``floor`` の置き場所の上へ出るか、根を通るか。"""
    # 根（深さ 0）から下りる名前は、どれがマウントかを決めずに、根からの書き方にして読ませる
    # （/c・/tmp・/bin を写すのは msys_to_windows）。深さ 0 に居るのは、置き場所が根のときだけ
    depth = len(parts)
    for name in names:
        if name != "..":
            if depth == 0:
                return True
            depth += 1
        elif depth <= floor:
            return True
        else:
            depth -= 1
    return False


def _link_start(text: str, here: str | None, roots: Sequence[str]) -> list[str] | None:
    """リンクを探し始める所の、シェルの根からの名前の列（リンクに届かない書き方なら None）。"""
    if text.startswith("/"):
        # //server/share は別の機械の共有
        return None if text.startswith("//") and not text.startswith("///") else []
    # 相対の書き方がリンクに届くのは、場所がシェルの根の下（/・/proc・/dev など）のときだけ
    if not here or text.startswith("~") or "$" in text or ntpath.splitdrive(text)[0]:
        return None
    spot = PureWindowsPath(here)
    return next((b for r in roots if (b := _below(spot, PureWindowsPath(r))) is not None), None)


def _proc_link(parts: list[str]) -> str | None:
    """``/proc`` の下の ``parts`` が通るリンクの種類（here・elsewhere・unread か None）。"""
    if len(parts) < 2 or not _may_be(parts[0], "proc"):
        return None
    # 行き先を読むのは、名前がそのまま書いてあるときだけ（大小の違いとグロブは読めない側に倒す）
    sure = parts[0] == "proc" and not any(_GLOB_CHARS & set(part) for part in parts[1:3])
    if len(parts) == 2:
        return None if sure else "unread"
    if sure and len(parts) == 3 and parts[2] == "cwd":
        if parts[1] == "self":
            return "here"
        if _is_pid(parts[1]):
            return "elsewhere"
    return "unread"


def _open_file_link(parts: list[str]) -> bool:
    """``parts`` が、開いているファイルへのリンク（``/dev/stdin`` など）か、``/dev/fd`` の先か。"""
    if len(parts) < 2 or not _may_be(parts[0], "dev"):
        return False
    if any(_may_be(parts[1], name) for name in _OPEN_FILE_LINKS):
        return True
    return len(parts) >= 3 and _may_be(parts[1], "fd")


def _may_be(part: str, name: str) -> bool:
    """名前 ``part``（グロブでもよい）が ``name`` を指し得るか（大小は区別しない）。"""
    folded = part.casefold()
    if _GLOB_CHARS & set(part):
        return may_match(name, folded)
    return folded == name


def foreign_share(path: str | PurePath, root: str | PurePath, host: Host | None = None) -> bool:
    """Windows で ``path`` が ``root`` と別の共有（かデバイス）を指す ``\\\\`` 始まりのパスか。"""
    # UNC のパスは触れる（resolve・stat・glob）だけで、そのサーバへ利用者の認証を送る
    if not (host or current_host()).is_windows:
        return False
    drive = ntpath.splitdrive(str(path).replace("/", "\\"))[0]
    if not drive.startswith("\\\\"):
        return False
    own = ntpath.splitdrive(str(root).replace("/", "\\"))[0]
    return drive.lower() != own.lower()


def windows_anchored(word: str, host: Host | None = None) -> bool:
    """Windows の bash が CDPATH から探さない書き方（ドライブつきか ``\\`` 始まりなど）か。"""
    if not (host or current_host()).is_windows:
        return False
    return bool(ntpath.splitdrive(word)[0]) or word.startswith(("\\", ".\\", "..\\"))


# Windows のシステムの置き場所（環境変数と、無いときの既定）
_WINDOWS_SYSTEM_DIRS = (
    ("SystemRoot", "C:\\Windows"),
    ("ProgramFiles", "C:\\Program Files"),
    ("ProgramFiles(x86)", "C:\\Program Files (x86)"),
    ("ProgramData", "C:\\ProgramData"),
)


def windows_system_dirs(environ: Mapping[str, str] | None = None) -> list[str]:
    """Windows のシステムの置き場所（``C:\\Windows``・``C:\\Program Files`` など）。"""
    # 環境変数を見て、無ければ既定の場所にする。ドライブの無い値は外す
    env = os.environ if environ is None else environ
    dirs: list[str] = []
    for var, default in _WINDOWS_SYSTEM_DIRS:
        value = env.get(var) or default
        if ntpath.splitdrive(value)[0]:
            dirs.append(value)
    return dirs


# 拡張子が付いても同じ（NUL.txt）。上付きの数字（COM¹）も予約名
_RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"}
    | {f"{dev}{n}" for dev in ("COM", "LPT") for n in (*"0123456789", "¹", "²", "³")}
)


def windows_path_problem(path: str) -> str | None:
    """Windows で書いた名前と別の物を指すパスなら、その理由（モデルへ返す英語）。"""
    # 文字列だけを見る（どの OS でも同じ答え）。区切りは \ と / のどちらでもよい
    p = path.replace("/", "\\")
    if p.startswith(("\\\\?\\", "\\\\.\\")):
        return "the \\\\?\\ and \\\\.\\ prefixes are not accepted"
    drive, rest = ntpath.splitdrive(p)
    if drive and not drive.startswith("\\\\") and not rest.startswith("\\"):
        return (
            "a drive-relative path (C:x) is not accepted; write C:\\x or a workspace-relative path"
        )
    if not drive and rest.startswith("\\"):
        return (
            "a path from the drive root (\\x) is not accepted; write the drive (C:\\x) or a "
            "workspace-relative path"
        )
    if ":" in rest:
        return "':' names an alternate data stream on Windows"
    for part in rest.split("\\"):
        if part in ("", ".", ".."):
            continue
        if part[-1] in ". ":
            return f"the name {part!r} ends with a dot or a space, which Windows drops"
        if part.split(".")[0].rstrip(" ").upper() in _RESERVED_NAMES:
            return f"{part!r} is a reserved device name on Windows"
    return None


def same_file_uri(uri: str, host: Host | None = None) -> str:
    """LSP のサーバが返した ``file:`` URI を、こちらが送った形（``Path.as_uri()``）にそろえる。"""
    # Windows のサーバ（pyright など）は file:///c%3A/x と送り、こちらは file:///C:/x で送る
    if not (host or current_host()).is_windows:
        return uri
    path = uri_to_path(uri, host)
    if path == uri:
        return uri
    try:
        return PureWindowsPath(path).as_uri()
    except ValueError:
        return uri


def uri_to_path(uri: str, host: Host | None = None) -> str:
    """LSP の ``file:`` URI をパスにする（ほかのスキームは URI のまま）。"""
    parsed = urlparse(uri)
    if parsed.scheme != "file":
        return uri
    path = unquote(parsed.path)
    if not (host or current_host()).is_windows:
        return path
    # サーバによってはドライブ文字を小文字で送る。ホスト名つきは UNC パスにする
    if parsed.netloc and parsed.netloc != "localhost":
        return str(PureWindowsPath(f"//{parsed.netloc}{path}"))
    if len(path) >= 3 and path[0] == "/" and path[1].isalpha() and path[2] == ":":
        path = path[1].upper() + path[2:]
    return str(PureWindowsPath(path))
