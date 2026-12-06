"""モデルが替わった後も、役割を設定していない送り先はそのときのセッションのモデルで送る。"""

from __future__ import annotations

from pathlib import Path

import pytest

import satsumaestro.orchestration.hook as hook_module
from satsumaestro.config.models import HookConfig, ModelRoles, ProviderConfig, RuntimeConfig
from satsumaestro.engine.events import MessageStop, TextDelta, ToolUse
from satsumaestro.engine.provider_switch import build_compactor
from satsumaestro.engine.subagent import RuntimeFactory, resolve_subagent_type
from satsumaestro.hooks.runner import HookRunner
from satsumaestro.orchestration.hook import DecompositionCoordinator
from satsumaestro.security.enforcer import PermissionMode
from satsumaestro.security.policy import default_policy
from satsumaestro.session.models import ConversationMessage, Session, TextBlock
from satsumaestro.session.store import new_session
from satsumaestro.tools import default_registry
from tests.fixtures.mock_provider import MockProvider

_STARTUP, _SWITCHED = "startup-model", "switched-model"


def _session(tmp_path: Path, model: str) -> Session:
    session = new_session(tmp_path, model)
    session.messages.extend(
        ConversationMessage(
            role="user" if i % 2 == 0 else "assistant",
            blocks=[TextBlock(text=f"message {i} " + "x" * 300)],
        )
        for i in range(10)
    )
    return session


def _summary_provider() -> MockProvider:
    return MockProvider([TextDelta(text="- decided X"), MessageStop()])


async def test_the_summary_goes_to_the_model_switched_to(tmp_path: Path) -> None:
    provider = _summary_provider()
    compactor = build_compactor(RuntimeConfig(), provider, _STARTUP, {})  # type: ignore[arg-type]
    session = _session(tmp_path, _STARTUP)
    session.model = _SWITCHED  # /model で替えた（--resume で保存されたモデルに戻ったときも同じ）

    outcome = await compactor.acompact(session)

    assert outcome is not None
    assert outcome.used_llm is True
    assert [req.model for req in provider.requests] == [_SWITCHED]


async def test_a_configured_summarize_role_keeps_its_model(tmp_path: Path) -> None:
    cfg = RuntimeConfig(provider=ProviderConfig(roles=ModelRoles(summarize=_STARTUP)))
    provider = _summary_provider()
    compactor = build_compactor(cfg, provider, _STARTUP, {})  # type: ignore[arg-type]
    session = _session(tmp_path, _SWITCHED)

    outcome = await compactor.acompact(session)

    assert outcome is not None
    assert outcome.used_llm is True
    assert [req.model for req in provider.requests] == [_STARTUP]


# ── サブエージェント ──
def _factory(
    cfg: RuntimeConfig, session: Session, tmp_path: Path
) -> tuple[RuntimeFactory, list[str]]:
    built: list[str] = []

    def builder(model: str) -> MockProvider:
        built.append(model)
        return MockProvider([TextDelta(text="child"), MessageStop()])

    factory = RuntimeFactory(
        provider=MockProvider([TextDelta(text="parent"), MessageStop()]),  # type: ignore[arg-type]
        model=_STARTUP,
        config=cfg,
        tools=default_registry(),
        policy=default_policy(PermissionMode.WORKSPACE_WRITE),
        hooks=HookRunner(HookConfig(), tmp_path),
        cwd=tmp_path,
        provider_builder=builder,  # type: ignore[arg-type]
        session=session,
    )
    return factory, built


def test_a_subagent_follows_the_model_switched_to(tmp_path: Path) -> None:
    session = new_session(tmp_path, _STARTUP)
    factory, built = _factory(RuntimeConfig(), session, tmp_path)
    session.model = _SWITCHED

    child = factory.build_child(preset=resolve_subagent_type("Explore"), depth=1)

    assert child.session.model == _SWITCHED
    # 親が今使っているモデルと同じなので、親の provider を共有する（別に組まない）。
    assert child.provider is factory.provider and built == []


def test_a_configured_subagent_role_keeps_its_model(tmp_path: Path) -> None:
    cfg = RuntimeConfig(provider=ProviderConfig(roles=ModelRoles(subagent=_STARTUP)))
    session = new_session(tmp_path, _SWITCHED)
    factory, built = _factory(cfg, session, tmp_path)

    child = factory.build_child(preset=resolve_subagent_type("Explore"), depth=1)

    assert child.session.model == _STARTUP and built == [_STARTUP]


# ── 自動タスク分解 ──
def _coordinator(
    cfg: RuntimeConfig, session: Session, provider: object, built: list[str], tmp_path: Path
) -> DecompositionCoordinator:
    def builder(model: str) -> object:
        built.append(model)
        return provider

    return DecompositionCoordinator(
        orchestrator=object(),  # type: ignore[arg-type]
        config=cfg,
        provider=provider,  # type: ignore[arg-type]
        session=session,
        cwd=tmp_path,
        env={},
        provider_builder=builder,  # type: ignore[arg-type]
    )


async def test_decomposition_follows_the_model_switched_to(tmp_path: Path) -> None:
    provider = MockProvider(
        [ToolUse(id="d1", name="decompose_plan", input={"single": True}), MessageStop()]
    )
    built: list[str] = []
    session = new_session(tmp_path, _STARTUP)
    coordinator = _coordinator(RuntimeConfig(), session, provider, built, tmp_path)
    session.model = _SWITCHED

    plan = await coordinator._decompose("look into A and into B", max_subtasks=6)

    assert plan is not None and plan.single
    assert [req.model for req in provider.requests] == [_SWITCHED] and built == []


async def test_the_parallelism_estimate_is_kept_per_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    estimated: list[str] = []

    async def fake_estimate(**kwargs: object) -> int:
        estimated.append(str(kwargs["cache_key"]).rsplit("+", 1)[-1])
        return 2

    monkeypatch.setattr(hook_module, "estimate_parallelism", fake_estimate)
    session = new_session(tmp_path, _STARTUP)
    coordinator = _coordinator(RuntimeConfig(), session, object(), [], tmp_path)

    await coordinator._capacity()
    await coordinator._capacity()  # 同じモデルなら見積もり直さない
    session.model = _SWITCHED
    await coordinator._capacity()

    assert estimated == [_STARTUP, _SWITCHED]
