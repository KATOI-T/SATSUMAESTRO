"""read_file の行番号を、編集・書き込みの本文に写したときは外す。"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from rich.console import Console

from satsumaestro.cli import render
from satsumaestro.cli.render import action_preview, change_preview
from satsumaestro.cli.repl import InteractivePrompter
from satsumaestro.config.models import HookConfig, RuntimeConfig
from satsumaestro.engine.events import MessageStop, TextDelta, ToolUse
from satsumaestro.engine.runtime import ConversationRuntime
from satsumaestro.engine.turn import PermissionDetail
from satsumaestro.evals.models import TaskResult
from satsumaestro.hooks.runner import HookRunner
from satsumaestro.prompt.builder import SystemPromptBuilder
from satsumaestro.security.enforcer import PermissionMode
from satsumaestro.security.policy import default_policy
from satsumaestro.session.store import JSONLSessionStore, new_session
from satsumaestro.tools import default_registry, edit_match
from satsumaestro.tools.base import ToolContext
from satsumaestro.tools.builtins.append_file import AppendFile
from satsumaestro.tools.builtins.edit_file import EditFile
from satsumaestro.tools.builtins.grep_search import GrepSearch
from satsumaestro.tools.builtins.read_file import (
    FLAG_LINE_NUMBERS,
    ReadFile,
    file_line_count,
    number_lines,
    shown_range,
    strip_line_numbers,
)
from satsumaestro.tools.builtins.write_file import WriteFile
from tests.fixtures.mock_provider import SequencedMockProvider

_SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "eval_ab_summary.py"

SOURCE = "def total(xs):\n    s = 0\n    for x in xs:\n        s += x\n    return s\n"


def test_numbers_are_removed_only_when_every_line_has_the_next_one() -> None:
    copied = number_lines(["    s = 0\n", "    for x in xs:\n"], 2)
    assert strip_line_numbers(copied, exact=True) == "    s = 0\n    for x in xs:\n"
    # 空行の後ろのタブを落とした形も番号の写しと見る。
    assert strip_line_numbers("    12\tif x:\n    13\n    14\t    y()", exact=True) == (
        "if x:\n\n    y()"
    )
    assert strip_line_numbers("     1\ta\n\n", exact=True) == "a\n\n"  # 末尾の空行は残す
    assert strip_line_numbers("     2\ta\n     4\tb", exact=True) is None  # 続いていない
    assert strip_line_numbers("     2\ta\nb", exact=True) is None  # 番号の無い行がある
    assert strip_line_numbers("1\n2\n3\n", exact=False) is None  # 数字だけのファイル
    assert strip_line_numbers("", exact=False) is None
    # 外すと空行しか残らない本文は写しと見ない（空の old で全文字に一致させない）。
    assert strip_line_numbers("     2\t", exact=True) is None
    assert strip_line_numbers("     2\n     3\t", exact=True) is None
    # 数字の長い列は int() に渡さない（4300 桁を超えると ValueError）。
    assert strip_line_numbers("7" * 5000 + "\n", exact=False) is None
    # 範囲読みの結果を丸ごと写したときは、末尾の案内の行も落とす。
    shown = number_lines(["a = 1\n", "b = 2\n"], 1) + (
        "[read_file: showing lines 1-2 of 3. To read on, use offset=3.]"
    )
    assert strip_line_numbers(shown, exact=True) == "a = 1\nb = 2\n"


def test_tab_separated_ids_are_kept_unless_the_numbers_have_the_read_file_width() -> None:
    rows = "1\tAlice\n2\tBob\n"
    assert strip_line_numbers(rows, exact=True) is None
    assert strip_line_numbers(rows, exact=False) == "Alice\nBob\n"


async def test_edit_file_matches_old_copied_with_line_numbers(tool_ctx: ToolContext) -> None:
    (tool_ctx.workspace_root / "t.py").write_text(SOURCE, encoding="utf-8")
    shown = (await ReadFile().run(ReadFile.Input(path="t.py"), tool_ctx)).output
    old = "".join(shown.splitlines(keepends=True)[1:3]).rstrip("\n")
    assert old == "     2\t    s = 0\n     3\t    for x in xs:"
    # new の番号も外す。番号の無い行（足した行）はそのまま。
    new = "     2\t    s = 0\n    xs = list(xs)\n     3\t    for x in xs:"
    res = await EditFile().run(EditFile.Input(path="t.py", old=old, new=new), tool_ctx)
    assert not res.is_error, res.output
    assert res.flags == [FLAG_LINE_NUMBERS]
    assert "started with a read_file line number and a tab" in res.output
    assert (tool_ctx.workspace_root / "t.py").read_text(encoding="utf-8") == (
        "def total(xs):\n    s = 0\n    xs = list(xs)\n    for x in xs:\n        s += x\n"
        "    return s\n"
    )


async def test_an_unmatched_numbered_old_is_reported_without_its_numbers(
    tool_ctx: ToolContext,
) -> None:
    (tool_ctx.workspace_root / "t.py").write_text(SOURCE, encoding="utf-8")
    old = "     2\t    s = 1"
    res = await EditFile().run(
        EditFile.Input(path="t.py", old=old, new="     2\t    s = 2"), tool_ctx
    )
    assert res.is_error
    assert res.flags == [edit_match.FLAG_MISMATCH, FLAG_LINE_NUMBERS]
    assert "started with a read_file line number and a tab" in res.output
    assert "     2\t" not in res.output.split("\nnote:")[0]


async def test_an_old_that_is_only_numbers_does_not_touch_the_file(tool_ctx: ToolContext) -> None:
    path = tool_ctx.workspace_root / "notes.md"
    path.write_text("# Title\n\nbeta\n", encoding="utf-8")
    # 空行の番号だけ: 外すと空の old になるので外さず、不一致で返す。
    res = await EditFile().run(
        EditFile.Input(path="notes.md", old="     2\t", new="     2\tintro", replace_all=True),
        tool_ctx,
    )
    assert res.is_error and res.flags == [edit_match.FLAG_MISMATCH]
    # 番号だけを消そうとした: 外すと old と new が同じなので書き込まない。
    res = await EditFile().run(
        EditFile.Input(path="notes.md", old="     3\tbeta", new="beta"), tool_ctx
    )
    assert res.is_error and res.flags == [edit_match.FLAG_MISMATCH, FLAG_LINE_NUMBERS]
    assert "old and new are the same" in res.output
    assert path.read_text(encoding="utf-8") == "# Title\n\nbeta\n"


async def test_new_keeps_blank_lines_and_the_rows_the_model_added(tool_ctx: ToolContext) -> None:
    root = tool_ctx.workspace_root
    (root / "a.js").write_text("function f(x) {\n  if (x) {\n\n    y();\n  }\n}\n", "utf-8")
    old = "     2\t  if (x) {\n     3\n     4\t    y();"
    new = "     2\t  if (x) {\n     3\n     4\t    z();"
    res = await EditFile().run(EditFile.Input(path="a.js", old=old, new=new), tool_ctx)
    assert not res.is_error, res.output
    assert (root / "a.js").read_text(encoding="utf-8") == (
        "function f(x) {\n  if (x) {\n\n    z();\n  }\n}\n"
    )
    # 足した行の頭の数字（タブ区切りの id）は read_file の形でないので残す。
    (root / "ids.tsv").write_text("id\tname\n1\tAlice\n2\tBob\n", encoding="utf-8")
    res = await EditFile().run(
        EditFile.Input(path="ids.tsv", old="     3\t2\tBob", new="     3\t2\tBob\n3\tCarol"),
        tool_ctx,
    )
    assert res.flags == [FLAG_LINE_NUMBERS]
    assert (root / "ids.tsv").read_text(encoding="utf-8") == (
        "id\tname\n1\tAlice\n2\tBob\n3\tCarol\n"
    )


async def test_numbers_in_another_shape_are_removed_only_where_they_point(
    tool_ctx: ToolContext,
) -> None:
    root = tool_ctx.workspace_root
    (root / "t.py").write_text(SOURCE, encoding="utf-8")
    # 1 行目の字下げを詰めた写し。外した本文が 2 行目の頭から一致するので外す。
    old = "2\t    s = 0\n     3\t    for x in xs:"
    new = "2\t    s = 1\n     3\t    for x in xs:"
    res = await EditFile().run(EditFile.Input(path="t.py", old=old, new=new), tool_ctx)
    assert res.flags == [FLAG_LINE_NUMBERS], res.output
    assert "    s = 1\n" in (root / "t.py").read_text(encoding="utf-8")
    # タブ区切りの id の列。外した「Bob」は 3 行目の頭でないので外さず、不一致で返す。
    (root / "ids.tsv").write_text("id\tname\n1\tAlice\n2\tBob\n", encoding="utf-8")
    res = await EditFile().run(
        EditFile.Input(path="ids.tsv", old="3\tBob", new="3\tRobert"), tool_ctx
    )
    assert res.is_error and res.flags == [edit_match.FLAG_MISMATCH]
    assert (root / "ids.tsv").read_text(encoding="utf-8") == "id\tname\n1\tAlice\n2\tBob\n"


async def test_an_old_that_matches_as_written_is_left_alone(tool_ctx: ToolContext) -> None:
    (tool_ctx.workspace_root / "ids.tsv").write_text("1\tAlice\n2\tBob\n", encoding="utf-8")
    res = await EditFile().run(
        EditFile.Input(path="ids.tsv", old="1\tAlice", new="1\tAlicia"), tool_ctx
    )
    assert not res.is_error and FLAG_LINE_NUMBERS not in res.flags
    assert (tool_ctx.workspace_root / "ids.tsv").read_text(encoding="utf-8") == (
        "1\tAlicia\n2\tBob\n"
    )


async def test_write_and_append_remove_copied_line_numbers(tool_ctx: ToolContext) -> None:
    root = tool_ctx.workspace_root
    (root / "src.py").write_text(SOURCE, encoding="utf-8")
    shown = (await ReadFile().run(ReadFile.Input(path="src.py"), tool_ctx)).output
    res = await WriteFile().run(WriteFile.Input(path="copy.py", content=shown), tool_ctx)
    assert res.flags == [FLAG_LINE_NUMBERS] and "line number" in res.output
    assert (root / "copy.py").read_text(encoding="utf-8") == SOURCE
    more = number_lines(["\n", "print(total([1]))\n"], 6)
    res = await AppendFile().run(AppendFile.Input(path="copy.py", content=more), tool_ctx)
    assert res.flags == [FLAG_LINE_NUMBERS]
    assert (root / "copy.py").read_text(encoding="utf-8") == SOURCE + "\nprint(total([1]))\n"


async def test_tab_separated_data_is_written_as_given(tool_ctx: ToolContext) -> None:
    rows = "1\tAlice\n2\tBob\n"
    res = await WriteFile().run(WriteFile.Input(path="ids.tsv", content=rows), tool_ctx)
    assert FLAG_LINE_NUMBERS not in res.flags
    assert (tool_ctx.workspace_root / "ids.tsv").read_text(encoding="utf-8") == rows
    digits = "7" * 5000 + "\n"
    res = await WriteFile().run(WriteFile.Input(path="n.txt", content=digits), tool_ctx)
    assert not res.is_error
    assert (tool_ctx.workspace_root / "n.txt").read_text(encoding="utf-8") == digits


async def test_grep_numbers_lines_like_read_file(tool_ctx: ToolContext) -> None:
    (tool_ctx.workspace_root / "ff.py").write_text(
        "a = 1\n\x0c\nb = 2\nneedle = 3\nx\u2028y\nneedle2 = 4\n", encoding="utf-8"
    )
    files = await GrepSearch().run(
        GrepSearch.Input(pattern="needle2", output_mode="files_with_matches"), tool_ctx
    )
    content = await GrepSearch().run(GrepSearch.Input(pattern="needle"), tool_ctx)
    assert files.output == "ff.py:6:needle2 = 4"
    assert content.output.splitlines() == ["ff.py:4:needle = 3", "ff.py:6:needle2 = 4"]


async def test_the_runtime_counts_removed_line_numbers(tmp_path: Path) -> None:
    (tmp_path / "t.py").write_text(SOURCE, encoding="utf-8")
    edit = ToolUse(
        id="e1",
        name="edit_file",
        input={"path": "t.py", "old": "     2\t    s = 0", "new": "     2\t    s = 1"},
    )
    rt = ConversationRuntime(
        session=new_session(tmp_path, "mock-model"),
        provider=SequencedMockProvider(  # type: ignore[arg-type]
            [[edit, MessageStop()], [TextDelta(text="done"), MessageStop()]]
        ),
        tools=default_registry(),
        policy=default_policy(PermissionMode.WORKSPACE_WRITE),
        prompt_builder=SystemPromptBuilder(),
        store=JSONLSessionStore(),
        hooks=HookRunner(HookConfig(), tmp_path),
        config=RuntimeConfig(),
    )
    summary = await rt.run_turn("t.py の s の初期値を 1 にして")
    assert (summary.line_numbers_removed, summary.edit_mismatches) == (1, 0)
    assert "    s = 1\n" in (tmp_path / "t.py").read_text(encoding="utf-8")
    # 旧レポート（キー無し）は 0。
    assert TaskResult.model_validate({"task_id": "t", "passed": True}).line_numbers_removed == 0


def _plain(renderable: object) -> str:
    from rich.console import Console

    console = Console(width=120, record=True, color_system=None)
    console.print(renderable)
    return console.export_text()


def test_previews_show_the_change_without_the_copied_numbers(tmp_path: Path) -> None:
    (tmp_path / "src.py").write_text("a = 1\nb = 2\nc = 3\n", encoding="utf-8")
    numbered = number_lines(["a = 1\n", "b = 20\n", "c = 3\n"], 1)
    write = ToolUse(id="w", name="write_file", input={"path": "src.py", "content": numbered})
    out = _plain(change_preview(write, tmp_path))
    assert "2 -b = 2" in out and "2 +b = 20" in out
    assert "-a = 1" not in out  # 変わらない行は消した側に出ない（番号付きなら全行が変わる）
    edit = ToolUse(
        id="e",
        name="edit_file",
        input={"path": "src.py", "old": "     2\tb = 2", "new": "     2\tb = 3"},
    )
    out = _plain(change_preview(edit, tmp_path))
    assert "2 -b = 2" in out and "2 +b = 3" in out
    # 権限カードも、外した本文で数えて見せる（1 行の書き換え・番号は出さない）。
    assert "+1 -1" in _plain(action_preview(edit, "workspace-write", cwd=tmp_path))
    detailed = _plain(action_preview(edit, "workspace-write", True, cwd=tmp_path))
    assert "-b = 2" in detailed and "2\tb = 2" not in detailed
    card = _plain(action_preview(write, "workspace-write", cwd=tmp_path))
    assert "19 bytes" in card  # 番号を残すと 40 バイト


def test_ab_summary_shows_removed_line_numbers(tmp_path: Path) -> None:
    before = tmp_path / "b.json"
    before.write_text(json.dumps({"results": [{"task_id": "t0", "passed": True}]}), "utf-8")
    after = tmp_path / "a.json"
    rows = [{"task_id": "t0", "passed": True, "line_numbers_removed": 2}]
    after.write_text(json.dumps({"agent": "satsuma", "results": rows}), encoding="utf-8")
    out = subprocess.run(
        [sys.executable, str(_SCRIPT), "--title", "ln", "--before", str(before)]
        + ["--after", str(after)],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert "| 本文から read_file の行番号を外した | 0.0 | 2.0 | +2.0 |" in out


async def test_the_preview_and_the_card_decide_like_the_tool(tool_ctx: ToolContext) -> None:
    root = tool_ctx.workspace_root
    # 外すと old と new が同じになる編集。ツールは書かないので、画面も変更なしで見せる。
    (root / "notes.md").write_text("# Title\n\nbeta\n", encoding="utf-8")
    same = ToolUse(
        id="s", name="edit_file", input={"path": "notes.md", "old": "     3\tbeta", "new": "beta"}
    )
    # 画面の言語に依らず、本文は出ない（番号を消すだけの差分も出ない）。
    assert "beta" not in _plain(change_preview(same, root))
    assert "+0 -0" in _plain(action_preview(same, "workspace-write", cwd=root))
    res = await EditFile().run(EditFile.Input(**same.input), tool_ctx)
    assert res.is_error and "old and new are the same" in res.output
    # ファイルが行番号そのものを持つとき、ツールは書かれたまま編集する。カードも外さない。
    (root / "ids.tsv").write_text("     1\tAlice\n     2\tBob\n", encoding="utf-8")
    kept = ToolUse(
        id="k",
        name="edit_file",
        input={"path": "ids.tsv", "old": "     1\tAlice", "new": "     1\tAlicia"},
    )
    card = _plain(action_preview(kept, "workspace-write", True, cwd=root))
    assert "-     1 Alice" in card and "+     1 Alicia" in card
    res = await EditFile().run(EditFile.Input(**kept.input), tool_ctx)
    assert not res.is_error and FLAG_LINE_NUMBERS not in res.flags
    assert (root / "ids.tsv").read_text(encoding="utf-8").startswith("     1\tAlicia\n")
    # 形の違う番号（ツールは外す）は、カードも外した本文で見せる。
    (root / "t.py").write_text(SOURCE, encoding="utf-8")
    shape = ToolUse(
        id="p",
        name="edit_file",
        input={"path": "t.py", "old": "2\t    s = 0", "new": "2\t    s = 1"},
    )
    card = _plain(action_preview(shape, "workspace-write", True, cwd=root))
    assert "-    s = 0" in card and "2\t" not in card
    res = await EditFile().run(EditFile.Input(**shape.input), tool_ctx)
    assert res.flags == [FLAG_LINE_NUMBERS]


def test_the_prompter_card_reads_the_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """カードを出すプロンプタは作業場所を渡すので、ファイルにある番号は外れない。"""
    (tmp_path / "ids.tsv").write_text("     1\tAlice\n     2\tBob\n", encoding="utf-8")
    call = ToolUse(
        id="t",
        name="edit_file",
        input={"path": "ids.tsv", "old": "     1\tAlice", "new": "     1\tAlicia"},
    )
    monkeypatch.setattr("builtins.input", lambda *a, **k: "n")
    detail = PermissionDetail(explanation="名前を直します。", failure=None)
    console = Console(width=120, record=True, color_system=None)
    prompter = InteractivePrompter(console, cwd=tmp_path)
    prompter.decide_with_detail(call, PermissionMode.WORKSPACE_WRITE, None, detail)
    shown = console.export_text()
    assert "-     1 Alice" in shown and "+     1 Alicia" in shown


async def test_the_card_reads_a_bom_file_like_the_tool(tool_ctx: ToolContext) -> None:
    """BOM と CRLF のファイルでも、カードはツールと同じ本文で番号を判断する。"""
    root = tool_ctx.workspace_root
    (root / "b.py").write_bytes("\ufeffline one\r\nline two\r\n".encode("utf-8"))
    call = ToolUse(
        id="b",
        name="edit_file",
        input={"path": "b.py", "old": "1\tline one\n2\tline two", "new": "line ONE\nline two"},
    )
    card = _plain(action_preview(call, "workspace-write", True, cwd=root))
    assert "-line one" in card and "+line ONE" in card
    assert "-line one" in _plain(change_preview(call, root))
    res = await EditFile().run(EditFile.Input(**call.input), tool_ctx)
    assert res.flags == [FLAG_LINE_NUMBERS]
    assert (root / "b.py").read_bytes() == "\ufeffline ONE\r\nline two\r\n".encode("utf-8")


def test_the_card_reads_a_file_too_large_for_the_diff(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """差分の上限より大きいファイルでも、番号の判断はツールと同じ本文で行う。"""
    monkeypatch.setattr(render, "_PREVIEW_READ_LIMIT", 8)
    # ファイルが番号そのものを持つ: ツールは書かれたまま編集するので、カードも外さない。
    (tmp_path / "ids.tsv").write_text("     1\tAlice\n     2\tBob\n", encoding="utf-8")
    kept = ToolUse(
        id="k",
        name="edit_file",
        input={"path": "ids.tsv", "old": "     1\tAlice", "new": "     1\tAlicia"},
    )
    card = _plain(action_preview(kept, "workspace-write", True, cwd=tmp_path))
    assert "-     1 Alice" in card and "+     1 Alicia" in card
    assert "-     1 Alice" in _plain(change_preview(kept, tmp_path))
    # 形の違う写し: ツールは外すので、カードも外した本文で見せる。
    (tmp_path / "t.py").write_text(SOURCE, encoding="utf-8")
    shape = ToolUse(
        id="p",
        name="edit_file",
        input={"path": "t.py", "old": "2\t    s = 0", "new": "2\t    s = 1"},
    )
    card = _plain(action_preview(shape, "workspace-write", True, cwd=tmp_path))
    assert "-    s = 0" in card and "+    s = 1" in card


async def test_a_copy_of_a_context_cut_result_loses_the_numbers_and_the_note(
    tool_ctx: ToolContext,
) -> None:
    """文脈の切り詰めの注記と空行の区切りごと写しても、番号と注記は書かれない。"""
    copied = (
        "     1\talpha\n     2\tbeta\n"
        "\n[read_file: this result was cut to fit the context window. Shown: lines 1-2 of 9 "
        "(about 10 of 400 tokens; the tool results of one reply may use about 1,000 tokens). "
        "Read the rest in parts, e.g. read_file offset=3 limit=2.]"
    )
    res = await WriteFile().run(WriteFile.Input(path="c.txt", content=copied), tool_ctx)
    assert res.flags == [FLAG_LINE_NUMBERS]
    assert (tool_ctx.workspace_root / "c.txt").read_text(encoding="utf-8") == "alpha\nbeta\n"


async def test_an_added_line_survives_and_a_copied_note_is_dropped(tool_ctx: ToolContext) -> None:
    """new の混在の写し（番号の行・足した行・末尾の案内）から、案内だけが落ちる。"""
    root = tool_ctx.workspace_root
    (root / "m.txt").write_text("alpha\nbeta\n", encoding="utf-8")
    old = "     1\talpha\n     2\tbeta\n[read_file: showing lines 1-2 of 2 (end of file).]"
    new = (
        "     1\talpha\nNEW LINE\n     2\tbeta\n"
        "[read_file: showing lines 1-2 of 2 (end of file).]\n"
    )
    res = await EditFile().run(EditFile.Input(path="m.txt", old=old, new=new), tool_ctx)
    assert res.flags == [FLAG_LINE_NUMBERS], res.output
    assert (root / "m.txt").read_text(encoding="utf-8") == "alpha\nNEW LINE\nbeta\n"


def test_blank_lines_alone_still_give_the_shown_range() -> None:
    """空行だけの結果でも、見えている行の範囲は分かる。"""
    assert shown_range("     1\t\n     2\t\n") == (1, 2)


def test_a_notice_of_an_unfinished_read_gives_no_file_length() -> None:
    """頭だけ見せた行や切り詰めの注記で終わる結果を、全部見えたとみなさない。"""
    long_line = (
        "     1\tAAAA\n[read_file: line 1 is longer than 2000000 bytes; only its start is shown.]"
    )
    assert file_line_count(long_line) is None
    cut = (
        "     1\talpha\n\n[read_file: this result was cut to fit the context window. "
        "Shown: lines 1-1 of 9 (about 1 of 2 tokens).]"
    )
    assert file_line_count(cut) is None


async def test_a_copy_of_a_file_without_a_final_newline_stays_without_one(
    tool_ctx: ToolContext,
) -> None:
    """末尾に改行の無いファイルの範囲読みの写しは、改行を得ずに書き戻せる。"""
    root = tool_ctx.workspace_root
    (root / "nl.txt").write_text("alpha", encoding="utf-8")
    read = await ReadFile().run(ReadFile.Input(path="nl.txt", offset=1, limit=1), tool_ctx)
    assert "(end of file; no final newline)" in read.output
    res = await WriteFile().run(WriteFile.Input(path="copy.txt", content=read.output), tool_ctx)
    assert res.flags == [FLAG_LINE_NUMBERS]
    assert (root / "copy.txt").read_text(encoding="utf-8") == "alpha"


async def test_write_file_reports_the_size_it_wrote(tool_ctx: ToolContext) -> None:
    """成功の文は、渡された本文でなく書いた本文の大きさを答える。"""
    res = await WriteFile().run(WriteFile.Input(path="x.txt", content="     1\tx\n"), tool_ctx)
    assert res.output.startswith("wrote 2 bytes to x.txt")
    assert (tool_ctx.workspace_root / "x.txt").read_text(encoding="utf-8") == "x\n"


async def test_the_numbers_of_a_copy_of_blank_lines_are_removed(tool_ctx: ToolContext) -> None:
    """空行だけのファイルの読み取りを写した本文も、番号を外して書く。"""
    root = tool_ctx.workspace_root
    (root / "blank.txt").write_text("\n\n", encoding="utf-8")
    read = await ReadFile().run(ReadFile.Input(path="blank.txt"), tool_ctx)
    assert read.output == "     1\t\n     2\t\n"
    res = await WriteFile().run(WriteFile.Input(path="copy.txt", content=read.output), tool_ctx)
    assert res.flags == [FLAG_LINE_NUMBERS] and res.output.startswith("wrote 2 bytes")
    assert (root / "copy.txt").read_text(encoding="utf-8") == "\n\n"
    # 外すと空になる old は、今までどおり写しと見ない（どこにでも一致してしまう）。
    edit = await EditFile().run(EditFile.Input(path="blank.txt", old="     1\t", new="x"), tool_ctx)
    assert edit.is_error and FLAG_LINE_NUMBERS not in edit.flags
    assert (root / "blank.txt").read_text(encoding="utf-8") == "\n\n"
