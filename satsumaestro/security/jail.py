"""ワークスペース jail。"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

from satsumaestro.osdep.host import Host, current_host
from satsumaestro.osdep.paths import foreign_share, windows_path_problem
from satsumaestro.osdep.shell import host_path
from satsumaestro.util.errors import PathEscapeError, StateDirError, UnusablePathError
from satsumaestro.util.paths import AGENT_DIRNAME, in_state_dir

_NUL = chr(0)

PATH_ESCAPE_PREFIX = "path escape: "
OUTSIDE_WORKSPACE = "not under the workspace:"
STATE_DIR_HIDDEN = (
    f"{AGENT_DIRNAME}/ holds this agent's own state (past sessions, plans, settings) "
    "and is not accessible:"
)
STATE_DIR_UNDELETABLE = f"{AGENT_DIRNAME}/ holds this agent's own state and is not deletable:"


class WorkspaceJail:
    """ファイル操作を ``root`` 配下に限定する jail。"""

    def __init__(
        self, root: Path, *, visible_state: Iterable[str | Path] = (), host: Host | None = None
    ) -> None:
        self._host = host
        self.root = root.resolve()
        self._visible_state = frozenset(self._absolute(v) for v in visible_state)

    def written_form(self, p: str) -> str:
        """モデルが書いたパスを、この OS で解決する前の形にする（POSIX は書かれたまま）。"""
        # Windows は MSYS の形を写し、別の共有と書いた名前と別の物を指すパスを断る。
        # jail を通さずにパスを組む呼び出し（delete_path の対象）も、先にこれを通す
        if not (self._host or current_host()).is_windows:
            return p
        return self._usable(host_path(p), p)

    def _usable(self, raw: str, written: str | Path) -> str:
        """Windows で、解決してよいパスなら ``raw`` を返す（``written`` は文に載せる元の形）。"""
        # 名前の検査が先（\\?\C:\x は別の共有にも見えるが、理由は使えない名前の方）。
        # どちらも文字列だけを見るので、UNC のパスに触れない
        checked = _checked_on_windows(raw, written)
        if foreign_share(checked, self.root, self._host):
            raise self._outside(written)
        return checked

    def _outside(self, p: str | Path) -> PathEscapeError:
        return PathEscapeError(
            f"{OUTSIDE_WORKSPACE} {p} (the workspace is {self.root}). If the user asked for "
            "this location, tell them it is outside the workspace (satsumaestro has to be "
            "started in that directory, or with --cwd) instead of writing somewhere else."
        )

    def _absolute(self, p: str | Path) -> Path:
        if (self._host or current_host()).is_windows:
            # 組み立て済みの Path は MSYS の形ではない（文字列にすると / が \ に変わる）
            p = self.written_form(p) if isinstance(p, str) else self._usable(str(p), p)
        candidate = Path(p)
        try:
            if candidate.is_absolute():
                return candidate.resolve()
            return (self.root / candidate).resolve()
        except ValueError as e:
            raise PathEscapeError(f"path cannot be resolved: {p!r} ({e})") from e

    def hides(self, p: str | Path) -> bool:
        """``p`` がエージェントの状態ディレクトリとして隠す対象か。"""
        try:
            cand = self._absolute(p)
        except PathEscapeError:
            return False
        if not cand.is_relative_to(self.root):
            return False
        hidden = in_state_dir(cand.relative_to(self.root), self.root)
        return hidden and cand not in self._visible_state

    def resolve(self, p: str | Path, *, allow_hidden: bool = False) -> Path:
        """``p`` を絶対パスへ解決し、jail 内であることを保証して返す。"""
        cand = self._absolute(p)
        if cand != self.root and not cand.is_relative_to(self.root):
            raise self._outside(p)
        if not allow_hidden and self.hides(cand):
            raise StateDirError(f"{STATE_DIR_HIDDEN} {p}")
        return cand

    def is_inside(self, p: str | Path) -> bool:
        """``p`` が jail 内なら ``True``。"""
        try:
            self.resolve(p)
        except PathEscapeError:
            return False
        return True


def _checked_on_windows(raw: str, written: str | Path) -> str:
    """Windows で使えないパスを断り、使えれば ``raw`` を返す。"""
    if _NUL in raw:
        # Windows の resolve() は NUL 文字を通す（POSIX は ValueError）。開くときに落ちる前に断る
        raise PathEscapeError(f"path cannot be resolved: {written!r} (embedded null character)")
    problem = windows_path_problem(raw)
    if problem is not None:
        raise UnusablePathError(f"path not usable on Windows: {written} ({problem})")
    return raw
