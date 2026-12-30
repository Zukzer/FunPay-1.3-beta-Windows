# -*- coding: utf-8 -*-
"""Шифрование секретов: активный vault (AES-256-GCM) или совместимый Windows DPAPI.

Если vault настроен и разблокирован — все новые секреты шифруются AES-256-GCM.
Старые значения dpapi:v1 продолжают расшифровываться и могут быть перенесены
в vault через Storage.reencrypt_secrets(). Если шифрование недоступно, protect()
выбрасывает SecretsError (fail closed), а не сохраняет секрет открытым текстом.
"""
import base64

from . import dpapi

PREFIX_DPAPI = "dpapi:v1:"
PREFIX_VAULT = "vault:v2:"
PREFIX = PREFIX_DPAPI  # обратная совместимость

_active_vault = None


class SecretsError(Exception):
    """Ошибка шифрования/расшифровки."""


def set_vault(vault):
    """Устанавливает активный Vault (или None для режима DPAPI)."""
    global _active_vault
    _active_vault = vault


def get_vault():
    return _active_vault


def is_available() -> bool:
    """Доступно ли шифрование: активный разблокированный vault или Windows DPAPI."""
    vault = _active_vault
    if vault is not None:
        return bool(getattr(vault, "is_unlocked", False))
    return dpapi.is_available()


def protect(text: str) -> str:
    """Шифрует строку. Пустая строка и уже зашифрованная возвращаются как есть."""
    if not text:
        return ""
    if is_protected(text):
        return text
    raw = str(text).encode("utf-8")
    vault = _active_vault
    if vault is not None:
        if not getattr(vault, "is_unlocked", False):
            raise SecretsError("Хранилище защищено мастер-паролем и заблокировано.")
        try:
            return vault.encrypt_text(str(text))
        except Exception as exc:  # noqa: BLE001
            raise SecretsError(f"Не удалось зашифровать данные: {exc}") from exc
    if dpapi.is_available():
        try:
            encrypted = dpapi.protect_bytes(raw)
        except Exception as exc:  # noqa: BLE001
            raise SecretsError(f"Не удалось зашифровать данные: {exc}") from exc
        return PREFIX_DPAPI + base64.b64encode(encrypted).decode("ascii")
    raise SecretsError(
        "Шифрование недоступно: задайте мастер-пароль или используйте Windows.")


def unprotect(text: str) -> str:
    """Расшифровывает vault:v2 или dpapi:v1. Обычные строки возвращает как есть."""
    if not text:
        return ""
    value = str(text)
    if value.startswith(PREFIX_VAULT):
        vault = _active_vault
        if vault is None or not getattr(vault, "is_unlocked", False):
            raise SecretsError("Хранилище защищено мастер-паролем и заблокировано.")
        try:
            return vault.decrypt_text(value)
        except Exception as exc:  # noqa: BLE001
            raise SecretsError(str(exc)) from exc
    if value.startswith(PREFIX_DPAPI):
        if not dpapi.is_available():
            raise SecretsError("Зашифрованные DPAPI данные можно открыть только в Windows.")
        try:
            raw = base64.b64decode(value[len(PREFIX_DPAPI):].encode("ascii"))
            return dpapi.unprotect_bytes(raw).decode("utf-8")
        except Exception as exc:  # noqa: BLE001
            raise SecretsError(f"Не удалось расшифровать данные: {exc}") from exc
    return value


def is_protected(text) -> bool:
    value = str(text or "")
    return value.startswith((PREFIX_DPAPI, PREFIX_VAULT))
