# -*- coding: utf-8 -*-
"""Шифрование секретов через Windows DPAPI (привязка к текущему пользователю).

Если DPAPI недоступен (не Windows), значения сохраняются как есть.
Формат зашифрованной строки: «dpapi:v1:<base64>».
"""
import base64
import ctypes
import sys

PREFIX = "dpapi:v1:"


class SecretsError(Exception):
    """Ошибка шифрования/расшифровки."""


def is_available() -> bool:
    """Доступно ли шифрование DPAPI в текущей системе."""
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


def protect(text: str) -> str:
    """Шифрует строку. Пустая строка и уже зашифрованная возвращаются как есть."""
    if not text:
        return ""
    if text.startswith(PREFIX):
        return text
    if not is_available():
        return text
    try:
        raw = text.encode("utf-8")
        _buf, blob = _make_blob(raw)
        out = _DataBlob()
        ok = _crypt32.CryptProtectData(
            ctypes.byref(blob), None, None, None, None,
            _CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(out),
        )
        if not ok:
            raise SecretsError("CryptProtectData вернул ошибку")
        try:
            encrypted = ctypes.string_at(out.pbData, out.cbData)
        finally:
            _kernel32.LocalFree(out.pbData)
        return PREFIX + base64.b64encode(encrypted).decode("ascii")
    except SecretsError:
        raise
    except Exception as exc:  # noqa: BLE001 - любые сбои ctypes превращаем в SecretsError
        raise SecretsError(f"Не удалось зашифровать данные: {exc}") from exc


def unprotect(text: str) -> str:
    """Расшифровывает строку. Обычные (не зашифрованные) строки возвращает как есть."""
    if not text:
        return ""
    if not text.startswith(PREFIX):
        return text
    if not is_available():
        raise SecretsError("Зашифрованные данные можно открыть только в Windows")
    try:
        raw = base64.b64decode(text[len(PREFIX):].encode("ascii"))
        _buf, blob = _make_blob(raw)
        out = _DataBlob()
        ok = _crypt32.CryptUnprotectData(
            ctypes.byref(blob), None, None, None, None,
            _CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(out),
        )
        if not ok:
            raise SecretsError("CryptUnprotectData вернул ошибку")
        try:
            decrypted = ctypes.string_at(out.pbData, out.cbData)
        finally:
            _kernel32.LocalFree(out.pbData)
        return decrypted.decode("utf-8")
    except SecretsError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise SecretsError(f"Не удалось расшифровать данные: {exc}") from exc


def is_protected(text: str) -> bool:
    return bool(text) and str(text).startswith(PREFIX)
