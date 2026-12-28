# -*- coding: utf-8 -*-
"""Чтение кодов подтверждения Steam из почты через IMAP (стандартная библиотека)."""
import email
import imaplib
import re
import time
from email.utils import parsedate_to_datetime

DEFAULT_IMAP_PORT = 993

IMAP_HOSTS = {
    "mail.ru": ("imap.mail.ru", 993),
    "inbox.ru": ("imap.mail.ru", 993),
    "list.ru": ("imap.mail.ru", 993),
    "bk.ru": ("imap.mail.ru", 993),
    "internet.ru": ("imap.mail.ru", 993),
    "yandex.ru": ("imap.yandex.ru", 993),
    "ya.ru": ("imap.yandex.ru", 993),
    "yandex.com": ("imap.yandex.ru", 993),
    "gmail.com": ("imap.gmail.com", 993),
    "googlemail.com": ("imap.gmail.com", 993),
    "outlook.com": ("outlook.office365.com", 993),
    "hotmail.com": ("outlook.office365.com", 993),
    "live.com": ("outlook.office365.com", 993),
    "rambler.ru": ("imap.rambler.ru", 993),
    "yahoo.com": ("imap.mail.yahoo.com", 993),
}

_COMMON_WORDS = {"STEAM", "GUARD", "LOGIN", "EMAIL", "HELLO", "HTTPS", "STORE", "LOGON", "CODES"}


class MailError(Exception):
    """Ошибка подключения к почте или чтения письма."""


def imap_host_for(email_address: str, override_host: str = "", override_port=None):
    """Возвращает (хост, порт) IMAP по адресу почты или переопределению из настроек."""
    host = (override_host or "").strip()
    port = DEFAULT_IMAP_PORT
    try:
        if str(override_port or "").strip():
            port = int(override_port)
    except (TypeError, ValueError):
        port = DEFAULT_IMAP_PORT
    if host:
        return host, port
    domain = str(email_address or "").rsplit("@", 1)[-1].strip().lower()
    if not domain:
        raise MailError("Не указан адрес почты для IMAP")
    if domain in IMAP_HOSTS:
        return IMAP_HOSTS[domain]
    return f"imap.{domain}", port


def _strip_html(text: str) -> str:
    text = re.sub(r"(?is)<(script|style).*?>.*?</\1>", " ", text or "")
    text = re.sub(r"(?s)<[^>]+>", " ", text)
    text = (text.replace("&nbsp;", " ").replace("&amp;", "&")
                .replace("&lt;", "<").replace("&gt;", ">"))
    return re.sub(r"\s+", " ", text)


def extract_code_from_text(text: str) -> str | None:
    """Ищет 5-символьный код Steam в тексте письма."""
    if not text:
        return None
    plain = _strip_html(text)
    patterns = [
        r"(?i:код(?:\s+подтверждения)?|login\s+code|verification\s+code|code)"
        r"[\s\S]{0,80}?\b([A-Z0-9]{5})\b",
        r"(?i:steam\s+guard)[\s\S]{0,80}?\b([A-Z0-9]{5})\b",
        r"\b([A-Z0-9]{5})\b[\s\S]{0,30}?(?i:это\s+ваш\s+код|ваш\s+код|your\s+code|is\s+your)",
    ]
    for pattern in patterns:
        for match in re.finditer(pattern, plain):
            code = match.group(1).upper()
            if code not in _COMMON_WORDS:
                return code
    for token in re.findall(r"\b([A-Z0-9]{5})\b", plain):
        if token in _COMMON_WORDS:
            continue
        if any(ch.isalpha() for ch in token):
            return token
    return None


def _decode_part(part) -> str:
    payload = part.get_payload(decode=True)
    if payload is None:
        return ""
    charset = part.get_content_charset() or "utf-8"
    try:
        return payload.decode(charset, errors="replace")
    except (LookupError, UnicodeError):
        return payload.decode("utf-8", errors="replace")


def parse_email_message(raw: bytes) -> dict:
    """Возвращает словарь с полями subject, sender, date_ts, body для письма."""
    message = email.message_from_bytes(raw)
    subject = str(message.get("Subject") or "")
    try:
        from email.header import decode_header
        parts = []
        for chunk, charset in decode_header(subject):
            if isinstance(chunk, bytes):
                parts.append(chunk.decode(charset or "utf-8", errors="replace"))
            else:
                parts.append(chunk)
        subject = "".join(parts)
    except Exception:  # noqa: BLE001
        pass
    sender = str(message.get("From") or "")
    date_ts = None
    try:
        date_ts = parsedate_to_datetime(message.get("Date")).timestamp()
    except Exception:  # noqa: BLE001
        date_ts = None
    body_parts = []
    if message.is_multipart():
        for part in message.walk():
            if part.get_content_maintype() == "text":
                body_parts.append(_decode_part(part))
    else:
        body_parts.append(_decode_part(message))
    return {"subject": subject, "sender": sender, "date_ts": date_ts,
            "body": "\n".join(body_parts)}


def fetch_code(email_address: str, password: str, since_ts: float | None = None,
               timeout: float = 60.0, host: str = "", port=None,
               imap_factory=None, poll_interval: float = 2.0, log=None) -> str | None:
    """Ждёт и возвращает код из свежего письма Steam. None, если код не найден."""
    if not email_address or not password:
        raise MailError("Не указана почта или пароль почты")
    host, port = imap_host_for(email_address, host, port)
    factory = imap_factory or imaplib.IMAP4_SSL
    deadline = time.time() + max(1.0, float(timeout))
    baseline = (time.time() - 90.0) if since_ts is None else float(since_ts) - 60.0
    last_error = None
    while True:
        client = None
        try:
            client = factory(host, port)
            client.login(email_address, password)
            status, _ = client.select("INBOX")
            if status != "OK":
                raise MailError("Не удалось открыть папку INBOX")
            status, data = client.search(None, "ALL")
            ids = []
            if status == "OK" and data:
                raw_ids = data[0] if isinstance(data[0], bytes) else str(data[0]).encode()
                ids = raw_ids.split()[-15:]
            for msg_id in reversed(ids):
                status, msg_data = client.fetch(msg_id, "(RFC822)")
                if status != "OK" or not msg_data:
                    continue
                raw = None
                for part in msg_data:
                    if isinstance(part, tuple) and len(part) >= 2 and isinstance(part[1], (bytes, bytearray)):
                        raw = bytes(part[1])
                        break
                if not raw:
                    continue
                parsed = parse_email_message(raw)
                if parsed["date_ts"] is not None and parsed["date_ts"] < baseline:
                    continue
                haystack = f"{parsed['sender']} {parsed['subject']} {parsed['body']}".lower()
                if "steam" not in haystack and "guard" not in haystack:
                    continue
                code = extract_code_from_text(parsed["subject"] + "\n" + parsed["body"])
                if code:
                    return code
        except MailError:
            raise
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            if log is not None and hasattr(log, "warn"):
                log.warn(f"Почта {email_address}: ошибка IMAP ({exc}), пробую ещё раз")
        finally:
            if client is not None:
                try:
                    client.logout()
                except Exception:  # noqa: BLE001
                    pass
        if time.time() >= deadline:
            break
        time.sleep(max(0.2, min(float(poll_interval), max(0.2, deadline - time.time()))))
    if last_error is not None and log is not None and hasattr(log, "warn"):
        log.warn(f"Почта {email_address}: код не получен ({last_error})")
    return None
