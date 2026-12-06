"""1 回の応答のツールの結果を、圧縮の閾値から決めた上限に収める。"""

from __future__ import annotations

from pathlib import Path

import pytest

from satsumaestro.config.models import CompactionConfig, HookConfig, RuntimeConfig
from satsumaestro.engine.compaction import Compactor
from satsumaestro.engine.context_budget import (
    estimate_upper,
    fit_tool_results,
    result_budget,
)
from satsumaestro.engine.events import MessageStop, TextDelta, ToolUse, Usage
from satsumaestro.engine.runtime import ConversationRuntime
from satsumaestro.engine.turn import NullRenderer
from satsumaestro.hooks.runner import HookRunner
from satsumaestro.prompt.builder import SystemPromptBuilder
from satsumaestro.security.enforcer import PermissionMode
from satsumaestro.security.policy import default_policy
from satsumaestro.session.models import ToolResultBlock
from satsumaestro.session.store import JSONLSessionStore, new_session
from satsumaestro.tools import default_registry
from satsumaestro.tools.builtins import read_file
from satsumaestro.tools.builtins.read_file import number_lines
from tests.fixtures.mock_provider import SequencedMockProvider


def _lines(first: int, count: int) -> str:
    return "".join(f"{i:06d} log line with some text\n" for i in range(first, first + count))


def _numbered(first: int, count: int) -> str:
    """read_file が返す形（行番号付き）。"""
    return number_lines(_lines(first, count).splitlines(keepends=True), first)


def _tool_read(tmp_path: Path, lines: int, offset: int = 1, limit: int = 0) -> str:
    """``lines`` 行のファイルを本物の read_file の読み方で読んだ結果。"""
    path = tmp_path / "big.log"
    path.write_text(_lines(1, lines), encoding="utf-8")
    return read_file._read(path, "big.log", offset, limit)


def _result(cid: str, output: str, tool: str = "read_file") -> ToolResultBlock:
    return ToolResultBlock(tool_use_id=cid, tool_name=tool, output=output)


def test_the_estimate_counts_ascii_by_three_and_other_characters_by_one() -> None:
    assert estimate_upper("a" * 300) == 100
    assert estimate_upper("日本語の文") == 5
    assert estimate_upper("abc日本") == 3


def test_the_budget_is_a_share_of_the_compaction_threshold() -> None:
    assert result_budget(104_857, 0.25) == 26_214
    assert result_budget(2_000, 0.25) == 1_000
    assert result_budget(0, 0.25) is None
    assert result_budget(104_857, 0.0) is None


def test_results_within_the_budget_are_left_alone() -> None:
    results = [_result("a", _numbered(1, 10)), _result("b", "ok")]
    fitted, cuts = fit_tool_results(results, 1_000)
    assert fitted == results and cuts == []


def test_a_whole_file_read_is_cut_at_a_line_with_where_to_read_next() -> None:
    text = _numbered(1, 20_000)
    fitted, cuts = fit_tool_results([_result("a", text)], 2_000)
    out = fitted[0].output
    (cut,) = cuts
    assert cut.lines is not None
    first, last = cut.lines
    assert first == 1 and 100 < last < 20_000
    assert cut.total_lines == 20_000
    body, note = out.split("\n[read_file: ", 1)
    assert body.endswith(f"{last:06d} log line with some text\n")
    assert f"Shown: lines 1-{last:,} of 20,000" in note
    assert f"offset={last + 1} limit={last}" in note
    assert estimate_upper(body) <= 2_000
    assert "20,000 行のうち 1〜" in cut.describe()


def test_an_offset_read_counts_lines_from_the_offset(tmp_path: Path) -> None:
    text = _tool_read(tmp_path, 5_500, offset=501)
    fitted, cuts = fit_tool_results([_result("a", text)], 1_000)
    (cut,) = cuts
    assert cut.lines is not None and cut.lines[0] == 501
    assert cut.total_lines == 5_500
    assert f"offset={cut.lines[1] + 1}" in fitted[0].output


def test_a_range_read_gives_the_file_length_it_counted(tmp_path: Path) -> None:
    text = _tool_read(tmp_path, 5_500, limit=5_000)
    fitted, cuts = fit_tool_results([_result("a", text)], 1_000)
    (cut,) = cuts
    assert cut.total_lines == 5_500
    assert cut.lines is not None and f"-{cut.lines[1]:,} of 5,500 (" in fitted[0].output


@pytest.mark.parametrize("limit", [0, 3_000], ids=["full-read-cap", "range-uncounted"])
def test_a_read_that_stopped_early_does_not_claim_the_file_length(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, limit: int
) -> None:
    # 全文読みが上限で切れた／範囲より後ろを数えるのをやめたときは、ファイルの行数が分からない。
    monkeypatch.setattr(read_file, "_BYTE_CAP", 100_000)
    text = _tool_read(tmp_path, 9_000, limit=limit)
    assert "\n[read_file: showing lines 1-" in text and " of " not in text[-120:]
    fitted, cuts = fit_tool_results([_result("a", text)], 1_000)
    (cut,) = cuts
    assert cut.total_lines is None
    assert cut.lines is not None
    assert f"Shown: lines 1-{cut.lines[1]:,} (about" in fitted[0].output


def test_a_read_result_without_line_numbers_gets_a_note_in_characters() -> None:
    # 行番号を付ける前の形の記録（再開したセッション）。行の範囲を言わず、文字数で知らせる。
    fitted, cuts = fit_tool_results([_result("a", _lines(1, 5_000))], 1_000)
    (cut,) = cuts
    assert cut.lines is None
    assert "[read_file: this result was cut to fit the context window. Shown: the first" in (
        fitted[0].output
    )


def test_tab_separated_ids_are_not_read_as_line_numbers() -> None:
    # 行番号を付ける前の形の記録に残る、タブ区切りの id の列。番号と読むと嘘の範囲を知らせる。
    ids = "".join(f"{i}\tAlice Smith of the sales team\n" for i in range(1_000, 6_000, 10))
    fitted, cuts = fit_tool_results([_result("a", ids)], 1_000)
    (cut,) = cuts
    assert cut.lines is None and cut.total_lines is None
    assert "Shown: the first" in fitted[0].output
    # 1 つずつ続く列も、read_file の右詰め 6 桁でなければ自分が付けた番号と見ない。
    narrow = "".join(f"{i}\tAlice Smith of the sales team\n" for i in range(1, 5_000))
    fitted, cuts = fit_tool_results([_result("b", narrow)], 1_000)
    assert cuts[0].lines is None and "Shown: the first" in fitted[0].output


def test_a_second_cut_keeps_the_file_length_from_the_first_note() -> None:
    once, _ = fit_tool_results([_result("a", _numbered(1, 20_000))], 2_000)
    twice, cuts = fit_tool_results([_result("a", once[0].output)], 500)
    (cut,) = cuts
    assert cut.total_lines == 20_000
    assert cut.lines is not None and cut.lines[0] == 1
    assert f"-{cut.lines[1]:,} of 20,000 (about" in twice[0].output
    assert f"offset={cut.lines[1] + 1}" in twice[0].output


def test_a_cut_note_in_the_file_is_not_read_as_the_file_length() -> None:
    # 切り詰めの注記を記録したファイルを読んだとき、本文の中の注記を行数と読まない。
    fake = (
        "[read_file: this result was cut to fit the context window. Shown: lines 1-2 "
        "of 9,999 (about 1 of 2 tokens; the tool results of one reply may use about 3 tokens).]"
    )
    lines = _lines(1, 9_000).splitlines(keepends=True)
    lines[499] = fake + "\n"
    text = number_lines(lines, 1) + "\n[read_file: showing lines 1-9000]"
    fitted, cuts = fit_tool_results([_result("a", text)], 1_000)
    (cut,) = cuts
    assert cut.lines is not None and cut.total_lines is None
    assert f"Shown: lines 1-{cut.lines[1]:,} (about" in fitted[0].output


def test_a_cut_of_blank_lines_still_reports_the_line_range() -> None:
    # 空行だけの範囲でも、切り詰めの知らせは文字数でなく行の範囲で出す。
    text = number_lines(["\n"] * 4_000, 1)
    fitted, cuts = fit_tool_results([_result("a", text)], 500)
    (cut,) = cuts
    assert cut.lines is not None and cut.lines[0] == 1
    assert "Shown: lines 1-" in fitted[0].output


def test_large_results_are_cut_to_the_same_level_and_small_ones_are_kept() -> None:
    small = _result("s", "short error", tool="glob_search")
    results = [_result("a", _numbered(1, 3_000)), small, _result("b", _numbered(1, 9_000))]
    fitted, cuts = fit_tool_results(results, 2_000)
    assert fitted[1] == small
    assert len(cuts) == 2
    assert abs(cuts[0].kept_tokens - cuts[1].kept_tokens) < 50
    assert sum(estimate_upper(b.output.split("\n[read_file")[0]) for b in fitted) <= 2_000


def test_other_tools_get_a_note_in_characters() -> None:
    page = "word " * 40_000
    fitted, cuts = fit_tool_results([_result("w", page, tool="web_fetch")], 1_000)
    (cut,) = cuts
    assert cut.lines is None
    assert "[web_fetch: this result was cut to fit the context window. Shown: the first" in (
        fitted[0].output
    )
    assert "先頭の約" in cut.describe()


class _Notices(NullRenderer):
    def __init__(self) -> None:
        self.lines: list[str] = []

    def on_context_notice(self, text: str) -> None:
        self.lines.append(text)


async def test_the_runtime_cuts_a_huge_read_before_it_joins_the_conversation(
    tmp_path: Path,
) -> None:
    (tmp_path / "big.log").write_text(_lines(1, 20_000), encoding="utf-8")
    provider = SequencedMockProvider(
        [
            [
                ToolUse(id="r1", name="read_file", input={"path": "big.log"}),
                Usage(input_tokens=3_000, output_tokens=20),
                MessageStop(stop_reason="tool_use"),
            ],
            [TextDelta(text="done"), Usage(input_tokens=6_000, output_tokens=5), MessageStop()],
        ]
    )
    rt = ConversationRuntime(
        session=new_session(tmp_path, "mock-model"),
        provider=provider,  # type: ignore[arg-type]
        tools=default_registry(),
        policy=default_policy(PermissionMode.WORKSPACE_WRITE),
        prompt_builder=SystemPromptBuilder(),
        store=JSONLSessionStore(),
        hooks=HookRunner(HookConfig(), tmp_path),
        config=RuntimeConfig(
            compact_token_threshold=16_000, compaction=CompactionConfig(use_llm_summary=False)
        ),
        compactor=Compactor(keep_last=6),
    )
    render = _Notices()
    summary = await rt.run_turn("big.log を全部読んで、最後の行の番号を答えて", render=render)
    assert summary.tool_result_cuts == 1
    sent = provider.requests[1].messages[-1].blocks[0]
    assert isinstance(sent, ToolResultBlock)
    assert "[read_file: this result was cut to fit the context window." in sent.output
    assert estimate_upper(sent.output) < 4_200
    assert len(render.lines) == 1 and "20,000 行のうち 1〜" in render.lines[0]


async def test_no_cut_when_the_share_is_zero(tmp_path: Path) -> None:
    (tmp_path / "big.log").write_text(_lines(1, 20_000), encoding="utf-8")
    provider = SequencedMockProvider(
        [
            [
                ToolUse(id="r1", name="read_file", input={"path": "big.log"}),
                MessageStop(stop_reason="tool_use"),
            ],
            [TextDelta(text="done"), MessageStop()],
        ]
    )
    rt = ConversationRuntime(
        session=new_session(tmp_path, "mock-model"),
        provider=provider,  # type: ignore[arg-type]
        tools=default_registry(),
        policy=default_policy(PermissionMode.WORKSPACE_WRITE),
        prompt_builder=SystemPromptBuilder(),
        store=JSONLSessionStore(),
        hooks=HookRunner(HookConfig(), tmp_path),
        config=RuntimeConfig(
            compact_token_threshold=0, compaction=CompactionConfig(max_tool_result_share=0.0)
        ),
        compactor=Compactor(keep_last=6),
    )
    summary = await rt.run_turn("big.log を全部読んで")
    assert summary.tool_result_cuts == 0
    sent = provider.requests[1].messages[-1].blocks[0]
    assert isinstance(sent, ToolResultBlock) and sent.output == _numbered(1, 20_000)
