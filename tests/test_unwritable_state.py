"""セッションや信頼の記録を書けなくても、コマンドとターンを止めずに知らせる。"""

from __future__ import annotations

import errno
import inspect
import io
import json
import os
import re
from pathlib import Path
from typing import Any

import httpx
import pytest
from rich.console import Console
from typer.testing import CliRunner

import satsumaestro.cli.app as cli_app
from satsumaestro.cli import repl as repl_mod
from satsumaestro.cli.commands import cycle_main_mode
from satsumaestro.cli.trust_gate import TrustBasis, decide_trust
from satsumaestro.config.models import RuntimeConfig
from satsumaestro.engine.runtime import ConversationRuntime
from satsumaestro.security.trust import TrustStore
from satsumaestro.session.store import JSONLSessionStore
from tests.test_p153_missing_model import _ollama
from tests.test_provider_switch import _runtime
from tests.test_repl_without_connection import _mock_builds, _Steps

_OLLAMA = "http://10.0.0.9:11434"
_MODEL = "gpt-oss:120b"
_NOT_SAVED = "セッションを保存できません"
_COMMAND_FAILED = "コマンド実行に失敗しました"


def _block_sessions(root: Path) -> Path:
    """セッションの置き場所と同じ名前のファイルを置き、そこにフォルダを作れなくする。"""
    blocker = root / ".satsuma" / "sessions"
    blocker.parent.mkdir()
    blocker.write_text("", encoding="utf-8")
    return blocker


def _settings(provider: dict[str, Any]) -> None:
    path = Path(os.environ["SATSUMA_CONFIG_HOME"]) / "settings.json"
    path.write_text(json.dumps({"provider": provider}), encoding="utf-8")


@pytest.fixture
def ollama(monkeypatch: pytest.MonkeyPatch) -> None:
    """``_MODEL`` だけを持つ Ollama の代役。"""
    real = httpx.AsyncClient

    def client(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        kwargs["transport"] = httpx.MockTransport(_ollama([_MODEL]))
        return real(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", client)


async def _repl(
    monkeypatch: pytest.MonkeyPatch, root: Path, steps: list[Any]
) -> tuple[ConversationRuntime, str]:
    monkeypatch.setattr(cli_app, "_err_console", Console(record=True))
    rt, prompter, render = await cli_app._assemble_runtime(
        None, root, interactive=True, trusted=True
    )
    monkeypatch.setattr(repl_mod, "PromptSession", lambda **_: _Steps(steps))
    monkeypatch.setattr(repl_mod, "mode_prompt_fragments", lambda _: "> ")
    console = Console(record=True, width=400)
    try:
        await repl_mod.run_repl(rt, prompter, render, console)  # type: ignore[arg-type]
    finally:
        await cli_app._shutdown(rt.mcp, rt.rag, rt.orchestrator, rt.background, rt.lsp)
    return rt, console.export_text()


def test_a_failed_save_is_told_once_until_a_save_works(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rt = _runtime(tmp_path, RuntimeConfig(), "m")
    blocker = _block_sessions(tmp_path)

    assert rt.save_session() is False
    assert rt.save_session() is False
    notes = rt.take_session_notes()
    assert len(notes) == 1 and _NOT_SAVED in notes[0]
    assert str(blocker) in notes[0]
    assert rt.take_session_notes() == []

    blocker.unlink()
    assert rt.save_session() is True
    assert JSONLSessionStore().path_for(tmp_path, rt.session.session_id).is_file()
    assert rt.take_session_notes() == []

    def full(session: object) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(rt.store, "save", full)
    assert rt.save_session() is False
    again = rt.take_session_notes()
    assert len(again) == 1 and "No space left on device" in again[0]
    assert str(tmp_path) in again[0]


async def test_a_provider_switch_is_completed_and_the_failed_save_is_told(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, ollama: None
) -> None:
    _settings({"default_model": _MODEL})
    _block_sessions(tmp_path)

    rt, out = await _repl(monkeypatch, tmp_path, [f"/provider ollama {_OLLAMA}", "/mode plan"])

    assert f"provider → ollama（{_OLLAMA}/v1 · {_MODEL}）" in out
    assert _COMMAND_FAILED not in out
    assert out.count(_NOT_SAVED) == 1
    assert rt.unconnected is None and rt.session.model == _MODEL
    assert rt.config.provider.kind == "ollama"
    assert rt.session.mode.main == "plan"
    saved = json.loads(
        (Path(os.environ["SATSUMA_CONFIG_HOME"]) / "settings.json").read_text(encoding="utf-8")
    )
    assert saved["provider"]["kind"] == "ollama"


async def test_a_turn_runs_and_the_failed_save_is_told_once(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, ollama: None
) -> None:
    built = _mock_builds(monkeypatch)
    _settings({"kind": "ollama", "base_url": f"{_OLLAMA}/v1", "default_model": _MODEL})
    _block_sessions(tmp_path)

    rt, out = await _repl(monkeypatch, tmp_path, ["1+1", "2+2"])

    assert len(built[-1].requests) == 2
    assert [m.role for m in rt.session.messages] == ["user", "assistant", "user", "assistant"]
    assert out.count(_NOT_SAVED) == 1


def test_the_mode_key_does_not_raise_when_the_save_fails(tmp_path: Path) -> None:
    rt = _runtime(tmp_path, RuntimeConfig(), "m")
    _block_sessions(tmp_path)

    assert cycle_main_mode(rt).main == "plan"
    assert len(rt.take_session_notes()) == 1


def test_prompt_answers_and_tells_the_failed_save_on_stderr(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, ollama: None
) -> None:
    _mock_builds(monkeypatch)
    _settings({"kind": "ollama", "base_url": f"{_OLLAMA}/v1", "default_model": _MODEL})
    _block_sessions(tmp_path)
    errors = Console(record=True, width=400, file=io.StringIO())
    monkeypatch.setattr(cli_app, "_err_console", errors)

    args = ["prompt", "1+1", "--cwd", str(tmp_path), "--output-format", "json", "--trust"]
    result = CliRunner().invoke(cli_app.app, args)

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["final_text"] == "ok"
    assert errors.export_text().count(_NOT_SAVED) == 1


def test_the_session_is_saved_only_through_save_session(repo_root: Path) -> None:
    """保存の失敗を受け止める ``save_session`` を通らない保存を増やさない。"""
    direct = [
        f"{path.relative_to(repo_root).as_posix()}: {line.strip()}"
        for path in sorted((repo_root / "satsumaestro").rglob("*.py"))
        for line in path.read_text(encoding="utf-8").splitlines()
        if re.search(r"\bstore\.save\(", line)
    ]
    assert direct == ["satsumaestro/engine/runtime.py: self.store.save(self.session)"]
    assert "self.store.save(self.session)" in inspect.getsource(ConversationRuntime.save_session)


def _unwritable_trust_store(tmp_path: Path) -> TrustStore:
    """記録のフォルダと同じ名前のファイルがあり、書けない記録。"""
    blocker = tmp_path / "config-home"
    blocker.write_text("", encoding="utf-8")
    return TrustStore(blocker / "trusted.json")


def test_an_answer_of_yes_trusts_for_this_run_when_it_cannot_be_recorded(tmp_path: Path) -> None:
    store = _unwritable_trust_store(tmp_path)
    root = tmp_path / "work"
    root.mkdir()

    decision = decide_trust(root, trust_flag=False, ask=lambda _: "y", store=store)

    assert decision.trusted and decision.basis is TrustBasis.ANSWERED
    assert decision.record_error
    assert store.roots() == []

    recorded = decide_trust(root, trust_flag=False, ask=lambda _: "y", store=TrustStore(root / "t"))
    assert recorded.trusted and recorded.record_error is None


def test_the_startup_says_that_the_trust_was_not_recorded(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    blocker = tmp_path / "config-home"
    blocker.write_text("", encoding="utf-8")
    monkeypatch.setenv("SATSUMA_CONFIG_HOME", str(blocker))
    monkeypatch.setattr(cli_app, "_ask_trust", lambda _: "y")
    console = Console(record=True, width=400)
    monkeypatch.setattr(cli_app, "_console", console)

    assert cli_app._decide_trust(tmp_path, trust=False, interactive=True) is True

    shown = console.export_text()
    assert "信頼を記録できませんでした" in shown and "記録: " not in shown


@pytest.mark.parametrize("action", ["add", "remove"])
def test_the_trust_command_stops_with_the_reason_when_it_cannot_write(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, action: str
) -> None:
    home = tmp_path / "config-home"
    home.mkdir()
    monkeypatch.setenv("SATSUMA_CONFIG_HOME", str(home))
    root = tmp_path / "work"
    root.mkdir()
    TrustStore().trust(tmp_path / "other")
    if action == "remove":
        TrustStore().trust(root)

    def refuse(path: Path, text: str) -> None:
        raise PermissionError(13, "Permission denied", str(path))

    monkeypatch.setattr("satsumaestro.security.trust.write_text_atomic", refuse)
    result = CliRunner().invoke(cli_app.app, ["trust", action, "--cwd", str(root)])

    assert result.exit_code == 1
    assert not isinstance(result.exception, OSError)
    assert "信頼の記録を書けません" in result.output and "Permission denied" in result.output
