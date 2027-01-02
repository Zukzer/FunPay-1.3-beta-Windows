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
    "purchase_cost": {"purchase_cost", "cost", "цена закупки", "цена_закупки", "закупка", "себестоимость"},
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


def _parse_rows(rows, include_cost: bool = False):
    """Разбирает строки таблицы с возможным заголовком. Возвращает (записи, ключ лота).

    include_cost=False — записи из 7 полей (совместимость).
    include_cost=True — каждая запись дополняется 8-м полем purchase_cost.
    """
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
    low = [c.lower().lstrip("\ufeff") for c in first]
    if any(c in _ALIAS_TO_FIELD for c in low) or any(
            c in _HEADER_ALIASES["purchase_cost"] for c in low):
        mapping = {}
        for idx, cell in enumerate(low):
            field = _ALIAS_TO_FIELD.get(cell)
            if field and field not in mapping and field != "lot_key":
                mapping[field] = idx
        if "login" in mapping or "password" in mapping:
            start = 1

    cost_idx = next((idx for idx, cell in enumerate(low)
                     if cell in _HEADER_ALIASES["purchase_cost"]), None)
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
            if record and include_cost:
                cost = cells[cost_idx] if cost_idx is not None and cost_idx < len(cells) else ""
                record = record + (cost,)
        else:
            if include_cost:
                base = _normalize_record(cells[:7] if len(cells) >= 7 else cells)
                if base:
                    cost = cells[7] if len(cells) > 7 else ""
                    record = base + (cost,)
                else:
                    record = None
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


def parse_csv_records_with_lot_cost(text: str):
    """Разбор CSV с lot_key и закупочной ценой (8-е поле purchase_cost)."""
    rows = list(csv.reader(io.StringIO(text.replace("\r\n", "\n").replace("\r", "\n"))))
    return _parse_rows(rows, include_cost=True)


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


def parse_xlsx_records(path: str, include_cost: bool = False):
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
    return _parse_rows(rows, include_cost=include_cost)


def export_csv(items) -> str:
    """Формирует CSV склада (включая пароли) для резервной копии."""
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(["lot_key", *RECORD_FIELDS, "purchase_cost", "note", "status"])
    for item in items:
        writer.writerow([
            item.get("lot_key", ""), item.get("login", ""), item.get("password", ""),
            item.get("steam_guard", ""), item.get("email", ""),
            item.get("email_password", ""), item.get("backup_codes", ""),
            item.get("region", ""), item.get("purchase_cost", ""),
            item.get("note", ""), item.get("status", ""),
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


def _lookup_mafile_field(mapping, names):
    """Ищет поле в JSON без учёта регистра и подчёркиваний в имени ключа."""
    if not isinstance(mapping, dict):
        return None
    normalized = {}
    for key, value in mapping.items():
        normalized.setdefault(str(key).replace("_", "").lower(), value)
    for name in names:
        value = normalized.get(name.replace("_", "").lower())
        if value is None:
            continue
        if isinstance(value, str):
            if value.strip():
                return value
        elif str(value).strip():
            return value
    return None


def _mafile_field(data: dict, names):
    """Ищет поле в корне maFile и в типичных вложенных объектах."""
    value = _lookup_mafile_field(data, names)
    if value is not None:
        return value
    for container in ("Session", "Account", "Credentials", "Login"):
        nested = _lookup_mafile_field(data, (container,))
        if isinstance(nested, dict):
            value = _lookup_mafile_field(nested, names)
            if value is not None:
                return value
    return None


def parse_mafile(path: str) -> dict:
    """Разбирает .maFile Steam Desktop Authenticator.

    Возвращает словарь: login, steam_guard (shared_secret), identity_secret,
    device_id, steamid, password. Пароль берётся из maFile, если экспортёр его
    сохранил (password/Password/account_password, в корне или во вложенных
    объектах); в стандартном SDA-файле пароля обычно нет.
    """
    import json
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            data = json.load(f)
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"Не удалось прочитать maFile: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError("maFile должен содержать JSON-объект")
    login = str(_mafile_field(
        data, ("account_name", "accountname", "login", "username", "steam_login")) or "").strip()
    shared_secret = str(_mafile_field(data, ("shared_secret", "sharedsecret")) or "").strip()
    if not login or not shared_secret:
        raise ValueError("В maFile нет account_name или shared_secret")
    steamid = _mafile_field(data, ("steamid", "steam_id"))
    password = _mafile_field(
        data, ("password", "passwd", "account_password", "steam_password", "steam_pass"))
    email = _mafile_field(data, ("email", "e_mail", "mail", "email_address"))
    email_password = _mafile_field(
        data, ("email_password", "emailpassword", "mail_password", "mailpassword"))
    return {
        "login": login,
        "steam_guard": shared_secret,
        "identity_secret": str(_mafile_field(data, ("identity_secret", "identitysecret")) or "").strip(),
        "device_id": str(_mafile_field(data, ("device_id", "deviceid")) or "").strip(),
        "steamid": str(steamid or "").strip(),
        "password": str(password if password is not None else ""),
        "email": str(email or "").strip(),
        "email_password": str(email_password if email_password is not None else ""),
    }


def _record_from_sidecar_cells(cells, sep: str) -> dict:
    """Преобразует строку соседнего файла в поля аккаунта."""
    cells = [str(c).strip() for c in cells]
    if sep in (":", "|") or (sep == "," and len(cells) == 4 and "@" in cells[2]):
        # login:password / login|password|email|email_password / login,password,email,email_password
        return {
            "password": cells[1] if len(cells) > 1 else "",
            "email": cells[2] if len(cells) > 2 else "",
            "email_password": cells[3] if len(cells) > 3 else "",
        }
    # Стандартный формат импорта: login;password;steam_guard;email;email_password;...
    return {
        "password": cells[1] if len(cells) > 1 else "",
        "email": cells[3] if len(cells) > 3 else "",
        "email_password": cells[4] if len(cells) > 4 else "",
    }


def _find_record_in_text(text: str, login: str) -> dict:
    """Ищет пароль/почту/пароль почты для логина в тексте или CSV."""
    target = login.strip().casefold()
    empty = {"password": "", "email": "", "email_password": ""}
    if not target:
        return empty
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    rows = list(csv.reader(io.StringIO(normalized)))
    # CSV/TSV с заголовком login,password,email,email_password (или русскими аналогами)
    for header_idx, header in enumerate(rows[:5]):
        low = [c.strip().lower().lstrip("\ufeff") for c in header]
        login_idx = next((i for i, c in enumerate(low) if c in _HEADER_ALIASES["login"]), None)
        pass_idx = next((i for i, c in enumerate(low)
                         if c in _HEADER_ALIASES["password"] or c in ("passwd", "пароль")), None)
        email_idx = next((i for i, c in enumerate(low) if c in _HEADER_ALIASES["email"]), None)
        email_pass_idx = next(
            (i for i, c in enumerate(low) if c in _HEADER_ALIASES["email_password"]), None)
        if login_idx is None or (pass_idx is None and email_idx is None and email_pass_idx is None):
            continue
        for row in rows[header_idx + 1:]:
            if len(row) > login_idx and row[login_idx].strip().casefold() == target:
                result = dict(empty)
                if pass_idx is not None and len(row) > pass_idx:
                    result["password"] = row[pass_idx].strip()
                if email_idx is not None and len(row) > email_idx:
                    result["email"] = row[email_idx].strip()
                if email_pass_idx is not None and len(row) > email_pass_idx:
                    result["email_password"] = row[email_pass_idx].strip()
                if any(result.values()):
                    return result
    for raw in normalized.splitlines():
        line = raw.strip().lstrip("\ufeff")
        if not line or line.startswith("#"):
            continue
        for sep in ("\t", ";", "|", ",", ":"):
            if sep in line:
                break
        else:
            continue
        cells = line.split(sep)
        if len(cells) >= 2 and cells[0].strip().casefold() == target:
            result = _record_from_sidecar_cells(cells, sep)
            if result.get("password") or result.get("email") or result.get("email_password"):
                return result
    return empty


def _iter_sidecar_files(mafile_path: str):
    directory = os.path.dirname(os.path.abspath(mafile_path or ""))
    if not directory or not os.path.isdir(directory):
        return
    dirs = [directory]
    parent = os.path.dirname(directory)
    if parent and parent != directory and os.path.isdir(parent):
        dirs.append(parent)
    preferred_words = ("logpass", "log_pas", "passwords", "passwd", "accounts",
                       "logins", "email", "почта", "пароль", "логин")
    for folder in dirs:
        try:
            entries = [e for e in os.scandir(folder)
                       if e.is_file() and os.path.splitext(e.name)[1].lower() in (".txt", ".csv")]
        except OSError:
            continue
        entries.sort(key=lambda e: (
            0 if any(word in e.name.lower() for word in preferred_words) else 1,
            e.name.lower(),
        ))
        for entry in entries[:100]:
            try:
                if entry.stat().st_size > 5 * 1024 * 1024:
                    continue
                text = read_text_file(entry.path)
            except OSError:
                continue
            yield text


def find_account_details_for_login(mafile_path: str, login: str) -> dict:
    """Ищет пароль, почту и пароль почты для логина в соседних .txt/.csv.

    Полезно, когда .maFile стандартный (без пароля/почты), а рядом лежит
    logpass.txt/passwords.txt/accounts.csv. Поля могут дополняться из разных
    файлов: например, пароль из logpass.txt, почта из emails.csv.
    """
    target = str(login or "").strip()
    result = {"password": "", "email": "", "email_password": ""}
    if not target:
        return result
    for text in _iter_sidecar_files(mafile_path):
        record = _find_record_in_text(text, target)
        for key in result:
            if not result[key] and record.get(key):
                result[key] = record[key]
        if all(result.values()):
            break
    return result


def find_password_for_login(mafile_path: str, login: str) -> str:
    """Ищет пароль для логина в соседних .txt/.csv файлах рядом с maFile."""
    return find_account_details_for_login(mafile_path, login).get("password", "")
