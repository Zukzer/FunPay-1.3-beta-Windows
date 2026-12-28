# -*- coding: utf-8 -*-
"""Генерация кодов Steam Guard (алгоритм TOTP, как в мобильном приложении Steam).

Стандартный алгоритм Steam:
  * shared_secret хранится в base64;
  * HMAC-SHA1 от времени (time // 30);
  * динамическая обрезка (dynamic truncation) как в RFC 4226;
  * код из 5 символов в специальном алфавите Steam.
"""
import base64
import hashlib
import hmac
import struct
import time

# Алфавит Steam (без гласных и похожих символов)
STEAM_ALPHABET = "23456789BCDFGHJKMNPQRTVWXY"
CODE_LENGTH = 5
STEP_SECONDS = 30


def decode_secret(shared_secret: str) -> bytes:
    """Декодирует shared_secret из base64. Бросает ValueError при неверном формате."""
    if not shared_secret or not shared_secret.strip():
        raise ValueError("Пустой shared_secret")
    secret = shared_secret.strip()
    # base64 может прийти без '=' на конце — дополняем
    secret += "=" * (-len(secret) % 4)
    try:
        return base64.b64decode(secret, validate=True)
    except Exception as exc:
        raise ValueError("shared_secret не является корректным base64") from exc


def generate_steam_guard_code(shared_secret: str, timestamp: float | None = None) -> str:
    """Возвращает 5-символьный код Steam Guard для указанного момента времени.

    timestamp — unix-время в секундах (по умолчанию текущее).
    """
    key = decode_secret(shared_secret)
    if timestamp is None:
        timestamp = time.time()
    counter = int(timestamp) // STEP_SECONDS

    # HMAC-SHA1 от 8-байтного счётчика (big-endian)
    digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()

    # Динамическая обрезка: младшие 4 бита последнего байта задают смещение
    offset = digest[-1] & 0x0F
    code_int = struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF

    # Преобразуем число в 5 символов алфавита Steam
    chars = []
    for _ in range(CODE_LENGTH):
        chars.append(STEAM_ALPHABET[code_int % len(STEAM_ALPHABET)])
        code_int //= len(STEAM_ALPHABET)
    return "".join(chars)
