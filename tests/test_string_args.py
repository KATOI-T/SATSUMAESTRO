"""リスト・オブジェクトの引数に文字列が届いたときの読み直し。"""

from __future__ import annotations

import json
import shlex
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel, ValidationError

from satsumaestro.config.models import HookConfig, RuntimeConfig
from satsumaestro.engine.events import AssistantEvent, MessageStop, TextDelta, ToolUse
from satsumaestro.engine.runtime import ConversationRuntime
from satsumaestro.engine.turn import NullRenderer
from satsumaestro.evals.models import TaskResult
from satsumaestro.hooks.runner import HookRunner
from satsumaestro.prompt.builder import SystemPromptBuilder
from satsumaestro.security.allowlist import PermissionResolver
from satsumaestro.security.enforcer import PermissionMode
from satsumaestro.security.policy import default_policy
from satsumaestro.session.models import TodoItem, ToolResultBlock, ToolUseBlock
from satsumaestro.session.store import JSONLSessionStore, new_session
from satsumaestro.tools import default_registry, string_args
from satsumaestro.tools.builtins.todo_write import TodoWrite
from satsumaestro.tools.builtins.write_file import WriteFile
from satsumaestro.tools.registry import describe_validation_error
from satsumaestro.tools.string_args import read_json_text, reread_string_args
from tests.fixtures.mock_provider import SequencedMockProvider

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "eval_ab_summary.py"

# 実機の記録の文字列。鍵の前の ``"`` だけが落ちた形・前後とも落ちた形・複数件。
_NO_OPENING_QUOTE = (
    '[{"activeForm":"デザインの設計",content":"Step 1: デザインの設計とコンセプトの詳細化 '
    '(~20 lines)",status:"in_progress"}]'
)
_ONE_KEY_BROKEN = (
    '[{"activeForm":"デザインの設計","content":"Step 1: デザインの設計とコンセプトの詳細化 '
    '(~20 lines)",status":"completed"}]'
)
_FOUR_ITEMS = (
    '[{"activeForm":"CSV エクスポートの要件の整理",content":"CSV エクスポートの要件の整理'
    '（評価の項目とそろえる）",status":"completed"},'
    '{"activeForm":"エクスポートの実装",content":"エクスポートの実装",status":"completed"},'
    '{"activeForm":"eval コマンドに --csv を足す",'
    'content":"eval コマンドに --csv を足す",status":"completed"},'
    '{"activeForm":"make check で確かめる",content":"make check で確かめる",status":"completed"}]'
)


class _Shapes(BaseModel):
    names: list[str] = []
    options: dict[str, int] = {}
    item: TodoItem | None = None
    text: str = ""


# ── JSON として読む ──


@pytest.mark.parametrize(
    ("text", "items", "last_status"),
    [
        (_NO_OPENING_QUOTE, 1, "in_progress"),
        (_ONE_KEY_BROKEN, 1, "completed"),
        (_FOUR_ITEMS, 4, "completed"),
    ],
)
def test_recorded_strings_are_read_and_pass_validation(
    text: str, items: int, last_status: str
) -> None:
    with pytest.raises(ValueError):
        json.loads(text)
    fixed = reread_string_args(TodoWrite.Input, {"todos": text})
    assert fixed is not None
    todos = TodoWrite.Input.model_validate(fixed).todos
    assert len(todos) == items
    assert todos[-1].status == last_status
    assert todos[0].content.startswith(("Step 1: デザインの設計", "CSV エクスポート"))


def test_valid_json_is_read_without_trying_the_repair(monkeypatch: pytest.MonkeyPatch) -> None:
    def never(text: str) -> str:
        raise AssertionError("そのまま読める JSON で、鍵の補いを作った")

    monkeypatch.setattr(string_args, "_quote_keys", never)
    text = '[{"content":"a, b: c","status":"pending"}]'
    assert read_json_text(text, want_list=True) == [{"content": "a, b: c", "status": "pending"}]


# 鍵の引用符を補うとき、文字列の値の中の「, 語:」「{語:」には触らない。
@pytest.mark.parametrize(
    ("text", "content"),
    [
        ('[{"content":"a, b: c",status:"pending"}]', "a, b: c"),
        (
            '[{"content":"Update type {id: number, name: string}",status:"pending"}]',
            "Update type {id: number, name: string}",
        ),
        (
            '[{"content":"Fix parser, note: check the cache",status":"pending"}]',
            "Fix parser, note: check the cache",
        ),
        ('[{"content":"say \\"hi\\", ok: yes",status:"pending"}]', 'say "hi", ok: yes'),
        ('[{content:"x, status: done",status:"pending"}]', "x, status: done"),
        # 鍵の後ろの ``"`` だけが落ちた形。
        ('[{"content:"x, y: z","status:"pending"}]', "x, y: z"),
    ],
)
def test_keys_are_quoted_without_touching_string_values(text: str, content: str) -> None:
    assert read_json_text(text, want_list=True) == [{"content": content, "status": "pending"}]
    fixed = reread_string_args(TodoWrite.Input, {"todos": text})
    assert fixed == {"todos": [{"content": content, "status": "pending"}]}


@pytest.mark.parametrize(
    "text",
    [
        '[{"content":"say "hi", ok: yes",status:"pending"}]',  # 値の中に生の引用符
        '[{content="x",status:"pending"}]',  # ``:`` でなく ``=``
        '[{"content":"x",status:"pend',  # 鍵を補っても途中で切れている
    ],
)
def test_a_repair_that_does_not_parse_is_given_up(text: str) -> None:
    assert read_json_text(text, want_list=True) is None
    assert reread_string_args(TodoWrite.Input, {"todos": text}) is None


@pytest.mark.parametrize(
    "text",
    [
        '[{"content":"line1\nline2","status":"pending"}]',
        '[{"content":"line1\nline2",status:"pending"}]',
        '[{"content":"line1\tline2",status":"pending"}]',
    ],
)
def test_a_raw_control_character_inside_a_string_value_is_read(text: str) -> None:
    # モデルが値の中の改行やタブを ``\n`` と書かず、そのまま書いた形。
    with pytest.raises(ValueError):
        json.loads(text)
    fixed = reread_string_args(TodoWrite.Input, {"todos": text})
    assert fixed is not None
    (todo,) = TodoWrite.Input.model_validate(fixed).todos
    assert todo.content in ("line1\nline2", "line1\tline2")


def test_a_long_string_that_never_closes_is_given_up_in_one_pass() -> None:
    # 閉じない文字列の中に ``\"`` が続く形。文字列の頭ごとに末尾まで読むと、この長さで 20 秒かかる
    # （1 回で読めば 1 ミリ秒ほど）。
    started = time.perf_counter()
    assert read_json_text('[{a:"' + '\\"' * 50_000, want_list=True) is None
    assert read_json_text('[{a:"' + '\\"' * 50_000 + "\\", want_list=True) is None
    assert time.perf_counter() - started < 2.0


def test_a_surrogate_pair_escape_is_read() -> None:
    text = '[{"content":"ok \\ud83d\\ude00",status:"pending"}]'
    assert read_json_text(text, want_list=True) == [{"content": "ok 😀", "status": "pending"}]


@pytest.mark.parametrize(
    ("text", "want_list"),
    [
        ('{"content":"x"}', True),  # リストの項目に辞書
        ("[1, 2]", False),  # 辞書の項目にリスト
        ("{.venv,.git}", True),  # JSON でない（シェルの波括弧）
        ("[", True),
    ],
)
def test_a_wrong_shape_or_unreadable_text_is_not_read(text: str, want_list: bool) -> None:
    assert read_json_text(text, want_list=want_list) is None


# JSON の読み手が、形の崩れとは別の理由で断る文字列。深い入れ子は RecursionError、桁の多い
# 整数は桁数の上限の ValueError になり、どちらも JSONDecodeError ではない。対のないサロゲートの
# ``\\uXXXX`` は読めてしまうが、UTF-8 に直せない文字になり、会話の保存で落ちる。
_REFUSED = [
    pytest.param("[" * 100_000, "it is nested too deeply", id="nested-too-deeply"),
    pytest.param(f"[{'9' * 5000}]", "a number in it has too many digits", id="too-many-digits"),
    pytest.param(
        '[{"content":"x\\ud800","status":"pending"}]',
        "it has an unpaired surrogate escape `\\ud800`",
        id="unpaired-surrogate",
    ),
    pytest.param(
        '[{"content":"x\\udc00",status:"pending"}]',
        "it has an unpaired surrogate escape `\\udc00`",
        id="unpaired-surrogate-and-a-bare-key",
    ),
]


@pytest.mark.parametrize(("text", "why"), _REFUSED)
def test_a_string_the_json_reader_refuses_is_not_read(text: str, why: str) -> None:
    assert read_json_text(text, want_list=True) is None
    assert reread_string_args(TodoWrite.Input, {"todos": text}) is None


# ── 入力の読み直し ──


def test_each_container_shape_is_read() -> None:
    raw: dict[str, Any] = {
        "names": '["a", "b"]',
        "options": '{"depth": 2}',
        "item": '{content:"x",status:"pending"}',
        "text": '{"keep": "as text"}',
    }
    fixed = reread_string_args(_Shapes, raw)
    assert fixed == {
        "names": ["a", "b"],
        "options": {"depth": 2},
        "item": {"content": "x", "status": "pending"},
        "text": '{"keep": "as text"}',
    }
    assert raw["names"] == '["a", "b"]'  # 元の入力は書き換えない


def test_text_fields_keep_json_looking_content() -> None:
    raw = {"path": "data.json", "content": '[{"a": 1}]'}
    assert reread_string_args(WriteFile.Input, raw) is None


def test_inputs_without_json_looking_strings_are_left_alone() -> None:
    assert reread_string_args(TodoWrite.Input, {"todos": "write the tests"}) is None
    assert reread_string_args(TodoWrite.Input, {"todos": [{"content": "x"}]}) is None
    assert reread_string_args(TodoWrite.Input, {}) is None


def _message(raw: dict[str, Any]) -> str:
    with pytest.raises(ValidationError) as caught:
        TodoWrite.Input.model_validate(raw)
    return describe_validation_error("todo_write", TodoWrite.Input, caught.value)


def _reason(raw: dict[str, Any]) -> str:
    head, reason, fields = _message(raw).split("\n")
    assert (head, fields) == ("invalid input for tool todo_write:", "Required fields: todos.")
    return reason


def test_a_reread_list_with_a_bad_item_still_reports_the_item() -> None:
    # 読み直した後の検査の失敗は、リストでないことではなく、項目の中身を指す。
    text = '[{"content":"x","status":"in-progress"}]'
    fixed = reread_string_args(TodoWrite.Input, {"todos": text})
    assert fixed == {"todos": [{"content": "x", "status": "in-progress"}]}
    assert _reason(fixed) == (
        "field `todos.0.status`: Input should be 'pending', 'in_progress' or 'completed'"
    )


def test_values_that_are_not_strings_keep_the_plain_reason() -> None:
    assert _reason({"todos": 5}) == "field `todos`: Input should be a valid list"
    assert _reason({"todos": [{"content": "x", "status": "in-progress"}]}) == (
        "field `todos.0.status`: Input should be 'pending', 'in_progress' or 'completed'"
    )


# ── 読み直せなかったときの文 ──

# 出力の途中で切れた形。鍵の引用符を補っても読めない。
_CUT_OFF = '[{"content":"Write the tests","status":"pend'
_CUT_OFF_MESSAGE = (
    "invalid input for tool todo_write:\n"
    "field `todos`: expected a JSON array, but got a string that is not valid JSON "
    '(Unterminated string starting at: character 39, near `the tests","status":"pend`). '
    "Send it as a JSON array, with every key and every string value in double quotes.\n"
    "Required fields: todos."
)


def test_a_cut_off_string_says_where_the_json_breaks() -> None:
    assert _message({"todos": _CUT_OFF}) == _CUT_OFF_MESSAGE


def test_a_broken_key_the_repair_cannot_fix_is_shown() -> None:
    assert _reason({"todos": '[{"content":"a",status="pending"}]'}) == (
        "field `todos`: expected a JSON array, but got a string that is not valid JSON "
        "(Expecting property name enclosed in double quotes: character 16, near "
        '`[{"content":"a",status="pending"}]`). '
        "Send it as a JSON array, with every key and every string value in double quotes."
    )


# 鍵の ``"`` の落ちと、別の壊れが重なった形。鍵は読み直しが補えるので、失敗の文は残る方を指す。
@pytest.mark.parametrize(
    ("text", "what"),
    [
        (
            '[{"content":"x",status:"pend',
            'Unterminated string starting at, near `ntent":"x","status":"pend`',
        ),
        ('[{content:"x",status:"pending"}] done', 'Extra data, near `status":"pending"}] done`'),
    ],
)
def test_a_break_left_after_quoting_the_keys_is_the_one_reported(text: str, what: str) -> None:
    assert _reason({"todos": text}) == (
        "field `todos`: expected a JSON array, but got a string that is not valid JSON "
        f"even after quoting its keys ({what}). Send it as a JSON array ([...])."
    )


def test_a_trailing_comma_is_reported_instead_of_the_key_the_reread_can_quote() -> None:
    # 末尾のカンマの文と場所は Python の版で 1 字ずれるので、前後の抜粋の終わりで見る。
    reason = _reason({"todos": '[{"content":"a",status:"pending",}]'})
    assert "even after quoting its keys (" in reason
    assert '"status":"pending",}]`). Send it as a JSON array ([...]).' in reason


def test_a_string_inside_a_list_keeps_the_reason_about_its_keys() -> None:
    # リストの中の項目は読み直さないので、鍵の ``"`` の落ちが、そのまま読めない理由になる。
    assert _reason({"todos": ['{content:"x",status:"pending"}']}) == (
        "field `todos.0`: expected a JSON object, but got a string that is not valid JSON "
        "(Expecting property name enclosed in double quotes: character 1, near "
        '`{content:"x",status:"`). '
        "Send it as a JSON object, with every key and every string value in double quotes."
    )


def test_a_raw_newline_is_not_blamed_when_something_else_breaks_the_json() -> None:
    # 値の中の生の改行は読めるので、失敗の文は、読めなくしている方の場所を指す。
    reason = _reason({"todos": '[{"content":"line1\nline2","status":"pend'})
    assert "Invalid control character" not in reason
    assert reason.startswith(
        "field `todos`: expected a JSON array, but got a string that is not valid JSON "
        '(Unterminated string starting at: character 35, near `ne1 line2","status":"pend`).'
    )


@pytest.mark.parametrize(
    ("value", "reason"),
    [
        ("write the tests", "but got plain text. Send it as a JSON array ([...])."),
        ("", "but got an empty string. Send it as a JSON array ([...])."),
        (
            '{"content":"x"}',
            "but the string holds another kind of value. Send it as a JSON array.",
        ),
        # 鍵の ``"`` を補えば読めるが、形が違う。
        (
            '{content:"x",status:"pending"}',
            "but the string holds another kind of value. Send it as a JSON array.",
        ),
        # 読み直しを通らない経路（フックが書き換えた入力など）で届いた、読める JSON の文字列。
        (
            '[{"content":"x"}]',
            "but got it inside a string. Send a JSON array itself, not a string.",
        ),
    ],
)
def test_other_strings_say_what_arrived(value: str, reason: str) -> None:
    assert _reason({"todos": value}) == f"field `todos`: expected a JSON array, {reason}"


def test_an_object_field_asks_for_an_object() -> None:
    with pytest.raises(ValidationError) as caught:
        _Shapes.model_validate({"options": "depth=2"})
    message = describe_validation_error("shapes", _Shapes, caught.value)
    assert "field `options`: expected a JSON object, but got plain text." in message
    assert "Send it as a JSON object ({...})." in message


@pytest.mark.parametrize(("text", "why"), _REFUSED)
def test_a_string_the_json_reader_refuses_says_why(text: str, why: str) -> None:
    assert _reason({"todos": text}) == (
        "field `todos`: expected a JSON array, but got a string that cannot be read as JSON "
        f"({why}). Send it as a JSON array ([...])."
    )


# ── ターンを通す ──


def _runtime(
    tmp_path: Path, scripts: list[list[AssistantEvent]], *, pre_tool_use: tuple[str, ...] = ()
) -> ConversationRuntime:
    return ConversationRuntime(
        session=new_session(tmp_path, "mock-model"),
        provider=SequencedMockProvider(scripts),  # type: ignore[arg-type]
        tools=default_registry(),
        policy=PermissionResolver(default_policy(PermissionMode.DANGER_FULL_ACCESS), []),
        prompt_builder=SystemPromptBuilder(),
        store=JSONLSessionStore(),
        hooks=HookRunner(HookConfig(pre_tool_use=list(pre_tool_use)), tmp_path),
        config=RuntimeConfig(),
    )


class _Screen(NullRenderer):
    def __init__(self) -> None:
        self.started: list[ToolUse] = []

    def on_tool_start(self, call: ToolUse) -> None:
        self.started.append(call)


_DONE: list[AssistantEvent] = [TextDelta(text="done"), MessageStop()]


async def test_todo_write_runs_with_the_recorded_string(tmp_path: Path) -> None:
    call: list[AssistantEvent] = [
        ToolUse(id="c1", name="todo_write", input={"todos": _NO_OPENING_QUOTE}),
        MessageStop(),
    ]
    rt = _runtime(tmp_path, [call, _DONE])

    summary = await rt.run_turn("q")

    blocks = [b for m in rt.session.messages for b in m.blocks]
    (result,) = (b for b in blocks if isinstance(b, ToolResultBlock))
    assert not result.is_error, result.output
    assert [t.status for t in rt.session.todos] == ["in_progress"]
    assert rt.session.todos[0].content.startswith("Step 1: デザインの設計")
    assert summary.tool_arg_rereads == 1
    # 会話に残る呼び出しは、モデルが書いたままにする（次の要求の頭を変えない）。
    (used,) = (b for b in blocks if isinstance(b, ToolUseBlock))
    assert used.input == {"todos": _NO_OPENING_QUOTE}


async def test_the_screen_and_the_hook_see_the_reread_input(tmp_path: Path) -> None:
    call: list[AssistantEvent] = [
        ToolUse(id="c1", name="todo_write", input={"todos": _NO_OPENING_QUOTE}),
        MessageStop(),
    ]
    hook = tmp_path / "hook.py"
    hook.write_text(
        "import sys\nopen('hook-input.json', 'wb').write(sys.stdin.buffer.read())\n", "utf-8"
    )
    command = shlex.join([sys.executable, str(hook)])
    rt = _runtime(tmp_path, [call, _DONE], pre_tool_use=(command,))
    screen = _Screen()

    await rt.run_turn("q", render=screen)

    (shown,) = screen.started
    assert [t["status"] for t in shown.input["todos"]] == ["in_progress"]
    seen = json.loads((tmp_path / "hook-input.json").read_text("utf-8"))
    assert seen["tool"] == "todo_write"
    assert [t["status"] for t in seen["input"]["todos"]] == ["in_progress"]


async def test_an_unreadable_string_still_fails_and_is_not_counted(tmp_path: Path) -> None:
    call: list[AssistantEvent] = [
        ToolUse(id="c1", name="todo_write", input={"todos": _CUT_OFF}),
        MessageStop(),
    ]
    rt = _runtime(tmp_path, [call, _DONE])

    summary = await rt.run_turn("q")

    (result,) = (b for m in rt.session.messages for b in m.blocks if isinstance(b, ToolResultBlock))
    assert result.is_error
    assert result.output == f"invalid input: {_CUT_OFF_MESSAGE}"
    assert summary.tool_arg_rereads == 0


@pytest.mark.parametrize(("text", "why"), _REFUSED)
async def test_a_string_the_json_reader_refuses_fails_the_call_not_the_turn(
    tmp_path: Path, text: str, why: str
) -> None:
    call: list[AssistantEvent] = [
        ToolUse(id="c1", name="todo_write", input={"todos": text}),
        MessageStop(),
    ]
    rt = _runtime(tmp_path, [call, _DONE, _DONE])

    summary = await rt.run_turn("q")

    (result,) = (b for m in rt.session.messages for b in m.blocks if isinstance(b, ToolResultBlock))
    assert result.is_error
    assert result.output == (
        "invalid input: invalid input for tool todo_write:\n"
        "field `todos`: expected a JSON array, but got a string that cannot be read as JSON "
        f"({why}). Send it as a JSON array ([...]).\n"
        "Required fields: todos."
    )
    assert summary.tool_arg_rereads == 0
    assert rt.session.todos == []
    # 断った値が会話の状態に残らず、次のターンも保存まで通る。
    await rt.run_turn("again")


# ── 評価の集計 ──


def test_old_reports_read_as_zero() -> None:
    old = TaskResult.model_validate({"task_id": "t", "passed": True})
    assert old.tool_arg_rereads == 0


def test_ab_summary_folds_the_count(tmp_path: Path) -> None:
    before = tmp_path / "b.json"
    before.write_text(json.dumps({"results": [{"task_id": "t", "passed": True}]}), "utf-8")
    after = tmp_path / "a.json"
    after.write_text(
        json.dumps({"results": [{"task_id": "t", "passed": True, "tool_arg_rereads": 2}]}),
        "utf-8",
    )
    out = subprocess.run(
        [sys.executable, str(_SCRIPT), "--title", "t", "--before", str(before)]
        + ["--after", str(after)],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert "| 文字列で届いた引数を読み直し | 0.0 | 2.0 | +2.0 |" in out
