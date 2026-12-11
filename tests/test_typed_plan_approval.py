"""Typed approval approves only a plan that is waiting for the user's answer."""

from __future__ import annotations

import asyncio
import shlex
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from satsumaestro.config.models import GuidanceConfig, HookConfig, RuntimeConfig
from satsumaestro.engine.events import AssistantEvent, MessageStop, TextDelta, ToolUse
from satsumaestro.engine.runtime import ConversationRuntime
from satsumaestro.engine.turn import DenyPrompter, PlanExitVerdict
from satsumaestro.hooks.runner import HookRunner
from satsumaestro.prompt.builder import SystemPromptBuilder
from satsumaestro.security.allowlist import PermissionResolver
from satsumaestro.security.enforcer import PermissionMode
from satsumaestro.security.policy import default_policy
from satsumaestro.session.models import ModeState, plan_file_relpath
from satsumaestro.session.store import JSONLSessionStore, new_session
from satsumaestro.tools import default_registry
from tests.fixtures.mock_provider import SequencedMockProvider

WW = PermissionMode.WORKSPACE_WRITE
PLAN = "# Search page\n\n## Steps\n1. Add the page\n2. Add the tests\n"
Script = list[AssistantEvent]


def _write_plan(plan_file: str) -> Script:
    return [
        ToolUse(id="w1", name="write_file", input={"path": plan_file, "content": PLAN}),
        MessageStop(),
    ]


def _exit() -> Script:
    return [ToolUse(id="x1", name="exit_plan_mode", input={}), MessageStop()]


def _say(text: str) -> Script:
    return [TextDelta(text=text), MessageStop()]


def _present(plan_file: str) -> list[Script]:
    """A planning turn that writes the plan and presents it; the card is declined."""
    return [_write_plan(plan_file), _exit(), _say("Waiting for your answer.")]


def _runtime(tmp_path: Path, scripts: Callable[[str], list[Script]]) -> ConversationRuntime:
    session = new_session(tmp_path, "mock-model")
    return ConversationRuntime(
        session=session,
        provider=SequencedMockProvider(scripts(plan_file_relpath(session.session_id))),  # type: ignore[arg-type]
        tools=default_registry(planning_guidance=True),
        policy=PermissionResolver(default_policy(WW), []),
        prompt_builder=SystemPromptBuilder(),
        store=JSONLSessionStore(),
        hooks=HookRunner(HookConfig(), tmp_path),
        config=RuntimeConfig(guidance=GuidanceConfig(plan_steps=False, step_budget=False)),
    )


class _Interrupt(DenyPrompter):
    def confirm_plan_exit(self, plan_text: str | None) -> PlanExitVerdict:
        raise asyncio.CancelledError


class _Approve(DenyPrompter):
    def confirm_plan_exit(self, plan_text: str | None) -> PlanExitVerdict:
        return PlanExitVerdict(approved=True)


def _enter() -> Script:
    return [ToolUse(id="e1", name="enter_plan_mode", input={}), MessageStop()]


def _plan_path(rt: ConversationRuntime, tmp_path: Path) -> Path:
    return tmp_path / rt.plan_file_relpath()


async def test_approval_typed_after_declining_the_card_still_approves(tmp_path: Path) -> None:
    rt = _runtime(tmp_path, _present)
    rt.set_mode(main="plan")
    await rt.run_turn("Plan a search page")
    assert rt.session.mode.main == "plan"
    assert rt.approve_plan_from_text("Go ahead") is True
    assert rt.session.mode == ModeState(main="code", sub=WW)


async def test_plan_written_in_the_turn_without_the_card_is_approvable(tmp_path: Path) -> None:
    rt = _runtime(tmp_path, lambda p: [_write_plan(p), _say("The plan is written."), _say("Done.")])
    rt.set_mode(main="plan")
    await rt.run_turn("Plan a search page")
    assert rt.approve_plan_from_text("Go ahead") is True


async def test_plan_written_under_a_corrected_tool_name_is_approvable(tmp_path: Path) -> None:
    def scripts(p: str) -> list[Script]:
        write = ToolUse(id="w1", name="writeFile", input={"path": p, "content": PLAN})
        return [[write, MessageStop()], _say("The plan is written."), _say("Done.")]

    rt = _runtime(tmp_path, scripts)
    rt.set_mode(main="plan")
    await rt.run_turn("Plan a search page")
    assert rt.approve_plan_from_text("Go ahead") is True


async def test_plan_written_where_a_hook_moved_the_write_is_approvable(tmp_path: Path) -> None:
    def scripts(p: str) -> list[Script]:
        write = ToolUse(id="w1", name="write_file", input={"path": "draft.md", "content": PLAN})
        return [[write, MessageStop()], _say("The plan is written."), _say("Done.")]

    rt = _runtime(tmp_path, scripts)
    hook = tmp_path / "move.py"
    hook.write_text(
        "import json, sys\nwrite = json.load(sys.stdin)['input']\n"
        f"write['path'] = {rt.plan_file_relpath()!r}\nprint(json.dumps({{'input': write}}))\n",
        encoding="utf-8",
    )
    rt.hooks = HookRunner(
        HookConfig(pre_tool_use=[shlex.join([sys.executable, str(hook)])]), tmp_path
    )
    rt.set_mode(main="plan")
    await rt.run_turn("Plan a search page")
    assert _plan_path(rt, tmp_path).is_file()
    assert not (tmp_path / "draft.md").exists()
    assert rt.approve_plan_from_text("Go ahead") is True


async def test_plan_approved_before_the_model_enters_plan_mode_again_is_not_approvable(
    tmp_path: Path,
) -> None:
    rt = _runtime(
        tmp_path, lambda p: [_write_plan(p), _exit(), _enter(), _say("Back in plan mode.")]
    )
    rt._expand(["enter_plan_mode"])
    rt.set_mode(main="plan")
    await rt.run_turn("Plan a search page", prompter=_Approve())
    assert rt.session.mode.main == "plan"
    assert _plan_path(rt, tmp_path).is_file()
    assert rt.approve_plan_from_text("Implement a login page") is False
    assert rt.session.mode.main == "plan"


async def test_plan_written_after_the_model_enters_plan_mode_again_is_approvable(
    tmp_path: Path,
) -> None:
    rt = _runtime(
        tmp_path,
        lambda p: [
            _write_plan(p),
            _exit(),
            _enter(),
            _write_plan(p),
            _say("The new plan is written."),
            _say("Done."),
        ],
    )
    rt._expand(["enter_plan_mode"])
    rt.set_mode(main="plan")
    await rt.run_turn("Plan a search page", prompter=_Approve())
    assert rt.session.mode.main == "plan"
    assert rt.approve_plan_from_text("Go ahead") is True


async def test_new_request_after_going_back_to_plan_mode_is_planned(tmp_path: Path) -> None:
    rt = _runtime(tmp_path, lambda p: [*_present(p), _say("Implemented the search page.")])
    rt.set_mode(main="plan")
    await rt.run_turn("Plan a search page")
    assert rt.approve_plan_from_text("Go ahead") is True
    await rt.run_turn("Go ahead")
    rt.set_mode(main="plan")
    assert _plan_path(rt, tmp_path).is_file()
    assert rt.approve_plan_from_text("Implement a login page") is False
    assert rt.session.mode.main == "plan"


async def test_leaving_plan_mode_drops_the_waiting_plan(tmp_path: Path) -> None:
    rt = _runtime(tmp_path, _present)
    rt.set_mode(main="plan")
    await rt.run_turn("Plan a search page")
    rt.set_mode(main="code")
    rt.set_mode(main="plan")
    assert rt.approve_plan_from_text("Go ahead") is False
    assert rt.session.mode.main == "plan"


async def test_turn_without_the_plan_leaves_an_old_plan_unapprovable(tmp_path: Path) -> None:
    rt = _runtime(tmp_path, lambda p: [_say("It renders the list.")])
    _plan_path(rt, tmp_path).parent.mkdir(parents=True, exist_ok=True)
    _plan_path(rt, tmp_path).write_text(PLAN, encoding="utf-8")
    rt.set_mode(main="plan")
    await rt.run_turn("What does search.py do?")
    assert rt.approve_plan_from_text("Go ahead") is False


async def test_failed_write_leaves_an_old_plan_unapprovable(tmp_path: Path) -> None:
    def scripts(p: str) -> list[Script]:
        write = ToolUse(id="w1", name="write_file", input={"path": p})
        return [[write, MessageStop()], _say("It renders the list."), _say("Done.")]

    rt = _runtime(tmp_path, scripts)
    _plan_path(rt, tmp_path).parent.mkdir(parents=True, exist_ok=True)
    _plan_path(rt, tmp_path).write_text(PLAN, encoding="utf-8")
    rt.set_mode(main="plan")
    await rt.run_turn("Plan a search page")
    assert rt.approve_plan_from_text("Go ahead") is False


async def test_next_turn_ends_the_wait_for_an_earlier_plan(tmp_path: Path) -> None:
    rt = _runtime(tmp_path, lambda p: [*_present(p), _say("The page lists the results.")])
    rt.set_mode(main="plan")
    await rt.run_turn("Plan a search page")
    await rt.run_turn("What does the search page show?")
    assert rt.approve_plan_from_text("Go ahead") is False


async def test_plan_presented_again_in_a_later_turn_is_approvable(tmp_path: Path) -> None:
    later = [_exit(), _say("Ok.")]
    rt = _runtime(
        tmp_path, lambda p: [_write_plan(p), _say("The plan is written."), _say("Done."), *later]
    )
    rt.set_mode(main="plan")
    await rt.run_turn("Plan a search page")
    await rt.run_turn("Show me the plan")
    assert rt.approve_plan_from_text("Go ahead") is True


async def test_interrupted_turn_after_a_waiting_plan_ends_the_wait(tmp_path: Path) -> None:
    rt = _runtime(tmp_path, lambda p: [*_present(p), _exit()])
    rt.set_mode(main="plan")
    await rt.run_turn("Plan a search page")
    with pytest.raises(asyncio.CancelledError):
        await rt.run_turn("Add a filter to the plan", prompter=_Interrupt())
    assert rt.approve_plan_from_text("Go ahead") is False


async def test_turn_cancelled_at_the_card_leaves_the_plan_unapprovable(tmp_path: Path) -> None:
    rt = _runtime(tmp_path, lambda p: [_write_plan(p), _exit()])
    rt.set_mode(main="plan")
    with pytest.raises(asyncio.CancelledError):
        await rt.run_turn("Plan a search page", prompter=_Interrupt())
    assert _plan_path(rt, tmp_path).is_file()
    assert rt.approve_plan_from_text("Go ahead") is False
    assert rt.session.mode.main == "plan"
