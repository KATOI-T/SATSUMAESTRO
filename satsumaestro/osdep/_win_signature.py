"""Windows のファイルの署名（WinVerifyTrust）と Smart App Control の状態を読む。"""

from __future__ import annotations

import ctypes
import importlib
from ctypes import c_ubyte, c_uint16, c_uint32, c_void_p, c_wchar_p
from typing import Any, Literal

SignatureState = Literal["signed", "unsigned", "untrusted", "unknown"]
SmartAppControl = Literal["off", "enforce", "evaluation"]

_POLICY_KEY = r"SYSTEM\CurrentControlSet\Control\CI\Policy"
_POLICY_VALUE = "VerifiedAndReputablePolicyState"
_STATES: dict[int, SmartAppControl] = {0: "off", 1: "enforce", 2: "evaluation"}
_WTD_UI_NONE = 2
_WTD_REVOKE_NONE = 0
_WTD_CHOICE_FILE = 1
_WTD_STATEACTION_VERIFY = 1
_WTD_STATEACTION_CLOSE = 2
# 失効を調べず、証明書の取得にも通信しない（doctor を待たせない）
_WTD_REVOCATION_CHECK_NONE = 0x10
_WTD_CACHE_ONLY_URL_RETRIEVAL = 0x1000
_NOT_SIGNED = {
    0x800B0100,  # TRUST_E_NOSIGNATURE
    0x800B0003,  # TRUST_E_SUBJECT_FORM_UNKNOWN
    0x800B0001,  # TRUST_E_PROVIDER_UNKNOWN
}
_CRYPT_E_FILE_ERROR = 0x80092003


class _Guid(ctypes.Structure):
    _fields_ = [
        ("Data1", c_uint32),
        ("Data2", c_uint16),
        ("Data3", c_uint16),
        ("Data4", c_ubyte * 8),
    ]


class _FileInfo(ctypes.Structure):
    _fields_ = [
        ("cbStruct", c_uint32),
        ("pcwszFilePath", c_wchar_p),
        ("hFile", c_void_p),
        ("pgKnownSubject", c_void_p),
    ]


class _TrustData(ctypes.Structure):
    _fields_ = [
        ("cbStruct", c_uint32),
        ("pPolicyCallbackData", c_void_p),
        ("pSIPClientData", c_void_p),
        ("dwUIChoice", c_uint32),
        ("fdwRevocationChecks", c_uint32),
        ("dwUnionChoice", c_uint32),
        ("pFile", ctypes.POINTER(_FileInfo)),
        ("dwStateAction", c_uint32),
        ("hWVTStateData", c_void_p),
        ("pwszURLReference", c_wchar_p),
        ("dwProvFlags", c_uint32),
        ("dwUIContext", c_uint32),
        ("pSignatureSettings", c_void_p),
    ]


# WINTRUST_ACTION_GENERIC_VERIFY_V2 {00AAC56B-CD44-11D0-8CC2-00C04FC295EE}
_VERIFY_V2 = _Guid(
    0x00AAC56B, 0xCD44, 0x11D0, (c_ubyte * 8)(0x8C, 0xC2, 0x00, 0xC0, 0x4F, 0xC2, 0x95, 0xEE)
)


def signature_state(path: str) -> SignatureState:
    """``path`` に埋め込まれた Authenticode の署名の状態（カタログの署名は見ない）。"""
    try:
        wintrust: Any = ctypes.WinDLL("wintrust")  # type: ignore[attr-defined]
    except (AttributeError, OSError):
        return "unknown"
    verify = wintrust.WinVerifyTrust
    verify.argtypes = [c_void_p, ctypes.POINTER(_Guid), ctypes.POINTER(_TrustData)]
    verify.restype = ctypes.c_long
    info = _FileInfo(ctypes.sizeof(_FileInfo), path, None, None)
    data = _TrustData()
    data.cbStruct = ctypes.sizeof(_TrustData)
    data.dwUIChoice = _WTD_UI_NONE
    data.fdwRevocationChecks = _WTD_REVOKE_NONE
    data.dwUnionChoice = _WTD_CHOICE_FILE
    data.pFile = ctypes.pointer(info)
    data.dwStateAction = _WTD_STATEACTION_VERIFY
    data.dwProvFlags = _WTD_REVOCATION_CHECK_NONE | _WTD_CACHE_ONLY_URL_RETRIEVAL
    try:
        code = verify(None, ctypes.byref(_VERIFY_V2), ctypes.byref(data)) & 0xFFFFFFFF
    finally:
        data.dwStateAction = _WTD_STATEACTION_CLOSE
        verify(None, ctypes.byref(_VERIFY_V2), ctypes.byref(data))
    return state_of(code)


def state_of(code: int) -> SignatureState:
    """``WinVerifyTrust`` の戻り値を署名の状態にする（ファイルを読めない誤りは ``unknown``）。"""
    if code == 0:
        return "signed"
    if code in _NOT_SIGNED:
        return "unsigned"
    if code >> 16 == 0x8007 or code == _CRYPT_E_FILE_ERROR:
        return "unknown"
    return "untrusted"


def smart_app_control_state() -> SmartAppControl | None:
    """Smart App Control の状態（無い版の Windows と読めないときは ``None``）。"""
    try:
        winreg: Any = importlib.import_module("winreg")
    except ImportError:
        return None
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, _POLICY_KEY) as key:
            value, _kind = winreg.QueryValueEx(key, _POLICY_VALUE)
    except OSError:
        return None
    return _STATES.get(value) if isinstance(value, int) else None


__all__ = [
    "SignatureState",
    "SmartAppControl",
    "signature_state",
    "smart_app_control_state",
    "state_of",
]
