# -*- coding: utf-8 -*-
"""Хранение аккаунтов (склад), заказов, аренд, отзывов и чатов в SQLite.

Пароли, Steam Guard секреты, identity_secret, пароли почты и резервные коды
шифруются Windows DPAPI при записи и расшифровываются при чтении (если доступно).
"""
import os
import sqlite3
import threading
import time
from datetime import datetime

from . import secrets as secrets_mod

# Статусы аккаунта
STATUS_FREE = "свободен"
STATUS_RESERVED = "резерв"
STATUS_SOLD = "продан"
STATUS_REFUNDED = "возврат"
STATUS_RENTED = "арендован"
STATUS_CHECK = "ожидает проверки"
STATUS_PROBLEM = "требует внимания"

# Статусы заказа
ORDER_DELIVERED = "выдан"
ORDER_SOLD_OUT = "нет товара"
ORDER_ERROR = "ошибка"
ORDER_REFUNDED = "возврат"

PROCESSED_ORDER_STATUSES = (ORDER_DELIVERED, ORDER_SOLD_OUT, ORDER_REFUNDED)

# Статусы аренды
RENTAL_ACTIVE = "активна"
RENTAL_EXPIRED = "истекла"
RENTAL_RETURNED = "возвращена"
RENTAL_REFUNDED = "возврат"
RENTAL_CANCELLED = "отменена"

_ACCOUNT_EXTRA_COLUMNS = {
    "email": "TEXT DEFAULT ''",
    "email_password": "TEXT DEFAULT ''",
    "backup_codes": "TEXT DEFAULT ''",
    "region": "TEXT DEFAULT ''",
    "reserved_at": "REAL",
    "sold_at": "REAL",
    "order_id": "TEXT DEFAULT ''",
    "identity_secret": "TEXT DEFAULT ''",
    "last_check_at": "REAL",
    "last_check_ok": "INTEGER",
    "last_check_message": "TEXT DEFAULT ''",
    "purchase_cost": "REAL DEFAULT 0",
    "updated_at": "REAL",
}

_SENSITIVE_ACCOUNT_FIELDS = (
    "password", "steam_guard", "email_password", "backup_codes", "identity_secret",
)

_ACCOUNT_EDITABLE_FIELDS = (
    "lot_key", "login", "password", "steam_guard", "email", "email_password",
    "backup_codes", "region", "note", "identity_secret", "purchase_cost",
)

_ORDER_FIELDS = ("chat_id", "buyer", "lot_key", "description", "price",
                 "account_id", "account_login", "status", "created_at",
                 "updated_at", "followup_due", "followup_sent",
                 "order_kind", "rental_id", "replacement_count")

_ORDER_EXTRA_COLUMNS = {
    "order_kind": "TEXT DEFAULT 'sale'",
    "rental_id": "INTEGER",
    "replacement_count": "INTEGER DEFAULT 0",
}


class AccountStorage:
    """Таблицы accounts, orders, rentals, chat_state, review_log."""

    def __init__(self, db_path: str):
        self.db_path = db_path
        os.makedirs(os.path.dirname(db_path), exist_ok=True)
        self._lock = threading.RLock()
        self.last_migration_errors = []
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        try:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.execute("PRAGMA busy_timeout=5000")
            self._conn.execute("PRAGMA secure_delete=ON")
        except sqlite3.Error:
            pass
        self._create_table()
        self._migrate()
        self._create_extra_tables()

    def _create_table(self):
        with self._lock:
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS accounts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    lot_key TEXT NOT NULL,
                    login TEXT NOT NULL,
                    password TEXT NOT NULL,
                    steam_guard TEXT DEFAULT '',
                    note TEXT DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'свободен',
                    created_at REAL NOT NULL
                )
                """
            )
            self._conn.commit()

    def _migrate(self):
        with self._lock:
            columns = {row["name"] for row in self._conn.execute("PRAGMA table_info(accounts)")}
            changed = False
            for name, definition in _ACCOUNT_EXTRA_COLUMNS.items():
                if name not in columns:
                    self._conn.execute(f"ALTER TABLE accounts ADD COLUMN {name} {definition}")
                    changed = True
            if changed:
                self._conn.commit()

    def _create_extra_tables(self):
        with self._lock:
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS orders (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    order_id TEXT UNIQUE NOT NULL,
                    chat_id TEXT DEFAULT '',
                    buyer TEXT DEFAULT '',
                    lot_key TEXT DEFAULT '',
                    description TEXT DEFAULT '',
                    price REAL DEFAULT 0,
                    account_id INTEGER,
                    account_login TEXT DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'выдан',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    followup_due REAL,
                    followup_sent INTEGER DEFAULT 0,
                    order_kind TEXT DEFAULT 'sale',
                    rental_id INTEGER,
                    replacement_count INTEGER DEFAULT 0
                )
                """
            )
            order_columns = {row["name"] for row in self._conn.execute("PRAGMA table_info(orders)")}
            changed = False
            for name, definition in _ORDER_EXTRA_COLUMNS.items():
                if name not in order_columns:
                    self._conn.execute(f"ALTER TABLE orders ADD COLUMN {name} {definition}")
                    changed = True
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS rentals (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    order_id TEXT UNIQUE NOT NULL,
                    account_id INTEGER,
                    lot_key TEXT NOT NULL DEFAULT '',
                    buyer TEXT DEFAULT '',
                    chat_id TEXT DEFAULT '',
                    duration_minutes INTEGER NOT NULL DEFAULT 0,
                    started_at REAL NOT NULL,
                    ends_at REAL NOT NULL,
                    ended_at REAL,
                    status TEXT NOT NULL DEFAULT 'активна',
                    reminders_sent TEXT DEFAULT '',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                )
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS review_log (
                    order_id TEXT PRIMARY KEY,
                    replied_at REAL,
                    bonus_given_at REAL,
                    stars INTEGER,
                    review_text TEXT DEFAULT '',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                )
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS chat_state (
                    chat_id TEXT PRIMARY KEY,
                    last_auto_reply_at REAL NOT NULL DEFAULT 0,
                    updated_at REAL
                )
                """
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_accounts_lot_status ON accounts(lot_key, status)")
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_orders_order_id ON orders(order_id)")
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_rentals_status_ends ON rentals(status, ends_at)")
            if changed:
                self._conn.commit()
            self._conn.commit()

    # ---------- Шифрование полей ----------
    @staticmethod
    def _encrypt_fields(values: dict) -> dict:
        result = dict(values)
        for field in _SENSITIVE_ACCOUNT_FIELDS:
            value = result.get(field)
            if isinstance(value, str) and value:
                # Fail closed: без доступного шифрования секрет не записывается открытым.
                result[field] = secrets_mod.protect(value)
        return result

    def reencrypt_secrets(self) -> int:
        """Перешифровывает старые DPAPI-секреты активным vault (AES-256-GCM)."""
        fields = [f for f in _SENSITIVE_ACCOUNT_FIELDS]
        self.last_migration_errors = []
        if not fields:
            return 0
        with self._lock:
            try:
                columns = ", ".join(["id", *fields])
                rows = self._conn.execute(f"SELECT {columns} FROM accounts").fetchall()
                changed = 0
                for row in rows:
                    updates = {}
                    for field in fields:
                        if field not in row.keys():
                            continue
                        value = row[field]
                        if not isinstance(value, str) or not value:
                            continue
                        if value.startswith(secrets_mod.PREFIX_VAULT):
                            continue
                        try:
                            plain = (secrets_mod.unprotect(value)
                                     if secrets_mod.is_protected(value) else value)
                            encrypted = secrets_mod.protect(plain)
                        except Exception as exc:  # noqa: BLE001
                            self.last_migration_errors.append(
                                f"id={row['id']}, поле {field}: {exc}")
                            continue
                        if encrypted != value:
                            updates[field] = encrypted
                    if updates:
                        assignments = ", ".join(f"{key} = ?" for key in updates)
                        self._conn.execute(
                            f"UPDATE accounts SET {assignments} WHERE id = ?",
                            [*updates.values(), row["id"]],
                        )
                        changed += 1
                if changed:
                    self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
            try:
                self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except sqlite3.Error:
                pass
            return changed

    @staticmethod
    def _decrypt_row(row) -> dict:
        item = dict(row)
        for field in _SENSITIVE_ACCOUNT_FIELDS:
            value = item.get(field)
            if isinstance(value, str) and value and secrets_mod.is_protected(value):
                try:
                    item[field] = secrets_mod.unprotect(value)
                except Exception:  # noqa: BLE001
                    item[field] = ""
        for field in _ACCOUNT_EXTRA_COLUMNS:
            if field not in item:
                item[field] = None if field.endswith("_at") else ""
        return item

    @staticmethod
    def _normalize_row(row) -> tuple:
        if isinstance(row, (list, tuple)):
            cells = list(row)
        else:
            cells = [row]
        cells = [("" if c is None else str(c)) for c in cells]
        if len(cells) < 2:
            return ("", "", "", "", "", "", "")
        cells = cells + [""] * (7 - len(cells))
        return (cells[0].strip(), cells[1], cells[2].strip(), cells[3].strip(),
                cells[4], cells[5], cells[6].strip())

    @staticmethod
    def _normalize_row_with_cost(row):
        """Нормализует запись (7 или 8 полей) и отдельно возвращает purchase_cost."""
        if not isinstance(row, (list, tuple)):
            return AccountStorage._normalize_row(row), 0.0
        cells = list(row)
        base = AccountStorage._normalize_row(cells[:7] if len(cells) >= 7 else cells)
        raw_cost = cells[7] if len(cells) > 7 else ""
        try:
            cost = max(0.0, float(str(raw_cost).replace(",", ".").strip() or 0))
        except (TypeError, ValueError):
            cost = 0.0
        return base, cost

    # ---------- Аккаунты ----------
    _ACCOUNT_INSERT_SQL = (
        "INSERT INTO accounts (lot_key, login, password, steam_guard, note, status, created_at,"
        " email, email_password, backup_codes, region, identity_secret, purchase_cost, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
    )

    def _account_insert_params(self, lot_key: str, login: str, password: str,
                               steam_guard: str, note: str, email: str,
                               email_password: str, backup_codes: str, region: str,
                               identity_secret: str = "", purchase_cost=0.0,
                               now: float | None = None):
        encrypted = self._encrypt_fields({
            "password": password, "steam_guard": (steam_guard or "").strip(),
            "email_password": email_password, "backup_codes": backup_codes,
            "identity_secret": (identity_secret or "").strip(),
        })
        now = time.time() if now is None else now
        try:
            cost = max(0.0, float(str(purchase_cost or 0).replace(",", ".")))
        except (TypeError, ValueError):
            cost = 0.0
        return (lot_key.strip(), login.strip(), encrypted["password"],
                encrypted["steam_guard"], note or "", STATUS_FREE, now,
                (email or "").strip(), encrypted["email_password"],
                encrypted["backup_codes"], (region or "").strip(),
                encrypted["identity_secret"], cost, now)

    def add(self, lot_key: str, login: str, password: str,
            steam_guard: str = "", note: str = "", email: str = "",
            email_password: str = "", backup_codes: str = "", region: str = "",
            identity_secret: str = "", purchase_cost=0.0) -> int:
        params = self._account_insert_params(
            lot_key, login, password, steam_guard, note, email,
            email_password, backup_codes, region, identity_secret,
            purchase_cost=purchase_cost)
        with self._lock:
            cur = self._conn.execute(self._ACCOUNT_INSERT_SQL, params)
            self._conn.commit()
            return cur.lastrowid

    def add_many(self, lot_key: str, rows, note: str = "") -> int:
        """Добавляет список записей (3 или 7 полей) одним коммитом. Возвращает количество."""
        prepared = []
        now = time.time()
        for row in rows:
            (login, password, secret, email, email_password, backup_codes, region), purchase_cost = \
                self._normalize_row_with_cost(row)
            if not login or not password:
                continue
            prepared.append(self._account_insert_params(
                lot_key, login, password, secret, note, email,
                email_password, backup_codes, region,
                purchase_cost=purchase_cost, now=now))
        if not prepared:
            return 0
        with self._lock:
            try:
                self._conn.executemany(self._ACCOUNT_INSERT_SQL, prepared)
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
        return len(prepared)

    def add_many_unique(self, lot_key: str, rows, note: str = "") -> tuple[int, int]:
        """Добавляет записи, пропуская дубли по логину внутри лота, одним коммитом."""
        added = 0
        skipped = 0
        now = time.time()
        with self._lock:
            existing = {
                row["login"].strip().lower()
                for row in self._conn.execute(
                    "SELECT login FROM accounts WHERE lower(lot_key) = lower(?)", (lot_key.strip(),))
            }
            prepared = []
            for row in rows:
                (login, password, secret, email, email_password, backup_codes, region), purchase_cost = \
                    self._normalize_row_with_cost(row)
                if not login or not password:
                    skipped += 1
                    continue
                key = login.lower()
                if key in existing:
                    skipped += 1
                    continue
                prepared.append(self._account_insert_params(
                    lot_key, login, password, secret, note, email,
                    email_password, backup_codes, region,
                    purchase_cost=purchase_cost, now=now))
                existing.add(key)
            if prepared:
                try:
                    self._conn.executemany(self._ACCOUNT_INSERT_SQL, prepared)
                    self._conn.commit()
                except Exception:
                    self._conn.rollback()
                    raise
                added = len(prepared)
        return added, skipped

    def login_exists(self, lot_key: str, login: str) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM accounts WHERE lower(lot_key) = lower(?) AND lower(login) = lower(?) LIMIT 1",
                (lot_key.strip(), login.strip()),
            ).fetchone()
        return row is not None

    def duplicate_login_groups(self) -> list[dict]:
        """Группы аккаунтов с одинаковым логином (без учёта регистра) по всем лотам."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, lot_key, login, status FROM accounts ORDER BY id"
            ).fetchall()
        groups = {}
        for row in rows:
            key = str(row["login"] or "").strip().casefold()
            if not key:
                continue
            groups.setdefault(key, []).append({
                "id": int(row["id"]),
                "lot_key": str(row["lot_key"] or ""),
                "login": str(row["login"] or ""),
                "status": str(row["status"] or ""),
            })
        result = []
        for items in groups.values():
            if len(items) > 1:
                result.append({"login": items[0]["login"], "items": items})
        result.sort(key=lambda group: group["login"].casefold())
        return result

    def latest_order_for_chat(self, chat_id, buyer: str = "",
                              sale_only: bool = False) -> dict | None:
        """Последний выданный заказ по чату покупателя (для жалоб и замен)."""
        chat_key = str(chat_id or "").strip()
        buyer_key = str(buyer or "").strip()
        query = ("SELECT * FROM orders WHERE status = ?"
                 " AND COALESCE(order_kind, 'sale') != 'rent'" if sale_only else
                 "SELECT * FROM orders WHERE status = ?")
        params = [ORDER_DELIVERED]
        filters = []
        if chat_key:
            filters.append("chat_id = ?")
            params.append(chat_key)
        if buyer_key:
            filters.append("lower(buyer) = lower(?)")
            params.append(buyer_key)
        if filters:
            query += " AND (" + " OR ".join(filters) + ")"
        else:
            return None
        query += " ORDER BY updated_at DESC, id DESC LIMIT 1"
        with self._lock:
            row = self._conn.execute(query, params).fetchone()
        return dict(row) if row is not None else None

    def buyer_history(self, buyer: str) -> dict:
        """Краткая история заказов покупателя: всего, выдано, возвратов."""
        name = str(buyer or "").strip()
        if not name:
            return {"total": 0, "delivered": 0, "refunds": 0, "errors": 0}
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) AS total,"
                " COALESCE(SUM(CASE WHEN status = ? THEN 1 ELSE 0 END), 0) AS delivered,"
                " COALESCE(SUM(CASE WHEN status = ? THEN 1 ELSE 0 END), 0) AS refunds,"
                " COALESCE(SUM(CASE WHEN status IN (?, ?) THEN 1 ELSE 0 END), 0) AS errors"
                " FROM orders WHERE lower(buyer) = lower(?)",
                (ORDER_DELIVERED, ORDER_REFUNDED, ORDER_SOLD_OUT, ORDER_ERROR, name),
            ).fetchone()
        return {
            "total": int(row["total"] or 0),
            "delivered": int(row["delivered"] or 0),
            "refunds": int(row["refunds"] or 0),
            "errors": int(row["errors"] or 0),
        }

    def get_account(self, account_id: int) -> dict | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM accounts WHERE id = ?", (int(account_id),)).fetchone()
        return self._decrypt_row(row) if row is not None else None

    def update_account(self, account_id: int, **fields) -> bool:
        """Обновляет поля аккаунта. Пароли и секреты шифруются."""
        allowed = {k: v for k, v in fields.items() if k in _ACCOUNT_EDITABLE_FIELDS}
        if not allowed:
            return False
        encrypted = self._encrypt_fields(allowed)
        encrypted["updated_at"] = time.time()
        assignments = ", ".join(f"{key} = ?" for key in encrypted)
        with self._lock:
            cur = self._conn.execute(
                f"UPDATE accounts SET {assignments} WHERE id = ?",
                [*encrypted.values(), int(account_id)],
            )
            self._conn.commit()
            return cur.rowcount > 0

    def set_check_result(self, account_id: int, ok: bool, message: str,
                         checked_at: float | None = None):
        ts = time.time() if checked_at is None else checked_at
        with self._lock:
            self._conn.execute(
                "UPDATE accounts SET last_check_at = ?, last_check_ok = ?, last_check_message = ?,"
                " updated_at = ? WHERE id = ?",
                (ts, 1 if ok else 0, str(message or ""), ts, int(account_id)),
            )
            self._conn.commit()

    def all(self, query: str = "") -> list[dict]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM accounts ORDER BY id").fetchall()
        items = [self._decrypt_row(r) for r in rows]
        if query:
            q = query.lower()
            items = [i for i in items if q in i["login"].lower() or q in i["lot_key"].lower()
                     or q in i["note"].lower() or q in i["status"].lower()
                     or q in (i.get("email") or "").lower()]
        return items

    def list_accounts_summary(self, query: str = "", status: str = "",
                              lot_key: str = "") -> list[dict]:
        """Облегчённый список аккаунтов для таблицы без расшифровки паролей и секретов."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, lot_key, login, email, steam_guard, note, status, region,"
                " purchase_cost, last_check_at, last_check_ok, last_check_message"
                " FROM accounts ORDER BY id").fetchall()
        q = str(query or "").strip().lower()
        status_filter = str(status or "").strip().lower()
        lot_filter = str(lot_key or "").strip().lower()
        items = []
        for row in rows:
            item = dict(row)
            row_status = str(item.get("status") or "").strip().lower()
            row_lot = str(item.get("lot_key") or "").strip().lower()
            if status_filter and status_filter != "все статусы" and row_status != status_filter:
                continue
            if lot_filter and lot_filter != "все лоты" and row_lot != lot_filter:
                continue
            if q and not any(q in str(item.get(field) or "").lower()
                             for field in ("login", "lot_key", "note", "status", "email")):
                continue
            item["steam_guard_present"] = bool(str(item.get("steam_guard") or "").strip())
            item.pop("steam_guard", None)
            items.append(item)
        return items

    def delete(self, account_id: int):
        with self._lock:
            self._conn.execute("DELETE FROM accounts WHERE id = ?", (account_id,))
            self._conn.commit()

    def delete_by_status(self, status: str) -> int:
        with self._lock:
            cur = self._conn.execute("DELETE FROM accounts WHERE status = ?", (status,))
            self._conn.commit()
            return cur.rowcount

    def delete_sold(self) -> int:
        return self.delete_by_status(STATUS_SOLD)

    def set_status(self, account_id: int, status: str):
        now = time.time()
        with self._lock:
            if status == STATUS_SOLD:
                self._conn.execute(
                    "UPDATE accounts SET status = ?, sold_at = ?, updated_at = ? WHERE id = ?",
                    (status, now, now, account_id))
            elif status == STATUS_FREE:
                self._conn.execute(
                    "UPDATE accounts SET status = ?, reserved_at = NULL, sold_at = NULL,"
                    " updated_at = ? WHERE id = ?",
                    (status, now, account_id))
            elif status == STATUS_RESERVED:
                self._conn.execute(
                    "UPDATE accounts SET status = ?, reserved_at = ?, updated_at = ? WHERE id = ?",
                    (status, now, now, account_id))
            else:
                self._conn.execute(
                    "UPDATE accounts SET status = ?, updated_at = ? WHERE id = ?",
                    (status, now, account_id))
            self._conn.commit()

    @staticmethod
    def _pick_free(rows, order_text: str = "", lot_id=None):
        lot_str = str(lot_id).strip().lower() if lot_id not in (None, "") else ""
        text = (order_text or "").lower()
        if lot_str:
            for acc in rows:
                if acc["lot_key"].strip().lower() == lot_str:
                    return acc
        if text:
            for acc in rows:
                key = acc["lot_key"].strip().lower()
                if key and key in text:
                    return acc
        return None

    def find_free_for_order(self, order_text: str = "", lot_id=None) -> dict | None:
        """Подбирает свободный аккаунт по ID лота или части названия/описания заказа."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM accounts WHERE status = ? ORDER BY id", (STATUS_FREE,)).fetchall()
        picked = self._pick_free(rows, order_text, lot_id)
        return self._decrypt_row(picked) if picked is not None else None

    def reserve_free_for_order(self, order_text: str = "", lot_id=None) -> dict | None:
        """Атомарно занимает свободный аккаунт (статус «резерв») и возвращает его."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM accounts WHERE status = ? ORDER BY id", (STATUS_FREE,)).fetchall()
            picked = self._pick_free(rows, order_text, lot_id)
            if picked is None:
                return None
            self._conn.execute(
                "UPDATE accounts SET status = ?, reserved_at = ?, updated_at = ? WHERE id = ? AND status = ?",
                (STATUS_RESERVED, time.time(), time.time(), picked["id"], STATUS_FREE),
            )
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM accounts WHERE id = ?", (picked["id"],)).fetchone()
        return self._decrypt_row(row) if row is not None else None

    def count_free(self, lot_key: str) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) AS c FROM accounts WHERE status = ? AND lower(lot_key) = lower(?)",
                (STATUS_FREE, str(lot_key))).fetchone()
        return int(row["c"]) if row else 0

    def stock_counts(self) -> list[dict]:
        """Остатки по каждому ключу лота."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT lot_key, status, COUNT(*) AS c FROM accounts GROUP BY lot_key, status ORDER BY lot_key"
            ).fetchall()
        lots: dict[str, dict] = {}
        for row in rows:
            lot = lots.setdefault(row["lot_key"], {
                "lot_key": row["lot_key"], "free": 0, "reserved": 0,
                "sold": 0, "refunded": 0, "rented": 0, "check": 0,
                "problem": 0, "total": 0,
            })
            status = row["status"]
            count = int(row["c"])
            lot["total"] += count
            if status == STATUS_FREE:
                lot["free"] += count
            elif status == STATUS_RESERVED:
                lot["reserved"] += count
            elif status == STATUS_SOLD:
                lot["sold"] += count
            elif status == STATUS_REFUNDED:
                lot["refunded"] += count
            elif status == STATUS_RENTED:
                lot["rented"] += count
            elif status == STATUS_CHECK:
                lot["check"] += count
            elif status == STATUS_PROBLEM:
                lot["problem"] += count
        return sorted(lots.values(), key=lambda x: x["lot_key"].lower())

    # ---------- Заказы ----------
    def get_order(self, order_id: str) -> dict | None:
        order_id = str(order_id).strip().lstrip("#")
        with self._lock:
            row = self._conn.execute("SELECT * FROM orders WHERE order_id = ?", (order_id,)).fetchone()
        return dict(row) if row is not None else None

    def upsert_order(self, order_id: str, **fields) -> dict:
        order_id = str(order_id).strip().lstrip("#")
        now = time.time()
        values = {k: v for k, v in fields.items() if k in _ORDER_FIELDS}
        with self._lock:
            existing = self._conn.execute("SELECT id FROM orders WHERE order_id = ?", (order_id,)).fetchone()
            if existing:
                values["updated_at"] = now
                if values:
                    assignments = ", ".join(f"{key} = ?" for key in values)
                    self._conn.execute(
                        f"UPDATE orders SET {assignments} WHERE order_id = ?",
                        [*values.values(), order_id],
                    )
            else:
                values.setdefault("status", ORDER_DELIVERED)
                values.setdefault("created_at", now)
                values.setdefault("order_kind", "sale")
                values["updated_at"] = now
                columns = ", ".join(["order_id", *values.keys()])
                placeholders = ", ".join(["?"] * (len(values) + 1))
                self._conn.execute(
                    f"INSERT INTO orders ({columns}) VALUES ({placeholders})",
                    [order_id, *values.values()],
                )
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM orders WHERE order_id = ?", (order_id,)).fetchone()
        return dict(row) if row is not None else {}

    def list_orders(self, limit: int = 200) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM orders ORDER BY created_at DESC, id DESC LIMIT ?", (int(limit),)
            ).fetchall()
        return [dict(r) for r in rows]

    def mark_refund(self, order_id: str) -> dict | None:
        """Помечает заказ, аренду и выданный аккаунт как «возврат»."""
        order_id = str(order_id).strip().lstrip("#")
        now = time.time()
        with self._lock:
            rental = self.get_rental_by_order(order_id)
            rental_updated = False
            if rental and rental["status"] == RENTAL_ACTIVE:
                self._conn.execute(
                    "UPDATE rentals SET status = ?, ended_at = ?, updated_at = ? WHERE id = ?",
                    (RENTAL_REFUNDED, now, now, rental["id"]),
                )
                rental_updated = True
                if rental.get("account_id"):
                    self._conn.execute(
                        "UPDATE accounts SET status = ?, updated_at = ? WHERE id = ? AND status IN (?, ?, ?)",
                        (STATUS_REFUNDED, now, rental["account_id"],
                         STATUS_RENTED, STATUS_CHECK, STATUS_PROBLEM),
                    )
            row = self._conn.execute("SELECT * FROM orders WHERE order_id = ?", (order_id,)).fetchone()
            if row is None:
                if rental_updated:
                    self._conn.commit()
                    return {
                        "order_id": order_id, "status": ORDER_REFUNDED,
                        "lot_key": rental.get("lot_key", ""),
                        "account_login": rental.get("account_login", ""),
                        "account_id": rental.get("account_id"),
                        "order_kind": "rent",
                    }
                return None
            order = dict(row)
            if order["status"] != ORDER_REFUNDED:
                self._conn.execute(
                    "UPDATE orders SET status = ?, updated_at = ? WHERE order_id = ?",
                    (ORDER_REFUNDED, now, order_id),
                )
                if order.get("account_id") and order.get("order_kind") != "rent":
                    self._conn.execute(
                        "UPDATE accounts SET status = ?, updated_at = ? WHERE id = ? AND status = ?",
                        (STATUS_REFUNDED, now, order["account_id"], STATUS_SOLD),
                    )
                self._conn.commit()
            updated = self._conn.execute("SELECT * FROM orders WHERE order_id = ?", (order_id,)).fetchone()
        return dict(updated) if updated is not None else None

    def pending_followups(self, now: float | None = None) -> list[dict]:
        now = time.time() if now is None else now
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM orders WHERE status = ? AND followup_due IS NOT NULL"
                " AND followup_sent = 0 AND followup_due <= ? AND chat_id != ''"
                " ORDER BY followup_due", (ORDER_DELIVERED, now),
            ).fetchall()
        return [dict(r) for r in rows]

    def mark_followup_sent(self, order_id: str):
        order_id = str(order_id).strip().lstrip("#")
        with self._lock:
            self._conn.execute(
                "UPDATE orders SET followup_sent = 1, updated_at = ? WHERE order_id = ?",
                (time.time(), order_id),
            )
            self._conn.commit()

    def stats(self, now: float | None = None) -> dict:
        """Статистика продаж и аренды: за сегодня и всего."""
        now = time.time() if now is None else now
        today_start = datetime.fromtimestamp(now).replace(
            hour=0, minute=0, second=0, microsecond=0).timestamp()
        with self._lock:
            today = self._conn.execute(
                "SELECT COUNT(*) AS c, COALESCE(SUM(price), 0) AS s FROM orders"
                " WHERE status = ? AND created_at >= ?", (ORDER_DELIVERED, today_start),
            ).fetchone()
            total = self._conn.execute(
                "SELECT COUNT(*) AS c, COALESCE(SUM(price), 0) AS s FROM orders WHERE status = ?",
                (ORDER_DELIVERED,),
            ).fetchone()
            today_sale = self._conn.execute(
                "SELECT COUNT(*) AS c, COALESCE(SUM(price), 0) AS s FROM orders"
                " WHERE status = ? AND created_at >= ? AND COALESCE(order_kind, 'sale') != 'rent'",
                (ORDER_DELIVERED, today_start),
            ).fetchone()
            today_rent = self._conn.execute(
                "SELECT COUNT(*) AS c, COALESCE(SUM(price), 0) AS s FROM orders"
                " WHERE status = ? AND created_at >= ? AND order_kind = 'rent'",
                (ORDER_DELIVERED, today_start),
            ).fetchone()
            total_sale = self._conn.execute(
                "SELECT COUNT(*) AS c, COALESCE(SUM(price), 0) AS s FROM orders"
                " WHERE status = ? AND COALESCE(order_kind, 'sale') != 'rent'", (ORDER_DELIVERED,),
            ).fetchone()
            total_rent = self._conn.execute(
                "SELECT COUNT(*) AS c, COALESCE(SUM(price), 0) AS s FROM orders"
                " WHERE status = ? AND order_kind = 'rent'", (ORDER_DELIVERED,),
            ).fetchone()
            today_cost_row = self._conn.execute(
                "SELECT COALESCE(SUM(a.purchase_cost), 0) AS c FROM orders o"
                " LEFT JOIN accounts a ON a.id = o.account_id"
                " WHERE o.status = ? AND o.created_at >= ?"
                " AND COALESCE(o.order_kind, 'sale') != 'rent'",
                (ORDER_DELIVERED, today_start),
            ).fetchone()
            total_cost_row = self._conn.execute(
                "SELECT COALESCE(SUM(a.purchase_cost), 0) AS c FROM orders o"
                " LEFT JOIN accounts a ON a.id = o.account_id"
                " WHERE o.status = ? AND COALESCE(o.order_kind, 'sale') != 'rent'",
                (ORDER_DELIVERED,),
            ).fetchone()
            by_lot_rows = self._conn.execute(
                "SELECT o.lot_key AS lot_key, COUNT(*) AS c, COALESCE(SUM(o.price), 0) AS s,"
                " COALESCE(SUM(CASE WHEN COALESCE(o.order_kind, 'sale') != 'rent'"
                " THEN a.purchase_cost ELSE 0 END), 0) AS cost"
                " FROM orders o LEFT JOIN accounts a ON a.id = o.account_id"
                " WHERE o.status = ? GROUP BY o.lot_key ORDER BY c DESC", (ORDER_DELIVERED,),
            ).fetchall()
        today_cost = float(today_cost_row["c"] or 0)
        total_cost = float(total_cost_row["c"] or 0)
        total_revenue = float(total["s"] or 0)
        today_revenue = float(today["s"] or 0)
        return {
            "today_count": int(today["c"]),
            "today_revenue": today_revenue,
            "total_count": int(total["c"]),
            "total_revenue": total_revenue,
            "today_cost": today_cost,
            "total_cost": total_cost,
            "today_profit": today_revenue - today_cost,
            "total_profit": total_revenue - total_cost,
            "sales_profit": float(total_sale["s"] or 0) - total_cost,
            "today_sales_count": int(today_sale["c"]),
            "today_sales_revenue": float(today_sale["s"] or 0),
            "today_rent_count": int(today_rent["c"]),
            "today_rent_revenue": float(today_rent["s"] or 0),
            "total_sales_count": int(total_sale["c"]),
            "total_sales_revenue": float(total_sale["s"] or 0),
            "total_rent_count": int(total_rent["c"]),
            "total_rent_revenue": float(total_rent["s"] or 0),
            "by_lot": [{
                "lot_key": r["lot_key"], "count": int(r["c"]),
                "revenue": float(r["s"] or 0), "cost": float(r["cost"] or 0),
                "profit": float(r["s"] or 0) - float(r["cost"] or 0),
            } for r in by_lot_rows],
        }

    # ---------- Аренды ----------
    def create_rental(self, order_id: str, account_id: int, lot_key: str,
                      buyer: str, chat_id, duration_minutes: int,
                      started_at: float, ends_at: float) -> dict:
        order_id = str(order_id).strip().lstrip("#")
        now = time.time()
        with self._lock:
            self._conn.execute(
                "INSERT INTO rentals (order_id, account_id, lot_key, buyer, chat_id,"
                " duration_minutes, started_at, ends_at, status, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (order_id, int(account_id), str(lot_key or ""), str(buyer or ""),
                 str(chat_id or ""), int(duration_minutes), started_at, ends_at,
                 RENTAL_ACTIVE, now, now),
            )
            self._conn.commit()
        return self.get_rental_by_order(order_id) or {}

    @staticmethod
    def _rental_row(row) -> dict:
        return dict(row) if row is not None else None

    def get_rental(self, rental_id: int) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT r.*, a.login AS account_login, a.status AS account_status"
                " FROM rentals r LEFT JOIN accounts a ON a.id = r.account_id WHERE r.id = ?",
                (int(rental_id),),
            ).fetchone()
        return self._rental_row(row)

    def get_rental_by_order(self, order_id: str) -> dict | None:
        order_id = str(order_id).strip().lstrip("#")
        with self._lock:
            row = self._conn.execute(
                "SELECT r.*, a.login AS account_login, a.status AS account_status"
                " FROM rentals r LEFT JOIN accounts a ON a.id = r.account_id WHERE r.order_id = ?",
                (order_id,),
            ).fetchone()
        return self._rental_row(row)

    def list_rentals(self, limit: int = 200, active_only: bool = False) -> list[dict]:
        with self._lock:
            if active_only:
                rows = self._conn.execute(
                    "SELECT r.*, a.login AS account_login, a.status AS account_status"
                    " FROM rentals r LEFT JOIN accounts a ON a.id = r.account_id"
                    " WHERE r.status = ? ORDER BY r.ends_at", (RENTAL_ACTIVE,),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT r.*, a.login AS account_login, a.status AS account_status"
                    " FROM rentals r LEFT JOIN accounts a ON a.id = r.account_id"
                    " ORDER BY CASE WHEN r.status = ? THEN 0 ELSE 1 END, r.ends_at DESC LIMIT ?",
                    (RENTAL_ACTIVE, int(limit)),
                ).fetchall()
        return [dict(r) for r in rows]

    def active_rentals(self) -> list[dict]:
        return self.list_rentals(active_only=True)

    def count_active_rentals(self) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) AS c FROM rentals WHERE status = ?", (RENTAL_ACTIVE,)).fetchone()
        return int(row["c"]) if row else 0

    def active_rental_for_buyer_lot(self, buyer: str, lot_key: str) -> dict | None:
        if not buyer:
            return None
        with self._lock:
            row = self._conn.execute(
                "SELECT r.*, a.login AS account_login, a.status AS account_status"
                " FROM rentals r LEFT JOIN accounts a ON a.id = r.account_id"
                " WHERE lower(r.buyer) = lower(?) AND lower(r.lot_key) = lower(?) AND r.status = ?"
                " ORDER BY r.ends_at DESC LIMIT 1",
                (str(buyer).strip(), str(lot_key).strip(), RENTAL_ACTIVE),
            ).fetchone()
        return self._rental_row(row)

    def active_rental_for_account(self, account_id: int) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT r.*, a.login AS account_login, a.status AS account_status"
                " FROM rentals r LEFT JOIN accounts a ON a.id = r.account_id"
                " WHERE r.account_id = ? AND r.status = ? ORDER BY r.ends_at DESC LIMIT 1",
                (int(account_id), RENTAL_ACTIVE),
            ).fetchone()
        return self._rental_row(row)

    def latest_rental_by_chat(self, chat_id) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT r.*, a.login AS account_login, a.status AS account_status"
                " FROM rentals r LEFT JOIN accounts a ON a.id = r.account_id"
                " WHERE r.chat_id = ? ORDER BY r.started_at DESC LIMIT 1",
                (str(chat_id),),
            ).fetchone()
        return self._rental_row(row)

    def extend_rental(self, rental_id: int, new_ends_at: float) -> dict | None:
        now = time.time()
        with self._lock:
            self._conn.execute(
                "UPDATE rentals SET ends_at = ?, reminders_sent = '', updated_at = ? WHERE id = ?",
                (new_ends_at, now, int(rental_id)),
            )
            self._conn.commit()
        return self.get_rental(rental_id)

    def set_rental_status(self, rental_id: int, status: str, ended_at: float | None = None) -> dict | None:
        now = time.time()
        with self._lock:
            if ended_at is not None:
                self._conn.execute(
                    "UPDATE rentals SET status = ?, ended_at = ?, updated_at = ? WHERE id = ?",
                    (status, ended_at, now, int(rental_id)),
                )
            else:
                self._conn.execute(
                    "UPDATE rentals SET status = ?, updated_at = ? WHERE id = ?",
                    (status, now, int(rental_id)),
                )
            self._conn.commit()
        return self.get_rental(rental_id)

    def mark_rental_reminder(self, rental_id: int, lead_minutes: int):
        with self._lock:
            row = self._conn.execute(
                "SELECT reminders_sent FROM rentals WHERE id = ?", (int(rental_id),)).fetchone()
            if row is None:
                return
            sent = {x for x in str(row["reminders_sent"] or "").split(",") if x.strip()}
            sent.add(str(int(lead_minutes)))
            self._conn.execute(
                "UPDATE rentals SET reminders_sent = ?, updated_at = ? WHERE id = ?",
                (",".join(sorted(sent, key=lambda v: int(v), reverse=True)), time.time(), int(rental_id)),
            )
            self._conn.commit()

    def reset_rental_reminders(self, rental_id: int):
        with self._lock:
            self._conn.execute(
                "UPDATE rentals SET reminders_sent = '', updated_at = ? WHERE id = ?",
                (time.time(), int(rental_id)),
            )
            self._conn.commit()

    # ---------- Журнал отзывов ----------
    def get_review_log(self, order_id: str) -> dict | None:
        order_id = str(order_id).strip().lstrip("#")
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM review_log WHERE order_id = ?", (order_id,)).fetchone()
        return dict(row) if row is not None else None

    def record_review_reply(self, order_id: str, stars, review_text: str = "",
                            now: float | None = None):
        order_id = str(order_id).strip().lstrip("#")
        now = time.time() if now is None else now
        with self._lock:
            self._conn.execute(
                "INSERT INTO review_log (order_id, replied_at, stars, review_text, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?)"
                " ON CONFLICT(order_id) DO UPDATE SET replied_at = excluded.replied_at,"
                " stars = excluded.stars, review_text = excluded.review_text, updated_at = excluded.updated_at",
                (order_id, now, stars, str(review_text or ""), now, now),
            )
            self._conn.commit()

    def record_review_bonus(self, order_id: str, stars=None, review_text: str = "",
                            now: float | None = None):
        order_id = str(order_id).strip().lstrip("#")
        now = time.time() if now is None else now
        with self._lock:
            self._conn.execute(
                "INSERT INTO review_log (order_id, bonus_given_at, stars, review_text, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?)"
                " ON CONFLICT(order_id) DO UPDATE SET bonus_given_at = excluded.bonus_given_at,"
                " stars = excluded.stars, review_text = excluded.review_text, updated_at = excluded.updated_at",
                (order_id, now, stars, str(review_text or ""), now, now),
            )
            self._conn.commit()

    # ---------- Состояние чатов (кулдаун автоответов) ----------
    def last_auto_reply_at(self, chat_id) -> float:
        with self._lock:
            row = self._conn.execute(
                "SELECT last_auto_reply_at FROM chat_state WHERE chat_id = ?", (str(chat_id),)
            ).fetchone()
        return float(row["last_auto_reply_at"]) if row else 0.0

    def mark_auto_reply(self, chat_id, timestamp: float | None = None):
        ts = time.time() if timestamp is None else timestamp
        with self._lock:
            self._conn.execute(
                "INSERT INTO chat_state (chat_id, last_auto_reply_at, updated_at) VALUES (?, ?, ?)"
                " ON CONFLICT(chat_id) DO UPDATE SET last_auto_reply_at = excluded.last_auto_reply_at,"
                " updated_at = excluded.updated_at",
                (str(chat_id), ts, time.time()),
            )
            self._conn.commit()

    def checkpoint(self):
        """Сбрасывает WAL в основной файл базы (нужно перед резервным копированием)."""
        try:
            with self._lock:
                self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except sqlite3.Error:
            pass

    def close(self):
        self.checkpoint()
        with self._lock:
            self._conn.close()
