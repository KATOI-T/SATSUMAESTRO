"""OS で変わる書き方が ``satsumaestro/osdep`` の外に増えていないか（ソースを AST で読む）。"""

from __future__ import annotations

import ast
from functools import cache
from pathlib import Path

import pytest

PACKAGE = Path(__file__).resolve().parents[1] / "satsumaestro"
OSDEP = PACKAGE / "osdep"

# 子の起動・停止で、OS ごとに書き方が変わるもの（osdep.process・osdep.shell を使う）
FORBIDDEN = {
    "start_new_session=",
    "preexec_fn=",
    "creationflags=",
    "shell=True",
    ".killpg",
    ".getpgid",
    ".setsid",
    ".setpgid",
    ".SIGKILL",
    ".create_subprocess_shell",
    "'/bin/sh'",
}

# まだ osdep に移していない呼び出しと、それが残っているファイル。移したら外す
PENDING = {
    ".geteuid": {"security/deletion_guard.py"},
    "shutil.which": {"evals/agents.py", "util/install.py"},
    # 構文検査の一時ファイルに書くだけ（利用者のファイルではない）
    "tools: .write_text": {"tools/syntax_check.py"},
}


def os_specific_uses(source: str, *, in_tools: bool = False) -> set[str]:
    """``source`` に出てくる、OS で書き方が変わる呼び出しの名前。"""
    found: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call):
            for kw in node.keywords:
                if kw.arg == "shell":
                    if isinstance(kw.value, ast.Constant) and kw.value.value is True:
                        found.add("shell=True")
                elif kw.arg is not None:
                    found.add(f"{kw.arg}=")
        elif isinstance(node, ast.Attribute):
            found.add(f".{node.attr}")
            if isinstance(node.value, ast.Name):
                found.add(f"{node.value.id}.{node.attr}")
            if in_tools and node.attr in ("write_text", "rmtree"):
                found.add(f"tools: .{node.attr}")
        elif isinstance(node, ast.ImportFrom):
            found.update(f".{alias.name}" for alias in node.names)
            found.update(f"{node.module}.{alias.name}" for alias in node.names)
        elif isinstance(node, ast.Constant) and node.value == "/bin/sh":
            found.add("'/bin/sh'")
    return found


@cache
def uses_outside_osdep(package: Path = PACKAGE) -> dict[str, set[str]]:
    """``package`` の ``osdep`` 以外のファイルで、名前ごとに、それを使っているファイル。"""
    uses: dict[str, set[str]] = {}
    for path in sorted(package.rglob("*.py")):
        if package / "osdep" in path.parents:
            continue
        rel = path.relative_to(package).as_posix()
        source = path.read_text(encoding="utf-8")
        for name in os_specific_uses(source, in_tools=rel.startswith("tools/")):
            uses.setdefault(name, set()).add(rel)
    return uses


def test_the_check_sees_calls_and_ignores_prose() -> None:
    source = '''
"""docstring が /bin/sh や start_new_session=True や os.killpg に触れても数えない。"""
import os, shutil, subprocess
from os import getpgid

def run(cmd):
    subprocess.Popen(cmd, shell=True, start_new_session=True)
    subprocess.run(["/bin/sh", "-c", cmd], shell=False)
    os.killpg(1, 9)
    return shutil.which("git"), "run it with /bin/sh from the root"
'''
    found = os_specific_uses(source)
    assert {"shell=True", "start_new_session=", ".killpg", ".getpgid", "'/bin/sh'"} <= found
    assert "shutil.which" in found
    assert os_specific_uses('"""os.killpg と shell=True の話。"""\nx = "uses /bin/sh"\n') == set()


def test_the_scan_names_the_file_and_skips_osdep(tmp_path: Path) -> None:
    line = "import subprocess\nsubprocess.Popen(['x'], start_new_session=True)\n"
    for rel in ("osdep/process.py", "tools/bad.py", "util/fine.py"):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text("x = 1\n" if "fine" in rel else line, encoding="utf-8")
    assert uses_outside_osdep(tmp_path)["start_new_session="] == {"tools/bad.py"}


def imported_modules(node: ast.AST, package: str) -> list[str]:
    """``node`` が読むモジュールの名前（相対 import は ``package`` から解く）。"""
    if isinstance(node, ast.Import):
        return [alias.name for alias in node.names]
    if not isinstance(node, ast.ImportFrom):
        return []
    if node.level == 0:
        return [node.module] if node.module else []
    base = package.rsplit(".", node.level - 1)[0]
    if node.module:
        return [f"{base}.{node.module}"]
    return [f"{base}.{alias.name}" for alias in node.names]


def imports_outside_osdep(source: str) -> list[str]:
    """osdep の中の ``source`` が読む、osdep の外の satsumaestro のモジュール。"""
    found: list[str] = []
    for node in ast.walk(ast.parse(source)):
        for name in imported_modules(node, "satsumaestro.osdep"):
            inside = name == "satsumaestro.osdep" or name.startswith("satsumaestro.osdep.")
            if name.split(".")[0] == "satsumaestro" and not inside:
                found.append(name)
    return found


def test_the_import_check_resolves_relative_imports() -> None:
    source = (
        "from . import host\n"
        "from .shell import Shell\n"
        "from ..security import deletion_guard\n"
        "from .. import util\n"
        "import satsumaestro.config\n"
        "from satsumaestro.osdep.host import Host\n"
    )
    assert imports_outside_osdep(source) == [
        "satsumaestro.security",
        "satsumaestro.util",
        "satsumaestro.config",
    ]


def test_osdep_depends_only_on_itself() -> None:
    # osdep は土台の部品。上の層を読むと import の輪ができ、OS の分岐が外へ漏れる
    outside = [
        f"{path.name}: {name}"
        for path in sorted(OSDEP.glob("*.py"))
        for name in imports_outside_osdep(path.read_text(encoding="utf-8"))
    ]
    assert outside == []


@pytest.mark.parametrize("name", sorted(FORBIDDEN))
def test_os_specific_process_calls_stay_in_osdep(name: str) -> None:
    found = uses_outside_osdep().get(name, set())
    assert found == set(), f"{name}: start and stop children through satsumaestro.osdep"


@pytest.mark.parametrize("name", sorted(PENDING))
def test_calls_not_yet_moved_are_only_where_listed(name: str) -> None:
    assert uses_outside_osdep().get(name, set()) == PENDING[name]


def test_tools_delete_through_osdep() -> None:
    # 利用者のファイルを消すツールは osdep.files を通す（Windows のジャンクション・読み取り専用）
    assert uses_outside_osdep().get("tools: .rmtree", set()) == set()


_SPAWN_KWARGS = frozenset({"isolate_kwargs", "foreground_kwargs"})


def adoption_gap(source: str) -> int:
    """``source`` で、切り離して起こす引数を作る呼び出しの数から ``adopt`` の呼び出しの数を引く。"""
    spawns = adopts = 0
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", None)
        spawns += name in _SPAWN_KWARGS
        adopts += name == "adopt"
    return spawns - adopts


def test_the_adoption_check_counts_calls_not_imports() -> None:
    imported_only = (
        "from satsumaestro.osdep.process import adopt, isolate_kwargs\n"
        "async def run(spawn):\n"
        "    proc = await spawn(**isolate_kwargs())\n"
    )
    assert adoption_gap(imported_only) == 1
    assert adoption_gap(imported_only + "    adopt(proc)\n") == 0
    assert adoption_gap(imported_only + "    process.adopt(proc)\n") == 0


def test_isolated_children_are_adopted() -> None:
    # Windows は止めて起こすので、起こした直後に adopt しないと子が動かない（孫も Job に入らない）
    uses = uses_outside_osdep()
    spawners = uses.get(".isolate_kwargs", set()) | uses.get(".foreground_kwargs", set())
    gaps = {rel: adoption_gap((PACKAGE / rel).read_text(encoding="utf-8")) for rel in spawners}
    assert spawners and all(gap <= 0 for gap in gaps.values()), gaps
