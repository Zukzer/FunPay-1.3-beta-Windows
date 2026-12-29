# -*- coding: utf-8 -*-
"""Импорт и экспорт аккаунтов: текст, CSV, XLSX (если установлен openpyxl).

Базовые функции parse_text/parse_csv возвращают тройки (логин, пароль, секрет)
для совместимости. Полные функции возвращают записи из 7 полей:
(логин, пароль, steam_guard, email, email_password, backup_codes, region).
"""
import csv
import io
import os

RECORD_FIELDS = ("login", "password", "steam_guard", "email",
                 "email_password", "backup_codes", "region")

_HEADER_ALIASES = {
    "login": {"login", "логин", "username", "user", "аккаунт"},
    "password": {"password", "пароль", "pass"},
    "steam_guard": {"steam_guard", "steamguard", "steam guard", "shared_secret",
                    "секрет", "guard", "steam_guard_secret"},
    "email": {"email", "почта", "e-mail", "mail", "e_mail"},
    "email_password": {"email_password", "пароль почты", "пароль_почты", "mail_password"},
    "backup_codes": {"backup_codes", "резервные коды", "резервные_коды", "коды", "backup"},
    "region": {"region", "регион", "сервер", "server"},
    "lot_key": {"lot_key", "лот", "ключ лота", "ключ_лота", "lot", "lot_id"},
}

_ALIAS_TO_FIELD = {}
for _field, _aliases in _HEADER_ALIASES.items():
    for _alias in _aliases:
        _ALIAS_TO_FIELD[_alias] = _field


def _normalize_record(parts) -> tuple[str, str, str, str, str, str, str] | None:
    cells = [str(p).strip() for p in parts]
    if len(cells) < 2 or not cells[0] or not cells[1]:
        return None
    extended = (cells + [""] * len(RECORD_FIELDS))[:len(RECORD_FIELDS)]
    return tuple(extended)  # type: ignore[return-value]


def parse_line(line: str) -> tuple[str, str, str] | None:
    """Разбирает строку «логин;пароль;секрет» (секрет необязателен)."""
    line = line.strip()
    if not line or line.startswith("#"):
        return None
    # Поддерживаем разделители ; , табуляцию
    sep = ";" if ";" in line else ("\t" if "\t" in line else ("," if "," in line else ";"))
    parts = [p.strip() for p in line.split(sep)]
    if len(parts) < 2 or not parts[0] or not parts[1]:
        return None
    secret = parts[2] if len(parts) > 2 else ""
    return parts[0], parts[1], secret


def parse_line_record(line: str) -> tuple[str, str, str, str, str, str, str] | None:
    """Строка «логин;пароль;секрет;почта;пароль_почты;резервные_коды;регион»."""
    line = line.strip()
    if not line or line.startswith("#"):
        return None
    sep = ";" if ";" in line else ("\t" if "\t" in line else ("," if "," in line else ";"))
    parts = [p.strip() for p in line.split(sep)]
    if len(parts) >= 2:
        low0, low1 = parts[0].lower(), parts[1].lower()
        if low0 in _HEADER_ALIASES["login"] and low1 in _HEADER_ALIASES["password"]:
            return None
    return _normalize_record(parts)


def parse_text(text: str) -> list[tuple[str, str, str]]:
    """Разбирает многострочный текст. Возвращает список (логин, пароль, секрет)."""
    result = []
    for line in text.splitlines():
        parsed = parse_line(line)
        if parsed:
            result.append(parsed)
    return result


def parse_text_records(text: str) -> list[tuple[str, str, str, str, str, str, str]]:
    """Полный разбор текста: 7 полей на строку."""
    result = []
    for line in text.splitlines():
        parsed = parse_line_record(line)
        if parsed:
            result.append(parsed)
    return result


def _parse_rows(rows) -> tuple[list[tuple[str, str, str, str, str, str, str]], str]:
    """Разбирает строки таблицы с возможным заголовком. Возвращает (записи, ключ лота)."""
    cleaned = []
    for row in rows:
        if row is None:
            continue
        cells = [("" if c is None else str(c)).strip() for c in row]
        if any(cells):
            cleaned.append(cells)
    if not cleaned:
        return [], ""

    mapping = None
    start = 0
    first = cleaned[0]
    low = [c.lower() for c in first]
    if any(c in _ALIAS_TO_FIELD for c in low):
        mapping = {}
        for idx, cell in enumerate(low):
            field = _ALIAS_TO_FIELD.get(cell)
            if field and field not in mapping and field != "lot_key":
                mapping[field] = idx
        if "login" in mapping or "password" in mapping:
            start = 1

    result = []
    lot_key = ""
    for cells in cleaned[start:]:
        if mapping is not None:
            values = {}
            for field in RECORD_FIELDS:
                idx = mapping.get(field)
                values[field] = cells[idx] if idx is not None and idx < len(cells) else ""
            # ключ лота ищем по исходному заголовку
            lot_idx = None
            for idx, cell in enumerate(low):
                if cell in _HEADER_ALIASES["lot_key"]:
                    lot_idx = idx
                    break
            if not lot_key and lot_idx is not None and lot_idx < len(cells):
                lot_key = cells[lot_idx]
            record = _normalize_record([values[f] for f in RECORD_FIELDS])
        else:
            record = _normalize_record(cells)
        if record:
            result.append(record)
    return result, lot_key


def parse_csv(text: str) -> list[tuple[str, str, str]]:
    """Разбирает CSV с колонками login,password,steam_guard (порядок фиксирован).

    Первая строка-заголовок распознаётся и пропускается.
    """
    result = []
    reader = csv.reader(io.StringIO(text.replace("\r\n", "\n").replace("\r", "\n")))
    for row in reader:
        if not row:
            continue
        cells = [c.strip() for c in row]
        if len(cells) < 2:
            continue
        low = [c.lower() for c in cells]
        if low[0] in ("login", "логин", "username") or low[1] in ("password", "пароль"):
            continue
        if not cells[0] or not cells[1]:
            continue
        secret = cells[2] if len(cells) > 2 else ""
        result.append((cells[0], cells[1], secret))
    return result


def parse_csv_records(text: str) -> list[tuple[str, str, str, str, str, str, str]]:
    """Полный разбор CSV: понимает заголовки и порядок колонок."""
    rows = list(csv.reader(io.StringIO(text.replace("\r\n", "\n").replace("\r", "\n"))))
    records, _ = _parse_rows(rows)
    return records


def parse_csv_records_with_lot(text: str) -> tuple[list[tuple[str, str, str, str, str, str, str]], str]:
    """Полный разбор CSV плюс необязательный столбец lot_key."""
    rows = list(csv.reader(io.StringIO(text.replace("\r\n", "\n").replace("\r", "\n"))))
    return _parse_rows(rows)


def read_text_file(path: str) -> str:
    """Читает текстовый файл, пробуя UTF-8 (с BOM) и windows-1251."""
    with open(path, "rb") as f:
        raw = f.read()
    for encoding in ("utf-8-sig", "utf-8", "cp1251"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def parse_xlsx_records(path: str) -> tuple[list[tuple[str, str, str, str, str, str, str]], str]:
    """Читает XLSX через openpyxl. Возвращает (записи, ключ лота)."""
    try:
        import openpyxl  # type: ignore
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError("Для импорта XLSX установите библиотеку openpyxl (pip install openpyxl)") from exc
    workbook = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        sheet = workbook.active
        rows = [list(row) for row in sheet.iter_rows(values_only=True)]
    finally:
        workbook.close()
    return _parse_rows(rows)


def export_csv(items) -> str:
    """Формирует CSV склада (включая пароли) для резервной копии."""
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(["lot_key", *RECORD_FIELDS, "note", "status"])
    for item in items:
        writer.writerow([
            item.get("lot_key", ""), item.get("login", ""), item.get("password", ""),
            item.get("steam_guard", ""), item.get("email", ""),
            item.get("email_password", ""), item.get("backup_codes", ""),
            item.get("region", ""), item.get("note", ""), item.get("status", ""),
        ])
    return out.getvalue()


def export_csv_safe(items) -> str:
    """Экспорт списка аккаунтов без паролей и секретов — для отчётов и сверки."""
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(["lot_key", "login", "email", "steam_guard", "region", "note", "status"])
    for item in items:
        if "steam_guard_present" in item:
            has_guard = bool(item.get("steam_guard_present"))
        else:
            has_guard = bool(str(item.get("steam_guard") or "").strip())
        writer.writerow([
            item.get("lot_key", ""), item.get("login", ""), item.get("email", ""),
            "да" if has_guard else "нет", item.get("region", ""),
            item.get("note", ""), item.get("status", ""),
        ])
    return out.getvalue()


def parse_mafile(path: str) -> dict:
    """Разбирает .maFile Steam Desktop Authenticator.

    Возвращает словарь: login, steam_guard (shared_secret), identity_secret,
    device_id, steamid. Пароль в maFile обычно не хранится.
    """
    import json
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            data = json.load(f)
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"Не удалось прочитать maFile: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError("maFile должен содержать JSON-объект")
    login = str(data.get("account_name") or data.get("login") or "").strip()
    shared_secret = str(data.get("shared_secret") or "").strip()
    if not login or not shared_secret:
        raise ValueError("В maFile нет account_name или shared_secret")
    steamid = data.get("steamid") or data.get("SteamID")
    if not steamid and isinstance(data.get("Session"), dict):
        steamid = data["Session"].get("SteamID")
    return {
        "login": login,
        "steam_guard": shared_secret,
        "identity_secret": str(data.get("identity_secret") or "").strip(),
        "device_id": str(data.get("device_id") or "").strip(),
        "steamid": str(steamid or "").strip(),
        "password": str(data.get("password") or ""),
    }
