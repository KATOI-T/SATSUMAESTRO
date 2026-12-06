"""壊れた tool_call の修復の送り直しで、ターン内の思考を落とさない。"""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping, Sequence
from pathlib import Path

import pytest

from satsumaestro.config.models import HookConfig, ModelRoles, ProviderConfig, RuntimeConfig
from satsumaestro.engine import context_fit
from satsumaestro.engine.events import (
    AssistantEvent,
    MessageStop,
    TextDelta,
    Thinking,
    ToolUse,
    Usage,
)
from satsumaestro.engine.runtime import ConversationRuntime
from satsumaestro.engine.tool_call_repair import ToolCallRepairState, hint_message
from satsumaestro.hooks.runner import HookRunner
from satsumaestro.prompt.builder import SystemPromptBuilder
from satsumaestro.providers.base import ApiRequest, ProviderKind
from satsumaestro.security.enforcer import PermissionMode
from satsumaestro.security.policy import default_policy
from satsumaestro.session.models import (
    ConversationMessage,
    TextBlock,
    ThinkingBlock,
    ToolResultBlock,
)
from satsumaestro.session.store import JSONLSessionStore, new_session
from satsumaestro.tools import default_registry
from satsumaestro.util.errors import ProviderError

# 要求の量のまね: 先頭・発言 1 つ・描いた思考 1 つの量（トークン）。
_BASE, _PER_MESSAGE, _THINKING = 3_000, 200, 2_000
# 修復用のモデル（トークンの数え方が違い、同じ要求を 2 倍に数える）。
_REPAIR_MODEL = "repair-model"


def _shown_from(messages: Sequence[ConversationMessage]) -> int:
    """思考を描き始める発言（最後の user の次）。gpt-oss のテンプレートはこれより前を描かない。"""
    for index in range(len(messages) - 1, -1, -1):
        if messages[index].role == "user":
            return index + 1
    return 0


def _rendered(messages: list[ConversationMessage]) -> int:
    """gpt-oss のテンプレートが描く量。最後の user より前の思考は数えない。"""
    total = _BASE + _PER_MESSAGE * len(messages)
    for message in messages[_shown_from(messages) :]:
        if message.role == "assistant":
            total += _THINKING * sum(
                1 for b in message.blocks if isinstance(b, ThinkingBlock) and b.thinking
            )
    return total


class _TemplateProvider:
    """手順どおりに答え、usage は :func:`_rendered` で返すプロバイダ。"""

    kind = ProviderKind.OPENAI

    def __init__(self, steps: list[ProviderError | list[AssistantEvent]]) -> None:
        self._steps = steps
        self.requests: list[ApiRequest] = []

    async def stream(self, req: ApiRequest) -> AsyncIterator[AssistantEvent]:
        self.requests.append(req)
        step = self._steps[len(self.requests) - 1]
        if isinstance(step, ProviderError):
            raise step
        scale = 2 if req.model == _REPAIR_MODEL else 1
        for event in step:
            if isinstance(event, MessageStop):
                yield Usage(input_tokens=scale * _rendered(list(req.messages)), output_tokens=10)
            yield event


def _read(call_id: str, thought: str) -> list[AssistantEvent]:
    return [
        Thinking(text=thought),
        ToolUse(id=call_id, name="read_file", input={"path": "data.txt"}),
        MessageStop(stop_reason="tool_use"),
    ]


def _runtime(
    tmp_path: Path, provider: _TemplateProvider, config: RuntimeConfig | None = None
) -> ConversationRuntime:
    (tmp_path / "data.txt").write_text("a = 1\n", encoding="utf-8")
    return ConversationRuntime(
        session=new_session(tmp_path, "mock-model"),
        provider=provider,  # type: ignore[arg-type]
        tools=default_registry(),
        policy=default_policy(PermissionMode.WORKSPACE_WRITE),
        prompt_builder=SystemPromptBuilder(),
        store=JSONLSessionStore(),
        hooks=HookRunner(HookConfig(), tmp_path),
        config=config or RuntimeConfig(),
    )


@pytest.fixture(autouse=True)
def _no_refit(monkeypatch: pytest.MonkeyPatch) -> None:
    async def none(cfg: RuntimeConfig, model: str, env: Mapping[str, str]) -> int | None:
        return None

    monkeypatch.setattr(context_fit, "refit_window", none)


async def test_a_repair_after_tool_results_keeps_the_thinking(tmp_path: Path) -> None:
    provider = _TemplateProvider(
        [
            _read("r1", "read the file first"),
            _read("r2", "read it once more"),
            ProviderError("error parsing tool call", status_code=500),
            [TextDelta(text="done"), MessageStop()],
        ]
    )
    rt = _runtime(tmp_path, provider)

    summary = await rt.run_turn("check data.txt")

    assert summary.final_text == "done"
    assert summary.context_truncations == 0
    repaired = list(provider.requests[3].messages)
    # 誘導は末尾のツール結果に足す（user を足すと、ターン内の思考が描かれなくなる）。
    assert repaired[-1].role == "tool"
    last = repaired[-1].blocks[-1]
    assert isinstance(last, ToolResultBlock)
    assert "malformed JSON arguments" in last.output
    assert _shown_from(repaired) == _shown_from(list(provider.requests[2].messages))
    # 履歴のツール結果には残さない。
    stored = [
        b.output for m in rt.session.messages for b in m.blocks if isinstance(b, ToolResultBlock)
    ]
    assert not any("malformed JSON arguments" in output for output in stored)


def _old_style_repair(self: ToolCallRepairState, req: ApiRequest) -> ApiRequest:
    """誘導をいつも user の発言として足す写し（ターン内の思考が描かれなくなる書き換え）。"""
    self.repairs += 1
    self.window += 1
    return req.model_copy(update={"messages": [*req.messages, hint_message()]})


async def test_a_rewritten_copy_is_checked_against_the_character_floor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ToolCallRepairState, "repaired_request", _old_style_repair)
    provider = _TemplateProvider(
        [
            _read("r1", "read the file first"),
            _read("r2", "read it once more"),
            ProviderError("error parsing tool call", status_code=500),
            [TextDelta(text="done"), MessageStop()],
        ]
    )
    rt = _runtime(tmp_path, provider)

    summary = await rt.run_turn("check data.txt")

    # 写しの書き換えで読まれる量が減っても、送り直した応答は前の実測から引いた下限で見ない。
    assert summary.final_text == "done"
    assert summary.context_truncations == 0


async def test_the_next_request_does_not_start_from_the_repaired_measurement(
    tmp_path: Path,
) -> None:
    config = RuntimeConfig(provider=ProviderConfig(roles=ModelRoles(repair=_REPAIR_MODEL)))
    provider = _TemplateProvider(
        [
            _read("r1", "read the file first"),
            _read("r2", "read it once more"),
            ProviderError("error parsing tool call", status_code=500),
            _read("r3", "and once again"),
            [TextDelta(text="done"), MessageStop()],
        ]
    )
    rt = _runtime(tmp_path, provider, config)

    summary = await rt.run_turn("check data.txt")

    # 修復用のモデルは同じ要求を多く数える。その実測を次の要求の下限の起点にすると、
    # 切り詰められていない次の要求を切り詰めと見なす。
    assert provider.requests[3].model == _REPAIR_MODEL
    assert summary.final_text == "done"
    assert summary.context_truncations == 0


def test_the_repaired_copy_leaves_the_history_alone() -> None:
    result = ToolResultBlock(tool_use_id="r1", tool_name="read_file", output="     1\ta = 1\n")
    tool = ConversationMessage(role="tool", blocks=[result])
    messages = [ConversationMessage(role="user", blocks=[TextBlock(text="hi")]), tool]
    req = ApiRequest(model="m", system="s", messages=messages)

    repaired = ToolCallRepairState().repaired_request(req)

    assert len(repaired.messages) == 2
    assert repaired.messages[-1].role == "tool"
    assert repaired.messages[-1] is not tool
    assert messages[-1] is tool
    assert result.output == "     1\ta = 1\n"


def test_a_repair_right_after_the_user_adds_the_hint_as_a_user_message() -> None:
    messages = [ConversationMessage(role="user", blocks=[TextBlock(text="hi")])]
    req = ApiRequest(model="m", system="s", messages=messages)

    repaired = ToolCallRepairState().repaired_request(req)

    assert repaired.messages[-1] == hint_message()
    assert len(messages) == 1
