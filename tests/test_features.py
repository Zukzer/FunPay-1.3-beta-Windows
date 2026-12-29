# -*- coding: utf-8 -*-
"""Тесты новых возможностей FunPay 1.4.2 beta."""
import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from datetime import datetime
from types import SimpleNamespace

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

from core import secrets as secrets_mod
from core.autostart import build_autostart_command
from core.paths import resolve_base_dir
from core.engine import (
    FunPayEngine, format_delivery, parse_auto_reply_rules, parse_time_hhmm,
    is_working_time, compute_raise_delay,
)
from core.importer import (
    parse_text_records, parse_csv_records, parse_csv_records_with_lot,
    read_text_file, export_csv, parse_xlsx_records,
)
from core.notifications import (
    TelegramNotifier, LolkaNotifier, MultiNotifier, LOLKA_MAX_TEXT,
    send_lolka_webhook, validate_lolka_webhook_url,
)
from core.version import APP_VERSION
from core.settings import Settings
from core.storage import (
    AccountStorage, STATUS_FREE, STATUS_RESERVED, STATUS_SOLD, STATUS_REFUNDED,
    ORDER_DELIVERED, ORDER_SOLD_OUT, ORDER_ERROR, ORDER_REFUNDED,
)


class FakeLog:
    def __init__(self):
        self.messages = []

    def info(self, message):
        self.messages.append(("info", message))

    def warn(self, message):
        self.messages.append(("warn", message))

    def error(self, message):
        self.messages.append(("error", message))

    def texts(self):
        return "\n".join(message for _, message in self.messages)


class FakeNotifier:
    def __init__(self):
        self.sent = []

    def enabled(self):
        return False

    def send(self, text, sync=False):
        self.sent.append(str(text))
        return True


class FakeAcc:
    def __init__(self, username="Seller"):
        self.username = username
        self.categories = {1: SimpleNamespace(id=1, name="Категория")}
        self.send_error = False
        self.raise_error = False
        self.sent = []
        self.raised = []
        self.chats = {"Buyer": SimpleNamespace(id=555)}
        self.lots = {}

    def send_message(self, chat_id, text=None, chat_name=None, **kwargs):
        if self.send_error:
            raise ConnectionError("нет сети")
        self.sent.append((chat_id, text, chat_name))
        return SimpleNamespace(id=1)

    def get_chat_by_name(self, name, make_request=False):
        return self.chats.get(name)

    def raise_lots(self, category_id, *args, **kwargs):
        if self.raise_error:
            raise RuntimeError("поднятие недоступно")
        self.raised.append(category_id)
        return True

    def get_lot_fields(self, lot_id):
        if lot_id not in self.lots:
            raise KeyError(lot_id)
        return SimpleNamespace(lot_id=lot_id, active=self.lots[lot_id])

    def save_lot(self, fields):
        self.lots[fields.lot_id] = bool(fields.active)


class SecretsTests(unittest.TestCase):
    def test_roundtrip_and_prefix(self):
        self.assertEqual(secrets_mod.protect(""), "")
        self.assertEqual(secrets_mod.unprotect(""), "")
        self.assertEqual(secrets_mod.unprotect("обычная строка"), "обычная строка")
        if secrets_mod.is_available():
            encrypted = secrets_mod.protect("секретное значение")
            self.assertTrue(encrypted.startswith(secrets_mod.PREFIX))
            self.assertNotIn("секретное значение", encrypted)
            self.assertEqual(secrets_mod.unprotect(encrypted), "секретное значение")
            self.assertEqual(secrets_mod.protect(encrypted), encrypted)
        else:
            self.assertEqual(secrets_mod.protect("x"), "x")

    def test_settings_encrypts_golden_key_at_rest(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "config.json")
            settings = Settings(path)
            lolka_url = "https://lolka.app/api/webhooks/1/lolka-webhook-secret"
            settings.update({
                "golden_key": "super-secret-key",
                "telegram_token": "bot-token-123",
                "lolka_webhook_url": lolka_url,
            })
            with open(path, "r", encoding="utf-8") as f:
                raw = f.read()
            if secrets_mod.is_available():
                self.assertNotIn("super-secret-key", raw)
                self.assertNotIn("bot-token-123", raw)
                self.assertNotIn("lolka-webhook-secret", raw)
                data = json.loads(raw)
                self.assertTrue(data["golden_key"].startswith(secrets_mod.PREFIX))
                self.assertTrue(data["lolka_webhook_url"].startswith(secrets_mod.PREFIX))
            loaded = Settings(path)
            self.assertEqual(loaded.get("golden_key"), "super-secret-key")
            self.assertEqual(loaded.get("telegram_token"), "bot-token-123")
            self.assertEqual(loaded.get("lolka_webhook_url"), lolka_url)

    def test_storage_encrypts_sensitive_fields_at_rest(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "accounts.db")
            storage = AccountStorage(db_path)
            acc_id = storage.add("1", "login", "pass-plain", "secret-plain", "note",
                                 email="mail@example.com", email_password="mail-pass-plain",
                                 backup_codes="codes-plain", region="RU")
            storage.close()
            if secrets_mod.is_available():
                conn = sqlite3.connect(db_path)
                try:
                    row = conn.execute(
                        "SELECT password, steam_guard, email_password, backup_codes"
                        " FROM accounts WHERE id = ?", (acc_id,)).fetchone()
                finally:
                    conn.close()
                for value in row:
                    self.assertTrue(value.startswith(secrets_mod.PREFIX), value)
                    self.assertNotIn("plain", value)
            storage2 = AccountStorage(db_path)
            try:
                item = storage2.all()[0]
                self.assertEqual(item["password"], "pass-plain")
                self.assertEqual(item["steam_guard"], "secret-plain")
                self.assertEqual(item["email_password"], "mail-pass-plain")
                self.assertEqual(item["backup_codes"], "codes-plain")
            finally:
                storage2.close()


class StorageFeatureTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "accounts.db")
        self.storage = AccountStorage(self.db)

    def tearDown(self):
        self.storage.close()
        self.tmp.cleanup()

    def test_extra_fields_and_stock_counts(self):
        acc_id = self.storage.add("100", "u1", "p1", email="e@x.ru", email_password="ep",
                                  backup_codes="codes", region="RU", note="n")
        item = self.storage.all()[0]
        self.assertEqual(item["email"], "e@x.ru")
        self.assertEqual(item["email_password"], "ep")
        self.assertEqual(item["backup_codes"], "codes")
        self.assertEqual(item["region"], "RU")
        self.assertEqual(len(self.storage.all("e@x.ru")), 1)
        self.assertEqual(self.storage.stock_counts()[0]["free"], 1)
        self.assertEqual(self.storage.stock_counts()[0]["total"], 1)
        self.storage.set_status(acc_id, STATUS_SOLD)
        self.assertEqual(self.storage.stock_counts()[0]["sold"], 1)
        self.assertEqual(self.storage.stock_counts()[0]["free"], 0)
        self.storage.set_status(acc_id, STATUS_REFUNDED)
        self.assertEqual(self.storage.stock_counts()[0]["refunded"], 1)
        self.assertEqual(self.storage.count_free("100"), 0)

    def test_add_many_unique_skips_duplicates(self):
        rows = [
            ("u1", "p1", "s1"),
            ("U1", "p2", ""),
            ("u2", "p2", "s2", "e@x.ru", "ep", "codes", "RU"),
            ("", "p3", ""),
        ]
        added, skipped = self.storage.add_many_unique("200", rows)
        self.assertEqual((added, skipped), (2, 2))
        items = {item["login"]: item for item in self.storage.all("200")}
        self.assertEqual(items["u2"]["email"], "e@x.ru")
        self.assertEqual(items["u2"]["region"], "RU")
        added2, skipped2 = self.storage.add_many_unique("200", [("u1", "newpass")])
        self.assertEqual((added2, skipped2), (0, 1))
        # тот же логин в другом лоте допустим
        added3, skipped3 = self.storage.add_many_unique("201", [("u1", "newpass")])
        self.assertEqual((added3, skipped3), (1, 0))

    def test_reserve_is_atomic(self):
        id1 = self.storage.add("100", "a1", "p1")
        id2 = self.storage.add("100", "a2", "p2")
        first = self.storage.reserve_free_for_order("лот 100", "100")
        second = self.storage.reserve_free_for_order("лот 100", "100")
        third = self.storage.reserve_free_for_order("лот 100", "100")
        self.assertEqual({first["login"], second["login"]}, {"a1", "a2"})
        self.assertIsNone(third)
        statuses = {item["id"]: item["status"] for item in self.storage.all()}
        self.assertEqual(statuses[id1], STATUS_RESERVED)
        self.assertEqual(statuses[id2], STATUS_RESERVED)

    def test_orders_stats_and_refund(self):
        account_id = self.storage.add("555", "u1", "p1")
        self.storage.set_status(account_id, STATUS_SOLD)
        now = time.time()
        self.storage.upsert_order(
            "A1", chat_id="777", buyer="Buyer", lot_key="555", description="лот 555",
            price=150.0, account_id=account_id, account_login="u1",
            status=ORDER_DELIVERED, created_at=now,
        )
        self.assertEqual(self.storage.get_order("#A1")["status"], ORDER_DELIVERED)
        stats = self.storage.stats(now)
        self.assertEqual(stats["today_count"], 1)
        self.assertEqual(stats["total_count"], 1)
        self.assertAlmostEqual(stats["today_revenue"], 150.0)
        self.assertEqual(stats["by_lot"][0]["lot_key"], "555")
        # повторный upsert не создаёт дубль
        self.storage.upsert_order("A1", status=ORDER_ERROR)
        self.assertEqual(len(self.storage.list_orders()), 1)
        self.storage.upsert_order("A1", status=ORDER_DELIVERED)
        updated = self.storage.mark_refund("A1")
        self.assertEqual(updated["status"], ORDER_REFUNDED)
        self.assertEqual(self.storage.all()[0]["status"], STATUS_REFUNDED)
        self.assertIsNone(self.storage.find_free_for_order("лот 555", "555"))
        self.assertEqual(self.storage.stats(now)["total_count"], 0)
        self.assertIsNone(self.storage.mark_refund("NOPE"))

    def test_followups_and_chat_state(self):
        now = time.time()
        self.storage.upsert_order("F1", chat_id="777", status=ORDER_DELIVERED,
                                  followup_due=now - 10, followup_sent=0)
        self.storage.upsert_order("F2", chat_id="777", status=ORDER_DELIVERED,
                                  followup_due=now + 3600, followup_sent=0)
        pending = self.storage.pending_followups(now)
        self.assertEqual([p["order_id"] for p in pending], ["F1"])
        self.storage.mark_followup_sent("F1")
        self.assertEqual(self.storage.pending_followups(now), [])
        self.assertEqual(self.storage.last_auto_reply_at("10"), 0.0)
        self.storage.mark_auto_reply("10", 1000.0)
        self.assertEqual(self.storage.last_auto_reply_at("10"), 1000.0)

    def test_delete_sold_and_return(self):
        id1 = self.storage.add("1", "u1", "p1")
        id2 = self.storage.add("1", "u2", "p2")
        self.storage.set_status(id1, STATUS_SOLD)
        self.assertEqual(self.storage.delete_sold(), 1)
        self.assertEqual([a["login"] for a in self.storage.all()], ["u2"])
        self.storage.set_status(id2, STATUS_REFUNDED)
        self.storage.set_status(id2, STATUS_FREE)
        self.assertEqual(self.storage.all()[0]["status"], STATUS_FREE)

    def test_migration_from_old_schema(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "old.db")
            conn = sqlite3.connect(db_path)
            conn.execute(
                "CREATE TABLE accounts (id INTEGER PRIMARY KEY AUTOINCREMENT, lot_key TEXT NOT NULL,"
                " login TEXT NOT NULL, password TEXT NOT NULL, steam_guard TEXT DEFAULT '',"
                " note TEXT DEFAULT '', status TEXT NOT NULL DEFAULT 'свободен', created_at REAL NOT NULL)"
            )
            conn.execute(
                "INSERT INTO accounts (lot_key, login, password, steam_guard, note, status, created_at)"
                " VALUES ('1', 'old', 'oldpass', '', '', 'свободен', 1)"
            )
            conn.commit()
            conn.close()
            storage = AccountStorage(db_path)
            try:
                item = storage.all()[0]
                self.assertEqual(item["login"], "old")
                self.assertEqual(item["password"], "oldpass")
                self.assertEqual(item["email"], "")
                self.assertEqual(storage.get_order("nope"), None)
                self.assertEqual(storage.stock_counts()[0]["free"], 1)
            finally:
                storage.close()


class ImporterFeatureTests(unittest.TestCase):
    def test_parse_text_records_full(self):
        text = (
            "login;password;steam_guard;email;email_password;backup_codes;region\n"
            "# комментарий\n"
            "u1;p1;s1;e1@x.ru;ep1;codes1;RU\n"
            "u2;p2\n"
        )
        rows = parse_text_records(text)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0], ("u1", "p1", "s1", "e1@x.ru", "ep1", "codes1", "RU"))
        self.assertEqual(rows[1], ("u2", "p2", "", "", "", "", ""))

    def test_parse_csv_records_with_headers_and_lot_key(self):
        text = (
            "lot_key,email,password,login,steam_guard\n"
            "L-1,mail@x.ru,p1,u1,s1\n"
            "L-1,,p2,u2,\n"
        )
        records, lot = parse_csv_records_with_lot(text)
        self.assertEqual(lot, "L-1")
        self.assertEqual(records[0], ("u1", "p1", "s1", "mail@x.ru", "", "", ""))
        self.assertEqual(records[1], ("u2", "p2", "", "", "", "", ""))
        self.assertEqual(len(parse_csv_records(text)), 2)

    def test_read_cp1251_and_export_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "accounts.txt")
            with open(path, "wb") as f:
                f.write("u1;p1;секрет\n".encode("cp1251"))
            self.assertIn("секрет", read_text_file(path))
        items = [{
            "lot_key": "L-9", "login": "u1", "password": "p1", "steam_guard": "s1",
            "email": "e@x.ru", "email_password": "ep", "backup_codes": "codes",
            "region": "RU", "note": "n", "status": STATUS_FREE,
        }]
        text = export_csv(items)
        records, lot = parse_csv_records_with_lot(text)
        self.assertEqual(lot, "L-9")
        self.assertEqual(records[0], ("u1", "p1", "s1", "e@x.ru", "ep", "codes", "RU"))

    def test_xlsx_if_available(self):
        try:
            import openpyxl  # noqa: F401
        except Exception:  # noqa: BLE001
            self.skipTest("openpyxl не установлен")
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "sheet.xlsx")
            workbook = openpyxl.Workbook()
            sheet = workbook.active
            sheet.append(["lot_key", "login", "password", "email"])
            sheet.append(["X-1", "xlogin", "xpass", "x@x.ru"])
            workbook.save(path)
            records, lot = parse_xlsx_records(path)
            self.assertEqual(lot, "X-1")
            self.assertEqual(records[0][:4], ("xlogin", "xpass", "", "x@x.ru"))


class HelperTests(unittest.TestCase):
    def test_rules_and_work_hours(self):
        rules = parse_auto_reply_rules("не заходит, пароль | Ответ 1\n# комментарий\nгарантия | Ответ 2\nплохая строка")
        self.assertEqual(rules, [(("не заходит", "пароль"), "Ответ 1"), (("гарантия",), "Ответ 2")])
        self.assertEqual(parse_time_hhmm("09:05"), (9, 5))
        self.assertIsNone(parse_time_hhmm("25:00"))
        self.assertTrue(is_working_time(datetime(2026, 1, 1, 12, 0), "09:00", "18:00"))
        self.assertFalse(is_working_time(datetime(2026, 1, 1, 20, 0), "09:00", "18:00"))
        # ночной интервал
        self.assertTrue(is_working_time(datetime(2026, 1, 1, 23, 0), "22:00", "08:00"))
        self.assertTrue(is_working_time(datetime(2026, 1, 1, 7, 0), "22:00", "08:00"))
        self.assertFalse(is_working_time(datetime(2026, 1, 1, 12, 0), "22:00", "08:00"))
        # некорректное время — считаем рабочим
        self.assertTrue(is_working_time(datetime(2026, 1, 1, 12, 0), "bad", "18:00"))

    def test_compute_raise_delay_jitter(self):
        class FixedRng:
            def uniform(self, low, high):
                self.bounds = (low, high)
                return 30.0

        rng = FixedRng()
        self.assertEqual(compute_raise_delay(60, 60, rng), 3630.0)
        self.assertEqual(rng.bounds, (-60, 60))
        self.assertEqual(compute_raise_delay(None, None), 3600.0)
        self.assertEqual(compute_raise_delay(1, 0), 60.0)

    def test_format_delivery_extra_and_unknown(self):
        out = format_delivery(
            "L:{login} P:{password} G:{steam_guard} E:{email} EP:{email_password}"
            " B:{backup_codes} R:{region} {unknown}",
            "u", "p", "ABCDE", email="e@x.ru", email_password="ep",
            backup_codes="codes", region="RU",
        )
        self.assertEqual(out, "L:u P:p G:ABCDE E:e@x.ru EP:ep B:codes R:RU {unknown}")

    def test_autostart_command(self):
        command = build_autostart_command("C:/funpay-bot/app.py", "C:/Python312/python.exe")
        self.assertTrue(command.startswith('"'))
        self.assertIn("app.py", command)
        exe_command = build_autostart_command("C:/funpay-bot/FunPay.exe", "C:/Python312/python.exe")
        self.assertEqual(exe_command, '"C:\\funpay-bot\\FunPay.exe"')

    def test_resolve_base_dir_for_source_and_frozen(self):
        with tempfile.TemporaryDirectory() as tmp:
            source_dir = os.path.join(tmp, "source")
            exe_dir = os.path.join(tmp, "release")
            os.makedirs(source_dir)
            os.makedirs(exe_dir)
            app_file = os.path.join(source_dir, "app.py")
            exe_file = os.path.join(exe_dir, "FunPay.exe")
            self.assertEqual(resolve_base_dir(False, exe_file, app_file), source_dir)
            self.assertEqual(resolve_base_dir(True, exe_file, app_file), exe_dir)


class TelegramTests(unittest.TestCase):
    def test_transport_send_and_commands(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = Settings(os.path.join(tmp, "config.json"))
            log = FakeLog()
            settings.data["telegram_enabled"] = True
            settings.data["telegram_token"] = "token"
            settings.data["telegram_chat_id"] = "42"
            sent = []
            notifier = TelegramNotifier(settings, log, transport=lambda chat, text: sent.append((chat, text)))
            self.assertTrue(notifier.enabled())
            self.assertTrue(notifier.send("Привет"))
            self.assertEqual(sent, [("42", "Привет")])

            class PollNotifier(TelegramNotifier):
                def __init__(self, s, l):
                    super().__init__(s, l)
                    self.calls = 0
                    self.replies = []

                def _request(self, method, payload):
                    if method == "getUpdates":
                        self.calls += 1
                        if self.calls == 1:
                            return {"ok": True, "result": [
                                {"update_id": 5, "message": {"chat": {"id": 42}, "text": "/status"}},
                                {"update_id": 6, "message": {"chat": {"id": 99}, "text": "/status"}},
                            ]}
                        return {"ok": True, "result": []}
                    if method == "sendMessage":
                        self.replies.append((payload["chat_id"], payload["text"]))
                        return {"ok": True}
                    return {"ok": False}

            poll_notifier = PollNotifier(settings, log)
            poll_notifier.poll_commands(lambda text: "Ответ на " + text)
            self.assertEqual(poll_notifier.replies, [("42", "Ответ на /status")])
            self.assertEqual(poll_notifier._offset, 7)


class LolkaTests(unittest.TestCase):
    URL = "https://lolka.app/api/webhooks/123/secret-token"

    class FakeResponse:
        def __init__(self, status=204):
            self.status = status

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return b""

    class FakeOpener:
        def __init__(self, status=204):
            self.status = status
            self.request = None
            self.timeout = None

        def __call__(self, request, timeout=None):
            self.request = request
            self.timeout = timeout
            return LolkaTests.FakeResponse(self.status)

    def test_validate_webhook_url(self):
        self.assertEqual(validate_lolka_webhook_url(self.URL), (True, ""))
        valid, error = validate_lolka_webhook_url("")
        self.assertFalse(valid)
        self.assertIn("Укажите URL", error)
        for bad in ("http://lolka.app/api/webhooks/1/token", "lolka.app/api/webhooks/1/token",
                    "https://", "https://lolka.app/api/webhooks/1/token with space"):
            valid, error = validate_lolka_webhook_url(bad)
            self.assertFalse(valid, bad)
            self.assertTrue(error)

    def test_send_webhook_payload_truncation_and_errors(self):
        opener = self.FakeOpener(204)
        long_text = "я" * (LOLKA_MAX_TEXT + 50)
        ok, error = send_lolka_webhook(self.URL, long_text, opener=opener)
        self.assertTrue(ok)
        self.assertEqual(error, "")
        request = opener.request
        self.assertEqual(request.full_url, self.URL)
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(request.get_header("Content-type"), "application/json")
        self.assertEqual(request.get_header("User-agent"), f"FunPayBot/{APP_VERSION}")
        payload = json.loads(request.data.decode("utf-8"))
        self.assertEqual(payload["content"], long_text[:LOLKA_MAX_TEXT])
        self.assertEqual(len(payload["content"]), LOLKA_MAX_TEXT)
        self.assertEqual(opener.timeout, 8.0)

        ok, error = send_lolka_webhook(self.URL, "привет", opener=self.FakeOpener(500))
        self.assertFalse(ok)
        self.assertEqual(error, "HTTP 500")

        class HttpError(Exception):
            def __init__(self, code):
                super().__init__(f"HTTP {code}")
                self.code = code

        class NetError(Exception):
            def __init__(self, reason):
                super().__init__(reason)
                self.reason = reason

        def http_fail(request, timeout=None):
            raise HttpError(403)

        def net_fail(request, timeout=None):
            raise NetError("connection refused")

        ok, error = send_lolka_webhook(self.URL, "привет", opener=http_fail)
        self.assertFalse(ok)
        self.assertEqual(error, "HTTP 403")
        ok, error = send_lolka_webhook(self.URL, "привет", opener=net_fail)
        self.assertFalse(ok)
        self.assertIn("connection refused", error)
        ok, error = send_lolka_webhook(self.URL, "", opener=opener)
        self.assertFalse(ok)
        self.assertEqual(error, "пустое сообщение")
        ok, error = send_lolka_webhook("http://lolka.app/hook", "привет", opener=opener)
        self.assertFalse(ok)
        self.assertIn("https://", error)

    def test_notifier_enabled_and_transport(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = Settings(os.path.join(tmp, "config.json"))
            log = FakeLog()
            settings.data.update({"lolka_enabled": True, "lolka_webhook_url": self.URL})
            sent = []
            notifier = LolkaNotifier(settings, log, transport=lambda url, text: sent.append((url, text)))
            self.assertTrue(notifier.enabled())
            self.assertTrue(notifier.send("Привет из Lolka"))
            self.assertEqual(sent, [(self.URL, "Привет из Lolka")])
            self.assertFalse(notifier.send(""))
            settings.data["lolka_enabled"] = False
            self.assertFalse(notifier.enabled())
            self.assertFalse(notifier.send("выключено"))
            settings.data["lolka_enabled"] = True
            settings.data["lolka_webhook_url"] = "http://lolka.app/hook"
            self.assertFalse(notifier.enabled())
            self.assertFalse(notifier.send("неверный URL"))
            self.assertEqual(len(sent), 1)

            settings.data["lolka_webhook_url"] = self.URL

            def broken_transport(url, text):
                raise RuntimeError("нет связи")

            broken = LolkaNotifier(settings, log, transport=broken_transport)
            self.assertFalse(broken.send("секретный текст"))
            self.assertIn("Lolka: ошибка отправки (RuntimeError)", log.texts())
            self.assertNotIn("секретный текст", log.texts())
            self.assertNotIn("secret-token", log.texts())

    def test_notifier_http_error_hides_webhook_secret(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = Settings(os.path.join(tmp, "config.json"))
            log = FakeLog()
            settings.data.update({"lolka_enabled": True, "lolka_webhook_url": self.URL})

            class HttpError(Exception):
                code = 429

            def fail(request, timeout=None):
                raise HttpError("too many requests")

            notifier = LolkaNotifier(settings, log, opener=fail)
            self.assertFalse(notifier.send("Текст уведомления", sync=True))
            texts = log.texts()
            self.assertIn("HTTP 429", texts)
            self.assertNotIn("secret-token", texts)
            self.assertNotIn(self.URL, texts)
            self.assertNotIn("Текст уведомления", texts)

    def test_multi_notifier_continues_on_error(self):
        class Broken:
            def send(self, text, sync=False):
                raise RuntimeError("сбой канала")

        class Good:
            def __init__(self):
                self.sent = []

            def send(self, text, sync=False):
                self.sent.append(text)
                return True

        good = Good()
        multi = MultiNotifier(Broken(), good)
        self.assertTrue(multi.send("Важное событие"))
        self.assertEqual(good.sent, ["Важное событие"])
        self.assertFalse(MultiNotifier(Broken()).send("никому"))

class EngineFeatureTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.settings = Settings(os.path.join(self.tmp.name, "config.json"))
        self.storage = AccountStorage(os.path.join(self.tmp.name, "accounts.db"))
        self.log = FakeLog()
        self.notifier = FakeNotifier()
        self.acc = FakeAcc()
        self.engine = FunPayEngine(self.settings, self.storage, self.log,
                                   api_factory=lambda token: self.acc, notifier=self.notifier)

    def tearDown(self):
        self.engine.stop()
        self.storage.close()
        self.tmp.cleanup()

    def _order(self, order_id="A1", description="", lot_id=None, chat_id=777,
               buyer="Buyer", price=100.0):
        return SimpleNamespace(id=order_id, description=description, lot_id=lot_id,
                               chat_id=chat_id, buyer_username=buyer,
                               subcategory_name="", price=price)

    def _msg(self, text="Привет", author="Buyer", chat_id=777, by_bot=False,
             msg_type=None, msg_id=1):
        return SimpleNamespace(text=text, author=author, chat_id=chat_id,
                               by_bot=by_bot, type=msg_type, id=msg_id)

    def test_engine_notify_sends_to_both_channels(self):
        self.engine._notify("Событие 1")
        self.assertEqual(self.notifier.sent, ["Событие 1"])

        lolka_sent = []

        class LolkaRecorder:
            def send(self, text, sync=False):
                lolka_sent.append(text)
                return True

        class Broken:
            def send(self, text, sync=False):
                raise RuntimeError("Telegram недоступен")

        self.engine.notifier = Broken()
        self.engine.lolka_notifier = LolkaRecorder()
        self.engine._notify("Событие 2")
        self.assertEqual(lolka_sent, ["Событие 2"])
        self.assertIn("Ошибка уведомления Telegram: RuntimeError", self.log.texts())

    # ---------- Заказы ----------
    def test_duplicate_order_is_skipped(self):
        self.storage.add("100", "u1", "p1")
        self.storage.add("100", "u2", "p2")
        order = self._order(order_id="A1", description="лот 100")
        self.engine._handle_new_order(self.acc, order)
        self.engine._handle_new_order(self.acc, order)
        self.assertEqual(len(self.acc.sent), 1)
        statuses = sorted(a["status"] for a in self.storage.all())
        self.assertEqual(statuses, sorted([STATUS_FREE, STATUS_SOLD]))
        self.assertIn("повторное событие пропущено", self.log.texts())
        self.assertEqual(self.storage.get_order("A1")["status"], ORDER_DELIVERED)

    def test_failed_delivery_can_be_retried(self):
        self.storage.add("100", "u1", "p1")
        self.acc.send_error = True
        order = self._order(order_id="A2", description="лот 100")
        self.engine._handle_new_order(self.acc, order)
        self.assertEqual(self.storage.all()[0]["status"], STATUS_FREE)
        self.assertEqual(self.storage.get_order("A2")["status"], ORDER_ERROR)
        self.acc.send_error = False
        self.engine._handle_new_order(self.acc, order)
        self.assertEqual(len(self.acc.sent), 1)
        self.assertEqual(self.storage.all()[0]["status"], STATUS_SOLD)
        self.assertEqual(self.storage.get_order("A2")["status"], ORDER_DELIVERED)

    def test_sold_out_order_recorded_and_notified(self):
        self.settings.data["sold_out_text"] = "Нет товара"
        self.engine._handle_new_order(self.acc, self._order(order_id="A3", description="лот 999"))
        self.assertEqual(self.acc.sent[0][1], "Нет товара")
        self.assertEqual(self.storage.get_order("A3")["status"], ORDER_SOLD_OUT)
        self.assertTrue(any("нет свободного аккаунта" in text for text in self.notifier.sent))

    def test_refund_event_and_system_message(self):
        self.storage.add("100", "u1", "p1")
        self.engine._handle_new_order(self.acc, self._order(order_id="A4", description="лот 100"))
        self.assertEqual(self.storage.all()[0]["status"], STATUS_SOLD)
        event = SimpleNamespace(
            type=SimpleNamespace(name="ORDER_STATUS_CHANGED"),
            order=SimpleNamespace(id="A4", status=SimpleNamespace(name="REFUNDED")),
        )
        self.engine._handle_event(self.acc, event)
        self.assertEqual(self.storage.get_order("A4")["status"], ORDER_REFUNDED)
        self.assertEqual(self.storage.all()[0]["status"], STATUS_REFUNDED)
        refund_notices = [t for t in self.notifier.sent if "Возврат по заказу" in t]
        self.assertEqual(len(refund_notices), 1)
        # повторное событие не дублирует уведомление
        self.engine._handle_event(self.acc, event)
        self.assertEqual(len([t for t in self.notifier.sent if "Возврат по заказу" in t]), 1)

        # возврат системным сообщением
        self.storage.add("101", "u2", "p2")
        self.engine._handle_new_order(self.acc, self._order(order_id="A5", description="лот 101"))
        self.settings.data["auto_reply"] = True
        sent_before = len(self.acc.sent)
        refund_msg = self._msg(text="Возврат по заказу #A5", author="FunPay", chat_id=5,
                               msg_type=SimpleNamespace(name="REFUND"))
        self.engine._handle_new_message(self.acc, refund_msg)
        self.assertEqual(len(self.acc.sent), sent_before)  # автоответ на системное не уходит
        self.assertEqual(self.storage.get_order("A5")["status"], ORDER_REFUNDED)

    def test_extra_placeholders_and_low_stock_alerts(self):
        self.settings.data["low_stock_threshold"] = 1
        self.settings.data["delivery_template"] = (
            "L:{login} P:{password} M:{email} MP:{email_password} B:{backup_codes} R:{region}")
        self.storage.add("77", "u1", "p1", email="e@x.ru", email_password="ep",
                         backup_codes="codes", region="RU")
        self.storage.add("77", "u2", "p2")
        self.engine._handle_new_order(self.acc, self._order(order_id="S1", description="лот 77"))
        self.assertEqual(self.acc.sent[0][1], "L:u1 P:p1 M:e@x.ru MP:ep B:codes R:RU")
        self.assertTrue(any("Мало товара" in t for t in self.notifier.sent))
        self.engine._handle_new_order(self.acc, self._order(order_id="S2", description="лот 77"))
        self.assertTrue(any("Товар закончился" in t for t in self.notifier.sent))
        count = len([t for t in self.notifier.sent if "Товар закончился" in t])
        self.engine._check_stock_after_sale("77")
        self.assertEqual(len([t for t in self.notifier.sent if "Товар закончился" in t]), count)

    # ---------- Автоответы ----------
    def test_auto_reply_rules_and_persistent_cooldown(self):
        self.settings.data.update({
            "auto_reply": True,
            "auto_reply_text": "Общий ответ",
            "auto_reply_rules": "не заходит, пароль | Напишите нам\nгарантия | Гарантия 24 часа",
        })
        self.engine._handle_new_message(self.acc, self._msg(text="Не заходит, помогите", chat_id=10))
        self.engine._handle_new_message(self.acc, self._msg(text="а гарантия?", chat_id=11))
        self.engine._handle_new_message(self.acc, self._msg(text="привет", chat_id=12))
        self.engine._handle_new_message(self.acc, self._msg(text="пароль", chat_id=10))
        self.assertEqual([t for _, t, _ in self.acc.sent],
                         ["Напишите нам", "Гарантия 24 часа", "Общий ответ"])
        # новый движок с той же базой помнит кулдаун
        engine2 = FunPayEngine(self.settings, self.storage, self.log,
                               api_factory=lambda token: self.acc, notifier=self.notifier)
        engine2._handle_new_message(self.acc, self._msg(text="пароль", chat_id=10))
        self.assertEqual(len(self.acc.sent), 3)
        engine2._handle_new_message(self.acc, self._msg(text="пароль", chat_id=13))
        self.assertEqual(len(self.acc.sent), 4)
        self.assertEqual(self.acc.sent[-1][1], "Напишите нам")

    def test_auto_reply_delay_and_manual_answer_cancels(self):
        self.settings.data.update({
            "auto_reply": True, "auto_reply_text": "Ответ", "auto_reply_delay": 30,
        })
        self.engine._handle_new_message(self.acc, self._msg(chat_id=20), now=1000)
        self.assertEqual(self.acc.sent, [])
        self.engine._process_pending_replies(self.acc, now=1029)
        self.assertEqual(self.acc.sent, [])
        self.engine._process_pending_replies(self.acc, now=1031)
        self.assertEqual(len(self.acc.sent), 1)
        self.assertEqual(self.acc.sent[0][1], "Ответ")

        self.engine._handle_new_message(self.acc, self._msg(chat_id=21), now=2000)
        self.engine._handle_new_message(
            self.acc, self._msg(text="отвечаю сам", author="Seller", chat_id=21), now=2005)
        self.engine._process_pending_replies(self.acc, now=4000)
        self.assertEqual(len(self.acc.sent), 1)
        # после ручного ответа кулдаун не даёт боту писать сразу же
        self.engine._handle_new_message(self.acc, self._msg(chat_id=21), now=2010)
        self.assertEqual(len(self.acc.sent), 1)

    def test_auto_reply_work_hours_and_system_messages(self):
        self.settings.data.update({
            "auto_reply": True, "auto_reply_text": "Днём", "night_reply_text": "Ночью",
            "work_hours_enabled": True, "work_hours_start": "09:00", "work_hours_end": "18:00",
        })
        day = datetime(2026, 12, 28, 12, 0).timestamp()
        night = datetime(2026, 12, 28, 23, 0).timestamp()
        self.engine._handle_new_message(self.acc, self._msg(chat_id=30), now=day)
        self.engine._handle_new_message(self.acc, self._msg(chat_id=31), now=night)
        self.assertEqual([t for _, t, _ in self.acc.sent], ["Днём", "Ночью"])
        self.settings.data["night_reply_text"] = ""
        self.engine._handle_new_message(self.acc, self._msg(chat_id=32), now=night)
        self.assertEqual(len(self.acc.sent), 2)
        system_msg = self._msg(text="Покупатель оплатил заказ", chat_id=33,
                               msg_type=SimpleNamespace(name="ORDER_PURCHASED"))
        self.engine._handle_new_message(self.acc, system_msg, now=day)
        self.assertEqual(len(self.acc.sent), 2)

    # ---------- Сообщение после выдачи ----------
    def test_followup_after_delivery_with_delay(self):
        self.storage.add("88", "u1", "p1")
        self.storage.add("88", "u2", "p2")
        self.settings.data.update({
            "post_delivery_text": "Смените пароль, {buyer}! Заказ {order_id}, лот {lot_key}",
            "post_delivery_delay_minutes": 1,
        })
        self.settings.data["delivery_template"] = "L:{login} P:{password}"
        self.engine._handle_new_order(self.acc, self._order(order_id="F1", description="лот 88"))
        order = self.storage.get_order("F1")
        self.assertIsNotNone(order["followup_due"])
        start = order["followup_due"]
        self.engine._process_followups(self.acc, now=start - 30)
        self.assertEqual(len(self.acc.sent), 1)
        self.engine._process_followups(self.acc, now=start + 1)
        self.assertEqual(len(self.acc.sent), 2)
        chat_id, text, _ = self.acc.sent[1]
        self.assertEqual(chat_id, 777)
        self.assertEqual(text, "Смените пароль, Buyer! Заказ F1, лот 88")
        self.assertEqual(self.storage.get_order("F1")["followup_sent"], 1)
        self.engine._process_followups(self.acc, now=start + 100)
        self.assertEqual(len(self.acc.sent), 2)

    # ---------- Автоимпорт ----------
    def test_auto_import_txt_csv_and_errors(self):
        folder = os.path.join(self.tmp.name, "import")
        os.makedirs(folder)
        self.settings.data["auto_import_enabled"] = True
        with open(os.path.join(folder, "777.txt"), "w", encoding="cp1251") as f:
            f.write("u1;p1;секрет\nu2;p2;s2;mail@example.com;mp;codes;RU\n")
        self.engine._auto_import_step(force=True)
        items = {a["login"]: a for a in self.storage.all("777")}
        self.assertEqual(set(items), {"u1", "u2"})
        self.assertEqual(items["u2"]["email"], "mail@example.com")
        self.assertEqual(items["u2"]["region"], "RU")
        self.assertTrue(os.path.isfile(os.path.join(folder, "processed", "777.txt")))
        self.assertFalse(os.path.exists(os.path.join(folder, "777.txt")))
        self.assertTrue(any("Автоимпорт" in t for t in self.notifier.sent))

        with open(os.path.join(folder, "777.txt"), "w", encoding="utf-8") as f:
            f.write("u1;newpass\nu3;p3\n")
        with open(os.path.join(folder, "bad.txt"), "w", encoding="utf-8") as f:
            f.write("мусор без разделителя")
        self.engine._auto_import_step(force=True)
        logins = sorted(a["login"] for a in self.storage.all("777"))
        self.assertEqual(logins, ["u1", "u2", "u3"])
        self.assertEqual(self.storage.all("777")[0]["password"], "p1")  # дубль не перезаписал пароль
        self.assertTrue(os.path.isfile(os.path.join(folder, "error", "bad.txt")))
        self.assertIn("Автоимпорт: ошибка", self.log.texts())

        csv_path = os.path.join(folder, "batch.csv")
        with open(csv_path, "w", encoding="utf-8") as f:
            f.write("lot_key,login,password,email\nL-77,csvlogin,csvpass,csv@example.com\n")
        self.engine._auto_import_step(force=True)
        csv_items = self.storage.all("L-77")
        self.assertEqual(len(csv_items), 1)
        self.assertEqual(csv_items[0]["login"], "csvlogin")
        self.assertEqual(csv_items[0]["email"], "csv@example.com")

    def test_auto_import_xlsx_if_available(self):
        try:
            import openpyxl
        except Exception:  # noqa: BLE001
            self.skipTest("openpyxl не установлен")
        folder = os.path.join(self.tmp.name, "import")
        os.makedirs(folder)
        self.settings.data["auto_import_enabled"] = True
        path = os.path.join(folder, "batch.xlsx")
        workbook = openpyxl.Workbook()
        sheet = workbook.active
        sheet.append(["lot_key", "login", "password"])
        sheet.append(["X-1", "xlogin", "xpass"])
        workbook.save(path)
        self.engine._auto_import_step(force=True)
        items = self.storage.all("X-1")
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["login"], "xlogin")

    # ---------- Поднятие лотов ----------
    def test_raise_categories_filter_and_retry(self):
        self.acc.categories = [SimpleNamespace(id=1, name="Игры"),
                               SimpleNamespace(id=2, name="Софт")]
        self.settings.data["raise_categories"] = "2"
        self.assertTrue(self.engine.raise_all_lots(self.acc))
        self.assertEqual(self.acc.raised, [2])
        self.acc.raised = []
        self.settings.data["raise_categories"] = "игры"
        self.assertTrue(self.engine.raise_all_lots(self.acc))
        self.assertEqual(self.acc.raised, [1])
        self.settings.data["raise_categories"] = "999"
        self.assertFalse(self.engine.raise_all_lots(self.acc))
        self.assertIn("категории из настройки не найдены", self.log.texts())

        self.settings.data["auto_raise"] = True
        self.settings.data["raise_interval_minutes"] = 60
        self.settings.data["raise_jitter_seconds"] = 0
        self.settings.data["raise_categories"] = ""
        self.acc.raise_error = True
        self.engine._next_raise_at = 0.0
        now = time.time()
        self.engine._try_raise(self.acc)
        self.assertGreater(self.engine._next_raise_at, now)
        self.assertLessEqual(self.engine._next_raise_at, now + 61)
        self.acc.raise_error = False
        self.engine._next_raise_at = 0.0
        self.engine._try_raise(self.acc)
        self.assertAlmostEqual(self.engine._next_raise_at, time.time() + 3600, delta=5)

    # ---------- Автопереключатель лотов ----------
    def test_sync_lots_hides_and_restores(self):
        self.settings.data["auto_toggle_lots"] = True
        self.acc.lots = {12345: True, 54321: False}
        sold_id = self.storage.add("12345", "u1", "p1")
        self.storage.set_status(sold_id, STATUS_SOLD)
        self.storage.add("54321", "u2", "p2")  # свободен, но лот выключен вручную
        self.engine._sync_lots(self.acc, force=True)
        self.assertFalse(self.acc.lots[12345])
        self.assertFalse(self.acc.lots[54321])
        self.assertIn("12345", self.settings.get("hidden_lots"))
        self.assertNotIn("54321", self.settings.get("hidden_lots"))
        self.assertTrue(any("скрыт" in t for t in self.notifier.sent))
        self.storage.add("12345", "u3", "p3")
        self.engine._sync_lots(self.acc, force=True)
        self.assertTrue(self.acc.lots[12345])
        self.assertNotIn("12345", self.settings.get("hidden_lots"))
        self.assertTrue(any("включён" in t for t in self.notifier.sent))

    # ---------- Telegram и сводка ----------
    def test_telegram_commands(self):
        self.storage.add("55", "u1", "p1")
        now = time.time()
        self.storage.upsert_order("T1", status=ORDER_DELIVERED, price=500.0,
                                  lot_key="55", created_at=now)
        self.assertIn("/stock", self.engine._handle_telegram_command("/help"))
        status_text = self.engine._handle_telegram_command("/status")
        self.assertIn("FunPay 1.4.2 beta", status_text)
        self.assertIn("свободных аккаунтов: 1", status_text)
        stock_text = self.engine._handle_telegram_command("/stock")
        self.assertIn("55: свободно 1", stock_text)
        sales_text = self.engine._handle_telegram_command("/sales")
        self.assertIn("Сегодня: продаж 1, сумма 500", sales_text)
        self.assertIn("Неизвестная команда", self.engine._handle_telegram_command("/nope"))

    def test_daily_summary_once_per_day(self):
        moment = datetime(2026, 12, 28, 12, 0).timestamp()
        self.storage.upsert_order("D1", status=ORDER_DELIVERED, price=250.0, created_at=moment)
        self.settings.data.update({
            "daily_summary_enabled": True, "daily_summary_hour": 10, "last_summary_date": "",
        })
        self.settings.save()
        self.engine._maybe_daily_summary(now=moment, force=True)
        summaries = [t for t in self.notifier.sent if "Сводка за" in t]
        self.assertEqual(len(summaries), 1)
        self.assertIn("2026-12-28", summaries[0])
        self.assertEqual(self.settings.get("last_summary_date"), "2026-12-28")
        self.engine._maybe_daily_summary(now=moment + 60, force=True)
        self.assertEqual(len([t for t in self.notifier.sent if "Сводка за" in t]), 1)
        # до наступления часа сводки не отправляем
        self.settings.data.update({"daily_summary_hour": 23, "last_summary_date": ""})
        self.engine._maybe_daily_summary(now=moment, force=True)
        self.assertEqual(len([t for t in self.notifier.sent if "Сводка за" in t]), 1)


if __name__ == "__main__":
    unittest.main()
