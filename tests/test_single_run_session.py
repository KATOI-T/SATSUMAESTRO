"""What the session section tells the model in a single non-interactive run."""

from __future__ import annotations

from satsumaestro.cli.app import _prompt_builder
from satsumaestro.config.models import RuntimeConfig
from satsumaestro.prompt.builder import SystemPromptBuilder, TurnContext
from satsumaestro.tools import default_registry

_CARRY_OUT = (
    "Treat a request to make, set up, change or fix something as work to carry out on this "
    "machine, which is the one the request is about unless it names another: run the commands "
    "and create or edit the files it needs with your tools, installing packages, writing "
    "outside the working directory with bash and starting services where the request needs "
    "them, instead of describing the steps, and attempt it before saying it cannot be done."
)
_QUESTION = "A request that only asks a question is answered in the reply."


def _static(builder: SystemPromptBuilder) -> str:
    turn = TurnContext(instructions="", environment="", git="")
    return builder.compose("gpt-oss:120b", RuntimeConfig(), None, turn).static


def _session(text: str) -> str:
    return text.partition("# Session\n")[2].partition("\n\n")[0]


def test_single_run_tells_the_model_to_carry_the_work_out() -> None:
    """利用者がいない実行では、手順の説明で終えずに道具で仕上げるよう伝える。"""
    session = _session(_static(SystemPromptBuilder(surface="prompt")))
    assert _CARRY_OUT in session
    assert session.index("finish the task in this turn") < session.index(_CARRY_OUT)


def test_single_run_still_answers_a_question_in_the_reply() -> None:
    """質問だけの依頼は、ファイルを作らず返事で答える。"""
    session = _session(_static(SystemPromptBuilder(surface="prompt")))
    assert _QUESTION in session
    assert session.index(_CARRY_OUT) < session.index(_QUESTION)


def test_repl_and_default_sessions_do_not_carry_the_sentence() -> None:
    """REPLと評価の経路のsystem promptは変えない。"""
    for surface in ("repl", ""):
        text = _static(SystemPromptBuilder(surface=surface))
        assert "work to carry out on this machine" not in text
        assert _QUESTION not in text


def test_the_prompt_command_builds_the_single_run_session() -> None:
    """`prompt`コマンドの組み立てだけがこの文を持ち、REPLの組み立ては持たない。"""
    cfg = RuntimeConfig()
    once = _static(_prompt_builder(cfg, default_registry(), [], interactive=False))
    repl = _static(_prompt_builder(cfg, default_registry(), [], interactive=True))
    assert _CARRY_OUT in once
    assert _CARRY_OUT not in repl
