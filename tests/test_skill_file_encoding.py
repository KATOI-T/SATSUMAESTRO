"""A skill file that is not UTF-8 is left out of the skill list and does not stop the start."""

from __future__ import annotations

from pathlib import Path

import pytest

import satsumaestro.cli.app as cli_app
from satsumaestro.config.models import RuntimeConfig
from satsumaestro.skill.resolver import SkillLookupError, list_skills, resolve_skill
from satsumaestro.tools.builtins.skill import Skill, UntrustedSkill
from tests.test_p42_trust_cli import _assemble, _repo, _skill
from tests.test_p384_window_breakdown import _fit

_CP932 = b"---\nname: memo\ndescription: \x83\x81\x83\x82\n---\n\x8e\xe8\x8f\x87\n"
_OTHER_ENCODINGS = [
    pytest.param(_CP932, id="cp932"),
    pytest.param("---\nname: memo\n---\nsteps\n".encode("utf-16"), id="utf-16"),
]


def _other_encoding(directory: Path, name: str, data: bytes = _CP932) -> None:
    folder = directory / name
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_bytes(data)


@pytest.mark.parametrize("data", _OTHER_ENCODINGS)
def test_a_skill_file_in_another_encoding_is_left_out_of_the_list(
    tmp_path: Path, data: bytes
) -> None:
    _other_encoding(tmp_path / ".claude" / "skills", "memo", data)
    _skill(tmp_path / ".claude" / "skills", "review")
    assert [m.name for m in list_skills(tmp_path)] == ["review"]
    assert [m.name for m in list_skills(tmp_path, state_dir=False)] == ["review"]
    with pytest.raises(SkillLookupError, match="there is no skill named memo"):
        resolve_skill(tmp_path, "memo")


@pytest.mark.parametrize("place", [".satsuma/skills", ".claude/skills", "home/skills"])
def test_every_skill_folder_leaves_such_a_file_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, place: str
) -> None:
    monkeypatch.setenv("SATSUMA_CONFIG_HOME", str(tmp_path / "home"))
    _other_encoding(tmp_path / place, "memo")
    _skill(tmp_path / place, "review")
    assert [m.name for m in list_skills(tmp_path)] == ["review"]


def test_a_readable_skill_of_the_same_name_in_a_later_folder_is_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("SATSUMA_CONFIG_HOME", str(home))
    _other_encoding(tmp_path / ".satsuma" / "skills", "deploy")
    _skill(home / "skills", "deploy")
    assert resolve_skill(tmp_path, "deploy").path == home / "skills" / "deploy" / "SKILL.md"


@pytest.mark.parametrize("trusted", [False, True])
async def test_the_runtime_starts_beside_a_skill_file_in_another_encoding(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, trusted: bool
) -> None:
    repo = _repo(tmp_path / "repo")
    _other_encoding(repo / ".claude" / "skills", "memo")
    _skill(repo / ".claude" / "skills", "review")
    rt = await _assemble(monkeypatch, repo, trusted=trusted)
    await rt.mcp.aclose()
    tool = rt.tools.get("skill")
    assert tool is (Skill if trusted else UntrustedSkill)
    found = await tool().run(tool.Input(skill="review"), rt._ctx)
    assert not found.is_error
    missing = await tool().run(tool.Input(skill="memo"), rt._ctx)
    assert missing.is_error and "known skills: review" in missing.output


async def test_the_runtime_starts_when_no_other_skill_is_there(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    repo = _repo(tmp_path / "repo")
    _other_encoding(repo / ".claude" / "skills", "memo")
    rt = await _assemble(monkeypatch, repo, trusted=False)
    await rt.mcp.aclose()
    assert rt.tools.get("skill") is None


def test_the_doctor_window_row_is_counted_beside_such_a_file(tmp_path: Path) -> None:
    _other_encoding(tmp_path / ".claude" / "skills", "memo")
    rows = cli_app._window_rows(RuntimeConfig(), "m", _fit(131_072), tmp_path, False)
    assert [row[0] for row in rows] == ["context window"]
