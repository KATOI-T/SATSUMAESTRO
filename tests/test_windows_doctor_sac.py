"""doctor の Smart App Control・launcher・python の行と、署名の読み方（偽の状態と署名で回す）。"""

from __future__ import annotations

import ctypes
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest
from typer.testing import CliRunner

from satsumaestro.cli import app as cli_app
from satsumaestro.cli import launcher as launcher_cli
from satsumaestro.cli.launcher import windows_start_rows
from satsumaestro.i18n.text import pinned_ui_language
from satsumaestro.osdep import _win_signature
from satsumaestro.osdep.host import Host
from satsumaestro.osdep.launcher import (
    SignatureState,
    SmartAppControl,
    is_launcher_file,
    signature_state,
    smart_app_control_state,
    started_files,
)

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows の実物で確かめる")

WINDOWS = Host("windows", "AMD64")
POSIX = Host("posix", "arm64")
OURS = r"C:\Users\me\AppData\Local\satsumaestro\bin"
UV_BIN = r"C:\Users\me\.local\bin"
TOOL_PYTHON = r"C:\Users\me\AppData\Roaming\uv\tools\satsumaestro\Scripts\python.exe"
BASE_PYTHON = r"C:\Users\me\AppData\Local\Programs\Python\Python313\python.exe"
NAMES = ("satsumaestro", "satsuma", "stro")


def env_with(*folders: str) -> dict[str, str]:
    return {
        "LOCALAPPDATA": r"C:\Users\me\AppData\Local",
        "Path": ";".join(folders),
        "PATHEXT": ".COM;.EXE;.BAT;.CMD",
    }


def files_in(folder: str, suffix: str) -> set[str]:
    return {f"{folder}\\{name}{suffix}" for name in NAMES}


def signatures(table: dict[str, SignatureState]) -> Callable[[str], SignatureState]:
    def look(path: str) -> SignatureState:
        return table[path]

    return look


def rows(
    state: SmartAppControl | None,
    *,
    files: set[str],
    signs: dict[str, SignatureState],
    folders: tuple[str, ...] = (OURS, UV_BIN),
    pythons: tuple[str, ...] = (TOOL_PYTHON, BASE_PYTHON),
) -> dict[str, tuple[str, str]]:
    with pinned_ui_language("en"):
        found = windows_start_rows(
            WINDOWS,
            env=env_with(*folders),
            sac=lambda: state,
            signature=signatures(signs),
            exists=files.__contains__,
            pythons=pythons,
        )
    return {check: (status, detail) for check, status, detail in found}


SIGNED_PYTHONS: dict[str, SignatureState] = {TOOL_PYTHON: "signed", BASE_PYTHON: "signed"}
UNSIGNED_EXE: dict[str, SignatureState] = {f"{UV_BIN}\\{name}.exe": "unsigned" for name in NAMES}


# --- どの状態でも 3 行


def test_posix_has_no_rows() -> None:
    def fail() -> SmartAppControl | None:
        raise AssertionError("POSIX does not read Smart App Control")

    assert windows_start_rows(POSIX, sac=fail) == []


@pytest.mark.parametrize(
    ("state", "files", "signs", "expected"),
    [
        # 状態を読めない Windows（10 など）
        (None, set(), SIGNED_PYTHONS, {"smart app control": "-", "launcher": "-", "python": "ok"}),
        # オフなら署名の無い .exe も止まらない
        (
            "off",
            files_in(UV_BIN, ".exe"),
            {**SIGNED_PYTHONS, **UNSIGNED_EXE},
            {"smart app control": "ok", "launcher": "ok", "python": "ok"},
        ),
        # 強制で .exe に当たる: .cmd を置く案内
        (
            "enforce",
            files_in(UV_BIN, ".exe"),
            {**SIGNED_PYTHONS, **UNSIGNED_EXE},
            {"smart app control": "warn", "launcher": "warn", "python": "ok"},
        ),
        # 強制でも .cmd が先なら通る
        (
            "enforce",
            files_in(OURS, ".cmd") | files_in(UV_BIN, ".exe"),
            SIGNED_PYTHONS,
            {"smart app control": "ok", "launcher": "ok", "python": "ok"},
        ),
        # 評価: .cmd が先でも、署名の無い Python は後で止まる
        (
            "evaluation",
            files_in(OURS, ".cmd"),
            {TOOL_PYTHON: "unsigned", BASE_PYTHON: "unsigned"},
            {"smart app control": "warn", "launcher": "ok", "python": "warn"},
        ),
        (
            "evaluation",
            files_in(OURS, ".cmd"),
            SIGNED_PYTHONS,
            {"smart app control": "ok", "launcher": "ok", "python": "ok"},
        ),
        # 評価で .exe に当たる
        (
            "evaluation",
            files_in(UV_BIN, ".exe"),
            {**SIGNED_PYTHONS, **UNSIGNED_EXE},
            {"smart app control": "warn", "launcher": "warn", "python": "ok"},
        ),
    ],
)
def test_the_status_of_each_row(
    state: SmartAppControl | None,
    files: set[str],
    signs: dict[str, SignatureState],
    expected: dict[str, str],
) -> None:
    found = rows(state, files=files, signs=signs)
    assert list(found) == ["smart app control", "launcher", "python"]
    assert {check: status for check, (status, _) in found.items()} == expected


def test_enforce_points_to_install_launcher_with_the_tool_python() -> None:
    found = rows(
        "enforce", files=files_in(UV_BIN, ".exe"), signs={**SIGNED_PYTHONS, **UNSIGNED_EXE}
    )
    detail = found["launcher"][1]
    assert f"& '{TOOL_PYTHON}' -m satsumaestro install-launcher" in detail
    assert f"satsumaestro.exe, satsuma.exe, stro.exe in {UV_BIN} (not signed)" in detail
    assert "launcher row" in found["smart app control"][1]


def test_the_command_keeps_dollar_and_backtick_and_doubles_apostrophes() -> None:
    python = r"C:\Users\O'Brien\$py`x\python.exe"
    with pinned_ui_language("en"):
        found = windows_start_rows(
            WINDOWS,
            env=env_with(OURS, UV_BIN),
            sac=lambda: "enforce",
            signature=signatures({python: "signed", **UNSIGNED_EXE}),
            exists=files_in(UV_BIN, ".exe").__contains__,
            pythons=(python,),
        )
    detail = dict((c, d) for c, _, d in found)["launcher"]
    assert r"& 'C:\Users\O''Brien\$py`x\python.exe' -m satsumaestro install-launcher" in detail


def test_launchers_in_one_folder_share_one_line() -> None:
    found = rows("enforce", files=files_in(OURS, ".cmd"), signs=SIGNED_PYTHONS)
    expected = f"satsumaestro.cmd, satsuma.cmd, stro.cmd in {OURS} (written by install-launcher)"
    assert found["launcher"] == ("ok", expected)


def test_a_signed_exe_is_not_pointed_out() -> None:
    signs: dict[str, SignatureState] = {
        **SIGNED_PYTHONS,
        **{f"{UV_BIN}\\{name}.exe": "signed" for name in NAMES},
    }
    found = rows("enforce", files=files_in(UV_BIN, ".exe"), signs=signs)
    assert found["launcher"][0] == "ok"
    assert "(signed)" in found["launcher"][1]
    assert found["smart app control"][0] == "ok"


@pytest.mark.parametrize(("sign", "status"), [("untrusted", "warn"), ("unknown", "ok")])
def test_an_untrusted_signature_counts_but_an_unknown_one_does_not(
    sign: SignatureState, status: str
) -> None:
    signs: dict[str, SignatureState] = {
        **SIGNED_PYTHONS,
        **{f"{UV_BIN}\\{name}.exe": sign for name in NAMES},
    }
    found = rows("enforce", files=files_in(UV_BIN, ".exe"), signs=signs)
    assert found["launcher"][0] == status


def test_a_com_file_is_checked_like_an_exe() -> None:
    signs: dict[str, SignatureState] = {**SIGNED_PYTHONS, f"{UV_BIN}\\stro.com": "unsigned"}
    found = rows("enforce", files={f"{UV_BIN}\\stro.com"}, signs=signs)
    assert found["launcher"][0] == "warn"


def test_another_script_is_shown_without_checking_a_signature() -> None:
    other = r"C:\tools"
    found = rows(
        "enforce", files=files_in(other, ".bat"), signs=SIGNED_PYTHONS, folders=(other, UV_BIN)
    )
    assert found["launcher"] == (
        "ok",
        f"satsumaestro.bat, satsuma.bat, stro.bat in {other} (script)",
    )


def test_names_resolve_one_by_one() -> None:
    files = {f"{OURS}\\stro.cmd", f"{UV_BIN}\\satsuma.exe", f"{UV_BIN}\\satsumaestro.exe"}
    signs: dict[str, SignatureState] = {
        **SIGNED_PYTHONS,
        f"{UV_BIN}\\satsuma.exe": "unsigned",
        f"{UV_BIN}\\satsumaestro.exe": "unsigned",
    }
    found = rows("enforce", files=files, signs=signs)
    status, detail = found["launcher"]
    assert status == "warn"
    assert f"stro.cmd in {OURS} (written by install-launcher)" in detail
    assert f"satsumaestro.exe, satsuma.exe in {UV_BIN} (not signed)" in detail


def test_enforce_does_not_point_out_the_running_python() -> None:
    # 動いている Python は Smart App Control が通したもの（評判で通ることもある）
    signs: dict[str, SignatureState] = {TOOL_PYTHON: "unsigned", BASE_PYTHON: "unsigned"}
    found = rows("enforce", files=files_in(OURS, ".cmd"), signs=signs)
    assert found["python"][0] == "ok"
    assert found["smart app control"][0] == "ok"


def test_evaluation_points_to_the_python_org_python() -> None:
    signs: dict[str, SignatureState] = {TOOL_PYTHON: "signed", BASE_PYTHON: "unsigned"}
    status, detail = rows("evaluation", files=files_in(OURS, ".cmd"), signs=signs)["python"]
    assert status == "warn"
    assert f"{TOOL_PYTHON} (signed)" in detail
    assert f"{BASE_PYTHON} (not signed)" in detail
    assert "winget install --id Python.Python.3.13 -e" in detail
    assert "--no-managed-python" in detail


def test_the_same_python_in_another_case_is_checked_once() -> None:
    seen: list[str] = []

    def look(path: str) -> SignatureState:
        seen.append(path)
        return "signed"

    with pinned_ui_language("en"):
        found = windows_start_rows(
            WINDOWS,
            env=env_with(OURS),
            sac=lambda: "enforce",
            signature=look,
            exists=lambda path: False,
            pythons=(TOOL_PYTHON, TOOL_PYTHON.upper()),
        )
    assert seen == [TOOL_PYTHON]
    assert dict((c, (s, d)) for c, s, d in found)["python"] == ("ok", f"{TOOL_PYTHON} (signed)")


def test_japanese_rows() -> None:
    with pinned_ui_language("ja"):
        found = windows_start_rows(
            WINDOWS,
            env=env_with(OURS, UV_BIN),
            sac=lambda: "enforce",
            signature=signatures({**SIGNED_PYTHONS, **UNSIGNED_EXE}),
            exists=files_in(UV_BIN, ".exe").__contains__,
            pythons=(TOOL_PYTHON,),
        )
    detail = dict((c, d) for c, _, d in found)["launcher"]
    assert f"「{UV_BIN}」のsatsumaestro.exe, satsuma.exe, stro.exe（署名なし）" in detail


# --- PATH の引き方


def test_started_files_follow_the_path_in_any_case_of_its_name() -> None:
    env = {"path": f"{OURS};{UV_BIN}", "pathext": ".EXE;.CMD"}
    files = {f"{UV_BIN}\\stro.exe", f"{OURS}\\stro.cmd", f"{UV_BIN}\\satsuma.exe"}
    assert started_files(env, files.__contains__) == {
        "satsumaestro": None,
        "satsuma": f"{UV_BIN}\\satsuma.exe",
        "stro": f"{OURS}\\stro.cmd",
    }


def test_is_launcher_file() -> None:
    env = env_with()
    assert is_launcher_file(OURS.upper() + r"\STRO.CMD", env)
    assert not is_launcher_file(f"{OURS}\\stro.exe", env)
    assert not is_launcher_file(f"{UV_BIN}\\stro.cmd", env)
    assert not is_launcher_file(f"{OURS}\\stro.cmd", {})


# --- doctor


runner = CliRunner()


def test_doctor_shows_the_rows_on_windows(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def fake_rows() -> list[tuple[str, str, str]]:
        return windows_start_rows(
            WINDOWS,
            env=env_with(OURS, UV_BIN),
            sac=lambda: "enforce",
            signature=signatures({**SIGNED_PYTHONS, **UNSIGNED_EXE}),
            exists=files_in(UV_BIN, ".exe").__contains__,
            pythons=(TOOL_PYTHON,),
        )

    monkeypatch.setattr(cli_app, "windows_start_rows", fake_rows)
    with pinned_ui_language("en"):
        result = runner.invoke(cli_app.app, ["doctor", "--cwd", str(tmp_path)])
    lines = result.output.splitlines()
    assert any("smart app control" in line and "warn" in line for line in lines)
    assert any("launcher" in line and "warn" in line for line in lines)
    assert any("python" in line and "ok" in line for line in lines)


def test_posix_doctor_has_no_smart_app_control_row(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(launcher_cli, "current_host", lambda: POSIX)
    result = runner.invoke(cli_app.app, ["doctor", "--cwd", str(tmp_path)])
    assert "smart app control" not in result.output


# --- 署名の読み方


@pytest.mark.parametrize(
    ("code", "state"),
    [
        (0, "signed"),
        (0x800B0100, "unsigned"),  # TRUST_E_NOSIGNATURE
        (0x800B0003, "unsigned"),  # TRUST_E_SUBJECT_FORM_UNKNOWN
        (0x800B0001, "unsigned"),  # TRUST_E_PROVIDER_UNKNOWN
        (0x80070002, "unknown"),  # ファイルが無い
        (0x80070005, "unknown"),  # 読めない
        (0x80092003, "unknown"),  # CRYPT_E_FILE_ERROR
        (0x800B0109, "untrusted"),  # CERT_E_UNTRUSTEDROOT
        (0x80096010, "untrusted"),  # TRUST_E_BAD_DIGEST
    ],
)
def test_state_of(code: int, state: SignatureState) -> None:
    assert _win_signature.state_of(code) == state


@pytest.mark.skipif(ctypes.sizeof(ctypes.c_void_p) != 8, reason="64 ビットの大きさで比べる")
def test_the_structures_have_the_windows_sizes() -> None:
    assert ctypes.sizeof(_win_signature._FileInfo) == 32
    assert ctypes.sizeof(_win_signature._TrustData) == 88
    assert ctypes.sizeof(_win_signature._Guid) == 16


@pytest.mark.posix_only
def test_without_windows_the_checks_say_unknown() -> None:
    assert signature_state(sys.executable) == "unknown"
    assert smart_app_control_state() is None


# --- Windows の実機だけ


@windows_only
def test_a_file_without_a_signature_is_unsigned(tmp_path: Path) -> None:
    path = tmp_path / "plain.exe"
    path.write_bytes(b"not a program")
    assert signature_state(str(path)) == "unsigned"
    assert signature_state(str(tmp_path / "missing.exe")) == "unknown"


@windows_only
def test_the_pythons_match_get_authenticode_signature() -> None:
    pythons = sorted({sys.executable, getattr(sys, "_base_executable", sys.executable)})
    quoted = [p.replace("'", "''") for p in pythons]
    script = "; ".join(
        f"$s = Get-AuthenticodeSignature -LiteralPath '{p}'; "
        "Write-Output ('{0} {1}' -f $s.Status, $s.SignatureType)"
        for p in quoted
    )
    out = subprocess.run(
        ["powershell", "-NoProfile", "-Command", script],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    for path, status, kind in zip(pythons, out[0::2], out[1::2], strict=True):
        if status == "Valid" and kind == "Authenticode":
            assert signature_state(path) == "signed"
        elif status == "NotSigned":
            assert signature_state(path) == "unsigned"


@windows_only
def test_smart_app_control_state_reads_without_error() -> None:
    assert smart_app_control_state() in (None, "off", "enforce", "evaluation")
