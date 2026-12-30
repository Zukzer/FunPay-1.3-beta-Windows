# -*- coding: utf-8 -*-
"""Низкоуровневое шифрование Windows DPAPI с дополнительной энтропией."""
import ctypes
import sys

class DpapiError(Exception):
    """Ошибка DPAPI."""


def is_available() -> bool:
    return sys.platform == "win32"


if sys.platform == "win32":
    from ctypes import wintypes

    class _DataBlob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_byte))]

    _crypt32 = ctypes.windll.crypt32
    _kernel32 = ctypes.windll.kernel32
    _crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(_DataBlob), wintypes.LPCWSTR, ctypes.POINTER(_DataBlob),
        ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_DataBlob),
    ]
    _crypt32.CryptProtectData.restype = wintypes.BOOL
    _crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DataBlob), ctypes.POINTER(wintypes.LPWSTR), ctypes.POINTER(_DataBlob),
        ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_DataBlob),
    ]
    _crypt32.CryptUnprotectData.restype = wintypes.BOOL
    _kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    _kernel32.LocalFree.restype = ctypes.c_void_p
    _CRYPTPROTECT_UI_FORBIDDEN = 0x01

    def _make_blob(data: bytes):
        buf = ctypes.create_string_buffer(data, len(data))
        blob = _DataBlob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_byte)))
        return buf, blob


def protect_bytes(data: bytes, entropy: bytes = b"") -> bytes:
    if not is_available():
        raise DpapiError("Windows DPAPI доступен только в Windows")
    raw = bytes(data)
    try:
        _buf, blob = _make_blob(raw)
        ebuf = eblob = None
        entropy_ptr = None
        if entropy:
            ebuf, eblob = _make_blob(bytes(entropy))
            entropy_ptr = ctypes.byref(eblob)
        out = _DataBlob()
        ok = _crypt32.CryptProtectData(
            ctypes.byref(blob), None, entropy_ptr, None, None,
            _CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(out),
        )
        if not ok:
            raise DpapiError("CryptProtectData вернул ошибку")
        try:
            return ctypes.string_at(out.pbData, out.cbData)
        finally:
            _kernel32.LocalFree(out.pbData)
    except DpapiError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise DpapiError(f"Не удалось зашифровать данные DPAPI: {exc}") from exc


def unprotect_bytes(blob: bytes, entropy: bytes = b"") -> bytes:
    if not is_available():
        raise DpapiError("Windows DPAPI доступен только в Windows")
    try:
        raw = bytes(blob)
        _buf, in_blob = _make_blob(raw)
        ebuf = eblob = None
        entropy_ptr = None
        if entropy:
            ebuf, eblob = _make_blob(bytes(entropy))
            entropy_ptr = ctypes.byref(eblob)
        out = _DataBlob()
        ok = _crypt32.CryptUnprotectData(
            ctypes.byref(in_blob), None, entropy_ptr, None, None,
            _CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(out),
        )
        if not ok:
            raise DpapiError("CryptUnprotectData вернул ошибку")
        try:
            return ctypes.string_at(out.pbData, out.cbData)
        finally:
            _kernel32.LocalFree(out.pbData)
    except DpapiError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise DpapiError(f"Не удалось расшифровать данные DPAPI: {exc}") from exc
