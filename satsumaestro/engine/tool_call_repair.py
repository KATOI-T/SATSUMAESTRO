"""tool_call 破損の 1 回リカバリ。"""

from __future__ import annotations

from dataclasses import dataclass

from satsumaestro.config.models import RuntimeConfig
from satsumaestro.engine.reminders import format_reminder
from satsumaestro.providers.base import ApiRequest
from satsumaestro.providers.retry import is_tool_call_parse_error
from satsumaestro.session.models import ConversationMessage, TextBlock, ToolResultBlock

_REPAIR_HINT = (
    "Your last reply was rejected by the server: its tool call had malformed JSON arguments. "
    "Re-issue the tool call with strictly valid JSON. Emit only the arguments you need; "
    "omit optional ones entirely rather than guessing values."
)


@dataclass(frozen=True)
class ToolCallRepairPolicy:
    """リカバリの有効・上限。"""

    enabled: bool = True
    max_repairs_per_turn: int = 1

    @classmethod
    def from_config(cls, config: RuntimeConfig) -> ToolCallRepairPolicy:
        return cls(
            enabled=config.tool_schema.repair_tool_calls,
            max_repairs_per_turn=config.tool_schema.max_repairs_per_turn,
        )


class ToolCallRepairState:
    """1 ターン分のリカバリ回数を持つ可変状態（``run_turn`` ごとに 1 個）。"""

    def __init__(self, policy: ToolCallRepairPolicy | None = None) -> None:
        self.policy = policy if policy is not None else ToolCallRepairPolicy()
        self.repairs = 0
        self.window = 0

    def new_section(self) -> None:
        """区間（段を渡す前・各段）が変わった。"""
        self.window = 0

    def should_repair(self, exc: BaseException) -> bool:
        """この失敗を誘導付きで投げ直すか。"""
        if not self.policy.enabled or self.window >= self.policy.max_repairs_per_turn:
            return False
        return is_tool_call_parse_error(exc)

    def repaired_request(self, req: ApiRequest) -> ApiRequest:
        """誘導を末尾に足した**コピー**を返し、リカバリ回数を 1 消費する。"""
        self.repairs += 1
        self.window += 1
        # ``req.messages`` は ``session.messages`` と同じリストなので、新しいリストを持つ写しを作る
        # （誘導を履歴へ漏らさない）。末尾がツール結果なら、user を足すと gpt-oss のテンプレートが
        # ターン内の思考を描かなくなるので、その写しの最後の結果に足す。
        messages = list(req.messages)
        last = messages[-1] if messages else None
        blocks = last.blocks if last is not None and last.role == "tool" else []
        if last is not None and blocks and isinstance(blocks[-1], ToolResultBlock):
            hinted = blocks[-1].model_copy(
                update={"output": blocks[-1].output + "\n\n" + format_reminder([_REPAIR_HINT])}
            )
            messages[-1] = last.model_copy(update={"blocks": [*blocks[:-1], hinted]})
        else:
            messages.append(hint_message())
        return req.model_copy(update={"messages": messages})


def hint_message() -> ConversationMessage:
    """誘導を user ロールの一時メッセージとして組む（末尾がツール結果でない要求に使う）。"""
    return ConversationMessage(role="user", blocks=[TextBlock(text=_REPAIR_HINT)])
