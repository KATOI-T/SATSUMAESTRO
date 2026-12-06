"""リスト・オブジェクトを取る引数に文字列が届いたときの読み直し。"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel, ValidationError

# pydantic が「リストでない」「辞書でない」と断った項目だけを読み直す。文字列を受け取る項目
# （write_file の content など）は、中身が JSON に見えても触らない。
_WANTS_LIST = frozenset({"list_type", "tuple_type", "set_type", "frozen_set_type"})
_WANTS_OBJECT = frozenset({"dict_type", "model_type", "model_attributes_type", "dataclass_type"})

# 文字列（閉じていなければ末尾まで）か、``{``・``,`` の後の鍵（``,content":``・``,status:``）。
# 文字列を先に丸ごと読み飛ばすので、値の中の ``, note:`` や ``{id:`` は鍵に見えても触らない。
# 文字列はどの頭からも必ず一致させる（一致しない頭があると、頭ごとに末尾まで読み直す）。
_STRING_OR_KEY = re.compile(
    r""""(?:[^"\\]|\\.)*(?:"|\\?\Z)|([{,]\s*)"?([A-Za-z_][A-Za-z0-9_]*)"?(\s*:)""", re.DOTALL
)

# 読めない文字列は、形の崩れ（JSONDecodeError）のほかに、深い入れ子で RecursionError、桁数の
# 上限を超える整数で ValueError、対のないサロゲートで UnicodeEncodeError を出す。拾わないと、
# モデルの書いた 1 つの値でターンごと落ちる。
_UNREADABLE = (ValueError, RecursionError)


def looks_like_json(value: object) -> bool:
    """``[``・``{`` で始まる文字列か。"""
    return isinstance(value, str) and value.lstrip()[:1] in ("[", "{")


def _quote_keys(text: str) -> str:
    """鍵の前後に ``"`` をそろえた文字列（文字列の値はそのまま）。"""
    return _STRING_OR_KEY.sub(lambda m: m[0] if m[1] is None else f'{m[1]}"{m[2]}"{m[3]}', text)


def _loads(text: str) -> Any:
    """JSON として読んだ値（値の中の生の改行・タブは通し、保存できない値は断る）。"""
    # モデルは値の中の改行やタブを ``\n`` と書かずにそのまま書くことがある。対のないサロゲート
    # （``\ud800``）は読めてしまうが UTF-8 に直せず会話の保存で落ちるので、同じ直し方で確かめる。
    value = json.loads(text, strict=False)
    json.dumps(value, ensure_ascii=False).encode("utf-8")
    return value


def read_json_text(text: str, *, want_list: bool) -> list[Any] | dict[str, Any] | None:
    """文字列を JSON として読む。読めなければ鍵の ``"`` を補ってもう一度読む。"""
    # 形（リストか辞書か）が違えば None。補うのは読めなかったときだけなので、正しい JSON の
    # 中身は変えない。
    for repair in (False, True):
        try:
            value = _loads(_quote_keys(text) if repair else text)
        except _UNREADABLE:
            continue
        if want_list and isinstance(value, list):
            return value
        if not want_list and isinstance(value, dict):
            return value
        return None
    return None


def reread_string_args(model: type[BaseModel], raw: Mapping[str, Any]) -> dict[str, Any] | None:
    """リスト・オブジェクトの項目に届いた文字列を読み直した入力（無ければ None）。"""
    if not any(looks_like_json(v) for v in raw.values()):
        return None
    try:
        model.model_validate(raw)
    except ValidationError as err:
        errors = err.errors()
    else:
        return None
    fixed = dict(raw)
    changed = False
    for item in errors:
        loc, kind = item["loc"], item["type"]
        if len(loc) != 1 or kind not in _WANTS_LIST | _WANTS_OBJECT:
            continue
        text = raw.get(str(loc[0]))
        if not isinstance(text, str) or not looks_like_json(text):
            continue
        value = read_json_text(text, want_list=kind in _WANTS_LIST)
        if value is not None:
            fixed[str(loc[0])] = value
            changed = True
    return fixed if changed else None


# 壊れた場所の前後に見せる字数。
_NEAR = 20


def _near(text: str, pos: int) -> str:
    """壊れた場所の前後の抜粋（空白はつめる）。"""
    return " ".join(text[max(0, pos - _NEAR) : pos + _NEAR].split())


def _refused(shape: str, sample: str, err: Exception) -> str:
    """形の崩れとは別の理由で読めなかったときの、検査の失敗の理由。"""
    if isinstance(err, RecursionError):
        why = "it is nested too deeply"
    elif isinstance(err, UnicodeEncodeError):
        why = f"it has an unpaired surrogate escape `\\u{ord(err.object[err.start]):04x}`"
    else:
        why = "a number in it has too many digits"
    return (
        f"expected {shape}, but got a string that cannot be read as JSON ({why}). "
        f"Send it as {shape} ({sample})."
    )


def describe_string_arg(kind: str, value: object) -> str | None:
    """リスト・オブジェクトの項目に文字列が届いたときの、検査の失敗の理由（無ければ None）。"""
    # pydantic の文（Input should be a valid list）は、文字列が届いたことも、中の JSON がどこで
    # 壊れているかも言わない。モデルは、この文の後に同じ入力を繰り返すことがある。
    if not isinstance(value, str) or kind not in _WANTS_LIST | _WANTS_OBJECT:
        return None
    want_list = kind in _WANTS_LIST
    shape, sample = ("a JSON array", "[...]") if want_list else ("a JSON object", "{...}")
    if not value.strip():
        return f"expected {shape}, but got an empty string. Send it as {shape} ({sample})."
    try:
        parsed = _loads(value)
    except json.JSONDecodeError as err:
        if not looks_like_json(value):
            return f"expected {shape}, but got plain text. Send it as {shape} ({sample})."
        broken = (
            f"expected {shape}, but got a string that is not valid JSON ({err.msg}: "
            f"character {err.pos}, near `{_near(value, err.pos)}`). Send it as {shape}, with "
            "every key and every string value in double quotes."
        )
        # 鍵の ``"`` の落ちは読み直しが補う。補っても残る壊れがあれば、読めなくしているのは
        # そちらなので、そちらの場所を言う（鍵を指すと、モデルは直らない所を直して送り直す）。
        fixed = _quote_keys(value)
        if fixed == value:
            return broken
        try:
            parsed = _loads(fixed)
        except json.JSONDecodeError as left:
            return (
                f"expected {shape}, but got a string that is not valid JSON even after quoting "
                f"its keys ({left.msg}, near `{_near(fixed, left.pos)}`). "
                f"Send it as {shape} ({sample})."
            )
        except _UNREADABLE as refused:
            return _refused(shape, sample, refused)
        if _has_shape(parsed, want_list):
            return broken  # 読み直さない場所（リストの中の項目など）に届いた。鍵の落ちが理由。
    except _UNREADABLE as refused:
        return _refused(shape, sample, refused)
    if _has_shape(parsed, want_list):
        return f"expected {shape}, but got it inside a string. Send {shape} itself, not a string."
    return f"expected {shape}, but the string holds another kind of value. Send it as {shape}."


def _has_shape(value: object, want_list: bool) -> bool:
    """値が、求めている入れ物（リストか辞書か）か。"""
    return isinstance(value, list if want_list else dict)


__all__ = ["describe_string_arg", "looks_like_json", "read_json_text", "reread_string_args"]
