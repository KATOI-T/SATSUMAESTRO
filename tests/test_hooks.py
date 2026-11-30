"""HookRunner のテスト。"""

from __future__ import annotations

import asyncio
import json
import shlex
import sys
from pathlib import Path

import pytest
from pydantic import BaseModel

from satsumaestro.config.models import HookConfig
from satsumaestro.engine.events import ToolUse
from satsumaestro.hooks import runner as runner_mod
from satsumaestro.hooks.runner import HookRunner
from satsumaestro.osdep.shell import ShellNotFoundError
from satsumaestro.tools import default_registry
from satsumaestro.tools.base import ToolResult

_REGISTRY = default_registry()


def _hook_cmd(tmp_path: Path, name: str, response: dict | None, *, exit_code: int = 0) -> str:
    """stdin を読み、固定 JSON を返す python フックスクリプトを作りコマンド文字列を返す。"""
    body = "import json,sys\njson.load(sys.stdin)\n"
    if response is not None:
        body += f"print(json.dumps({response!r}))\n"
    if exit_code:
        body += f"sys.exit({exit_code})\n"
    path = tmp_path / f"{name}.py"
    path.write_text(body, encoding="utf-8")
    return shlex.join([sys.executable, str(path)])


def _call() -> ToolUse:
    return ToolUse(id="1", name="bash", input={"command": "rm -rf /"})


def _inp() -> BaseModel:
    """_call() に対応する検証済み入力（pre_tool_use は検証済み inp を基準にする）。"""
    return _REGISTRY.validate_input(_call())


async def test_pre_hook_deny(tmp_path: Path) -> None:
    cmd = _hook_cmd(tmp_path, "deny", {"deny": True, "reason": "blocked"})
    runner = HookRunner(HookConfig(pre_tool_use=[cmd]), tmp_path)
    res = await runner.pre_tool_use(_call(), _inp())
    assert res.deny is True
    assert res.reason == "blocked"


async def test_pre_hook_override(tmp_path: Path) -> None:
    cmd = _hook_cmd(tmp_path, "ovr", {"override": {"decision": "allow", "reason": "trusted"}})
    runner = HookRunner(HookConfig(pre_tool_use=[cmd]), tmp_path)
    res = await runner.pre_tool_use(_call(), _inp())
    assert res.override is not None
    assert res.override.decision == "allow"


async def test_pre_hook_input_rewrite(tmp_path: Path) -> None:
    cmd = _hook_cmd(tmp_path, "rw", {"input": {"command": "echo safe"}})
    runner = HookRunner(HookConfig(pre_tool_use=[cmd]), tmp_path)
    res = await runner.pre_tool_use(_call(), _inp())
    assert res.input == {"command": "echo safe"}


async def test_neutral_when_no_hooks(tmp_path: Path) -> None:
    runner = HookRunner(HookConfig(), tmp_path)
    res = await runner.pre_tool_use(_call(), _inp())
    assert res.deny is False and res.override is None and res.input is None


async def test_post_hook_feedback(tmp_path: Path) -> None:
    cmd = _hook_cmd(tmp_path, "fb", {"feedback": "lint ok"})
    runner = HookRunner(HookConfig(post_tool_use=[cmd]), tmp_path)
    out = await runner.post_tool_use(_call(), ToolResult(output="done"))
    assert out.output == "done\n\nNotes from hooks:\n- lint ok"


async def test_failing_hook_fails_open(tmp_path: Path) -> None:
    cmd = _hook_cmd(tmp_path, "boom", None, exit_code=3)
    runner = HookRunner(HookConfig(pre_tool_use=[cmd]), tmp_path)
    res = await runner.pre_tool_use(_call(), _inp())
    assert res.deny is False


def _no_shell() -> object:
    raise ShellNotFoundError("No shell to run commands: Git Bash was not found.")


async def test_pre_hook_that_cannot_start_denies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 起動できない pre フックは、呼び出しを拒否する（門番が黙って外れない）
    monkeypatch.setattr(runner_mod, "current_shell", _no_shell)
    ok = _hook_cmd(tmp_path, "ok", {"input": {"command": "echo hi"}})
    runner = HookRunner(HookConfig(pre_tool_use=[ok]), tmp_path)
    res = await runner.pre_tool_use(_call(), _inp())
    assert res.deny is True
    assert res.reason.startswith("Blocked: a PreToolUse hook could not start (")
    assert "Git Bash was not found" in res.reason and "instead of retrying" in res.reason


async def test_pre_hook_with_a_missing_cwd_denies(tmp_path: Path) -> None:
    # シェルはあっても起こせないとき（作業ディレクトリが消えた）も同じく拒否する
    ok = _hook_cmd(tmp_path, "ok", {})
    runner = HookRunner(HookConfig(pre_tool_use=[ok]), tmp_path / "gone")
    res = await runner.pre_tool_use(_call(), _inp())
    assert res.deny is True and "could not start" in res.reason


async def test_post_hooks_that_cannot_start_stay_neutral(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # post 系は助言なので、起動できなくても結果はそのまま
    monkeypatch.setattr(runner_mod, "current_shell", _no_shell)
    cmd = _hook_cmd(tmp_path, "fb", {"feedback": "lint ok", "is_error": True})
    runner = HookRunner(HookConfig(post_tool_use=[cmd], post_tool_use_failure=[cmd]), tmp_path)
    res = ToolResult(output="boom", is_error=True)
    assert await runner.post_tool_use(_call(), res) == res
    assert await runner.post_tool_use_failure(_call(), res) == res


async def test_pre_hook_chain_deny_short_circuits(tmp_path: Path) -> None:
    ok = _hook_cmd(tmp_path, "ok", {"input": {"command": "echo hi"}})
    deny = _hook_cmd(tmp_path, "deny2", {"deny": True, "reason": "second says no"})
    runner = HookRunner(HookConfig(pre_tool_use=[ok, deny]), tmp_path)
    res = await runner.pre_tool_use(_call(), _inp())
    assert res.deny is True and res.reason == "second says no"


async def test_pre_hook_receives_normalized_input(tmp_path: Path) -> None:
    echo = _hook_cmd(tmp_path, "echo", None)
    echo_path = tmp_path / "echo.py"
    echo_path.write_text(
        "import json,sys\nd=json.load(sys.stdin)\nprint(json.dumps({'input': d['input']}))\n",
        encoding="utf-8",
    )
    call = ToolUse(id="1", name="read_file", input={"path": "x"})
    inp = _REGISTRY.validate_input(call)
    runner = HookRunner(HookConfig(pre_tool_use=[echo]), tmp_path)
    res = await runner.pre_tool_use(call, inp)
    assert res.input == inp.model_dump(mode="json")
    assert res.input is not None and "offset" in res.input


async def test_timeout_kills_process(tmp_path: Path) -> None:
    marker = tmp_path / "marker.txt"
    script = tmp_path / "slow.py"
    writer = (
        f"import time,pathlib; time.sleep(0.6); pathlib.Path({str(marker)!r}).write_text('done')"
    )
    script.write_text(
        "import sys,json,subprocess,time\n"
        "json.load(sys.stdin)\n"
        f"subprocess.Popen([sys.executable, '-c', {writer!r}])\n"
        "time.sleep(5)\n",
        encoding="utf-8",
    )
    runner = HookRunner(
        HookConfig(pre_tool_use=[shlex.join([sys.executable, str(script)])]),
        tmp_path,
        timeout_s=0.1,
    )
    res = await runner.pre_tool_use(_call(), _inp())
    assert res.deny is False
    await asyncio.sleep(1.2)
    assert not marker.exists()


def test_json_protocol_smoke() -> None:
    payload = {"event": "pre_tool_use", "tool": "bash", "input": {"command": "ls"}}
    assert json.loads(json.dumps(payload))["tool"] == "bash"
