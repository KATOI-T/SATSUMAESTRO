"""What the model is told when a run that cannot ask refuses a call."""

from __future__ import annotations

from pathlib import Path

from satsumaestro.config.models import GuidanceConfig, HookConfig, RuntimeConfig
from satsumaestro.engine.events import AssistantEvent, MessageStop, TextDelta, ToolUse
from satsumaestro.engine.reminders import ReminderState
from satsumaestro.engine.runtime import ConversationRuntime
from satsumaestro.engine.turn import NONINTERACTIVE_DENY_REASON
from satsumaestro.hooks.runner import HookRunner
from satsumaestro.prompt.builder import SystemPromptBuilder
from satsumaestro.security.enforcer import PermissionMode
from satsumaestro.security.policy import default_policy
from satsumaestro.session.models import ToolResultBlock, ToolUseBlock
from satsumaestro.session.store import JSONLSessionStore, new_session
from satsumaestro.tools import default_registry
from tests.fixtures.mock_provider import SequencedMockProvider

_FIRST = "needs the user's approval, and this run cannot ask for it"
_LATER = "calls have now been refused"
_STREAK = "times in a row"


def _refused(
    state: ReminderState, *commands: str, tool: str = "bash", reason: str = ""
) -> list[str]:
    """1 回の往復で断られた呼び出しを見せ、出た定型文を返す。"""
    calls = [
        ToolUseBlock(id=f"c{i}", name=tool, input={"command": command})
        for i, command in enumerate(commands)
    ]
    results = [
        ToolResultBlock(
            tool_use_id=call.id,
            tool_name=tool,
            output=reason or NONINTERACTIVE_DENY_REASON,
            is_error=True,
        )
        for call in calls
    ]
    return state.collect(calls, results, new_session("/tmp", "m"))


def test_the_first_refusal_says_that_nobody_can_approve() -> None:
    """最初の断りは、承認が要ること・聞けないこと・動いていないことを伝える。"""
    notes = _refused(ReminderState(), "brew install redis")
    assert len(notes) == 1
    assert "`bash`" in notes[0] and _FIRST in notes[0]
    assert "did not run" in notes[0] and "do not retry it" in notes[0]
    assert "say in your final reply what you could not run" in notes[0]


def test_a_later_refusal_carries_the_count_whatever_the_call() -> None:
    """2 回目からは、呼び出しを言い換えていても、断られた合計の数を伝える。"""
    state = ReminderState()
    _refused(state, "brew install redis")
    second = _refused(state, "/opt/homebrew/bin/brew install redis")
    assert len(second) == 1 and second[0].startswith(f"2 {_LATER}")
    assert "Stop making such calls" in second[0]
    third = _refused(state, "sh -c 'brew install redis'")
    assert len(third) == 1 and third[0].startswith(f"3 {_LATER}")


def test_the_same_call_refused_again_carries_the_count_too() -> None:
    """同じ呼び出しの出し直しも同じ文で数える（規則の拒否の文は出さない）。"""
    state = ReminderState()
    _refused(state, "brew install redis")
    again = _refused(state, "brew install redis")
    assert len(again) == 1 and again[0].startswith(f"2 {_LATER}")
    assert "blocked" not in again[0]


def test_refusals_of_one_round_get_one_note() -> None:
    """1 回の往復で複数が断られても文は 1 つで、数は次の往復へ持ち越す。"""
    state = ReminderState()
    first = _refused(state, "brew install redis", "apt-get install redis")
    assert len(first) == 1 and _FIRST in first[0]
    later = _refused(state, "port install redis")
    assert len(later) == 1 and later[0].startswith(f"3 {_LATER}")


def test_refusals_are_not_counted_as_failures() -> None:
    """断りは失敗の連続に数えず、「原因を直せ」の文を出さない。"""
    state = ReminderState()
    notes = [note for _ in range(4) for note in _refused(state, "brew install redis")]
    assert notes and not any(_STREAK in note for note in notes)


def test_a_refusal_with_its_own_reason_is_told_the_same() -> None:
    """理由の続きが付いた断り（最初の web_fetch など）も同じ文で伝える。"""
    reason = f"{NONINTERACTIVE_DENY_REASON}: web_fetch asks the user once per session."
    notes = _refused(ReminderState(), "https://example.com", tool="web_fetch", reason=reason)
    assert len(notes) == 1 and "`web_fetch`" in notes[0] and _FIRST in notes[0]


def test_other_denials_keep_their_own_notes() -> None:
    """規則の拒否とふつうの失敗は今までどおりの文になる。"""
    state = ReminderState()
    denied = _refused(state, "rm -rf x", reason="deny rule: bash when command re: ^rm")
    assert len(denied) == 1 and "blocked by a permission rule" in denied[0]
    state = ReminderState()
    _refused(state, "make test", reason="exit code 2")
    failed = _refused(state, "make test", reason="exit code 2")
    assert len(failed) == 1 and _STREAK in failed[0]


def _bash(call_id: str, command: str) -> list[AssistantEvent]:
    return [
        ToolUse(id=call_id, name="bash", input={"command": command}),
        MessageStop(stop_reason="tool_use"),
    ]


def _runtime(tmp_path: Path, cfg: RuntimeConfig) -> ConversationRuntime:
    """確認を出せない実行（既定のプロンプタ）で、書き込む bash を 3 回出すモデル。"""
    script: list[list[AssistantEvent]] = [
        _bash("b1", "touch made.txt"),
        _bash("b2", "sh -c 'touch made.txt'"),
        _bash("b3", "touch ./made.txt"),
        [TextDelta(text="I could not run touch."), MessageStop()],
    ]
    return ConversationRuntime(
        session=new_session(tmp_path, "mock-model"),
        provider=SequencedMockProvider(script),  # type: ignore[arg-type]
        tools=default_registry(),
        policy=default_policy(PermissionMode.WORKSPACE_WRITE),
        prompt_builder=SystemPromptBuilder(),
        store=JSONLSessionStore(),
        hooks=HookRunner(HookConfig(), tmp_path),
        config=cfg,
    )


def _outputs(rt: ConversationRuntime) -> dict[str, str]:
    return {
        block.tool_use_id: block.output
        for message in rt.session.messages
        for block in message.blocks
        if isinstance(block, ToolResultBlock)
    }


async def test_a_run_that_cannot_ask_tells_the_model_at_each_refusal(tmp_path: Path) -> None:
    """確認を出せない実行で断られた bash の結果に、文が順に付く。"""
    rt = _runtime(tmp_path, RuntimeConfig())
    summary = await rt.run_turn("make the file")
    outputs = _outputs(rt)
    assert not (tmp_path / "made.txt").exists()
    assert all(out.startswith(NONINTERACTIVE_DENY_REASON) for out in outputs.values())
    assert _FIRST in outputs["b1"]
    assert f"2 {_LATER}" in outputs["b2"] and f"3 {_LATER}" in outputs["b3"]
    assert not any(_STREAK in out for out in outputs.values())
    assert summary.reminders == 3 and summary.final_text == "I could not run touch."


async def test_no_note_is_added_with_reminders_off(tmp_path: Path) -> None:
    """reminder を切った設定では、断りの結果は理由の 1 行だけになる。"""
    rt = _runtime(tmp_path, RuntimeConfig(guidance=GuidanceConfig(reminders=False)))
    await rt.run_turn("make the file")
    assert set(_outputs(rt).values()) == {NONINTERACTIVE_DENY_REASON}
