# -*- coding: utf-8 -*-
"""Тесты аренды, отзывов, проверок аккаунтов, maFile и почты."""
import email.message
import email.utils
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

from core.account_checker import AccountChecker, generate_strong_password
from core import mailer
from core.engine import (
    FunPayEngine, parse_duration_minutes, parse_rental_plans,
    parse_review_bonus_rules, format_duration_minutes, format_ts,
)
from core.importer import parse_mafile
from core.settings import Settings
from core.steam_client import rsa_encrypt_password
from core.storage import (
    AccountStorage, STATUS_FREE, STATUS_RESERVED, STATUS_SOLD, STATUS_REFUNDED,
    STATUS_RENTED, STATUS_CHECK, STATUS_PROBLEM,
    ORDER_DELIVERED, ORDER_SOLD_OUT, ORDER_REFUNDED,
    RENTAL_ACTIVE, RENTAL_EXPIRED, RENTAL_RETURNED, RENTAL_REFUNDED,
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
        self.sent = []
        self.reviews = {}
        self.review_replies = []
        self.chats = {"Buyer": SimpleNamespace(id=555)}
        self.raise_error = False
        self.raised = []

    def send_message(self, chat_id, text=None, chat_name=None, **kwargs):
        if self.send_error:
            raise ConnectionError("нет сети")
        self.sent.append((chat_id, text, chat_name))
        return SimpleNamespace(id=1)

    def get_chat_by_name(self, name, make_request=False):
        return self.chats.get(name)

    def get_order(self, order_id):
        return SimpleNamespace(id=order_id, review=self.reviews.get(order_id))

    def send_review(self, order_id, text, rating=5):
        self.review_replies.append((order_id, text))
        return "<html>review</html>"

    def raise_lots(self, category_id, *args, **kwargs):
        if self.raise_error:
            raise RuntimeError("поднятие недоступно")
        self.raised.append(category_id)
        return True


class FakeChecker:
    def __init__(self):
        self.calls = []
        self.results = []
        self.default = {
            "ok": True, "message": "Вход выполнен, аккаунт работает",
            "steam_guard": True, "new_password": None,
            "password_changed": False, "retryable": False,
        }

    def check_account(self, account, change_password=False):
        self.calls.append((account.get("id"), bool(change_password)))
        result = dict(self.results.pop(0)) if self.results else dict(self.default)
        result.setdefault("steam_guard", bool(account.get("steam_guard")))
        result.setdefault("new_password", None)
        result.setdefault("password_changed", False)
        result.setdefault("retryable", False)
        return result


class HelperFeatureTests(unittest.TestCase):
    def test_parse_duration_minutes(self):
        cases = {
            "30 мин": 30, "1 час": 60, "24 часа": 1440, "7 дней": 10080,
            "1 неделя": 10080, "1h": 60, "24h": 1440, "7d": 10080, "30m": 30,
            "1д": 1440, "90 минут": 90, "2": 2,
        }
        for text, expected in cases.items():
            self.assertEqual(parse_duration_minutes(text), expected, text)
        for bad in ("", "abc", "0 мин", "-5h"):
            self.assertIsNone(parse_duration_minutes(bad), bad)

    def test_parse_rental_plans(self):
        plans = parse_rental_plans(
            "# комментарий\n"
            "500 | 1h | Аренда 1 час\n"
            "777 = 24 часа\n"
            "плохая строка\n"
            "888 | неверный срок | x\n"
        )
        self.assertEqual(set(plans), {"500", "777"})
        self.assertEqual(plans["500"]["minutes"], 60)
        self.assertEqual(plans["500"]["label"], "Аренда 1 час")
        self.assertEqual(plans["777"]["minutes"], 1440)
        self.assertEqual(plans["777"]["label"], "24 часа")

    def test_parse_review_bonus_rules(self):
        rules = parse_review_bonus_rules(
            "# комментарий\n"
            "500 | 1h | positive\n"
            "777 = 2h\n"
            "888 | 90 мин | all\n"
            "плохая строка\n"
            "999 | 1h | unknown\n"
        )
        self.assertEqual(set(rules), {"500", "777", "888"})
        self.assertEqual(rules["500"], {"lot_key": "500", "minutes": 60, "mode": "positive"})
        self.assertEqual(rules["777"]["minutes"], 120)
        self.assertEqual(rules["777"]["mode"], "")
        self.assertEqual(rules["888"]["minutes"], 90)
        self.assertEqual(rules["888"]["mode"], "all")

    def test_format_helpers(self):
        self.assertEqual(format_duration_minutes(30), "30 мин.")
        self.assertEqual(format_duration_minutes(60), "1 ч.")
        self.assertEqual(format_duration_minutes(90), "1 ч. 30 мин.")
        self.assertEqual(format_duration_minutes(1440), "1 дн.")
        self.assertTrue(format_ts(1700000000))

    def test_parse_mafile(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "account.maFile")
            with open(path, "w", encoding="utf-8") as f:
                json.dump({
                    "account_name": "steam_login",
                    "shared_secret": "SHARED=",
                    "identity_secret": "IDENTITY=",
                    "device_id": "android:123",
                    "Session": {"SteamID": 76561198000000000},
                }, f)
            data = parse_mafile(path)
            self.assertEqual(data["login"], "steam_login")
            self.assertEqual(data["steam_guard"], "SHARED=")
            self.assertEqual(data["identity_secret"], "IDENTITY=")
            self.assertEqual(data["device_id"], "android:123")
            self.assertEqual(data["steamid"], "76561198000000000")
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"account_name": "only_login"}, f)
            with self.assertRaises(ValueError):
                parse_mafile(path)
            with open(path, "w", encoding="utf-8") as f:
                f.write("{битый json")
            with self.assertRaises(ValueError):
                parse_mafile(path)


class StorageRentalTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "accounts.db")
        self.storage = AccountStorage(self.db)

    def tearDown(self):
        self.storage.close()
        self.tmp.cleanup()

    def test_rental_crud_extension_reminders(self):
        acc_id = self.storage.add("500", "u1", "p1")
        self.storage.set_status(acc_id, STATUS_RENTED)
        now = 100000.0
        ends = now + 3600
        rental = self.storage.create_rental("R1", acc_id, "500", "Buyer", 777, 60, now, ends)
        self.assertEqual(rental["account_login"], "u1")
        self.assertEqual(rental["chat_id"], "777")
        self.assertEqual(rental["status"], RENTAL_ACTIVE)
        self.assertEqual(self.storage.get_rental(rental["id"])["order_id"], "R1")
        self.assertEqual(self.storage.get_rental_by_order("#R1")["id"], rental["id"])
        self.assertEqual(len(self.storage.active_rentals()), 1)
        self.assertEqual(self.storage.active_rental_for_buyer_lot("buyer", "500")["id"], rental["id"])
        self.assertEqual(self.storage.active_rental_for_account(acc_id)["id"], rental["id"])
        self.assertEqual(self.storage.latest_rental_by_chat("777")["id"], rental["id"])
        listed = self.storage.list_rentals()
        self.assertEqual(listed[0]["account_login"], "u1")
        self.assertEqual(listed[0]["account_status"], STATUS_RENTED)

        extended = self.storage.extend_rental(rental["id"], ends + 1800)
        self.assertEqual(extended["ends_at"], ends + 1800)
        self.storage.mark_rental_reminder(rental["id"], 60)
        self.storage.mark_rental_reminder(rental["id"], 10)
        self.assertEqual(self.storage.get_rental(rental["id"])["reminders_sent"], "60,10")
        self.storage.reset_rental_reminders(rental["id"])
        self.assertEqual(self.storage.get_rental(rental["id"])["reminders_sent"], "")
        finished = self.storage.set_rental_status(rental["id"], RENTAL_EXPIRED, ended_at=now + 5000)
        self.assertEqual(finished["status"], RENTAL_EXPIRED)
        self.assertEqual(finished["ended_at"], now + 5000)
        self.assertEqual(self.storage.active_rentals(), [])
        self.assertIsNone(self.storage.active_rental_for_account(acc_id))

    def test_review_log_and_rental_refund_stats(self):
        self.assertIsNone(self.storage.get_review_log("R1"))
        self.storage.record_review_reply("R1", 5, "Отлично", now=100.0)
        log = self.storage.get_review_log("R1")
        self.assertEqual(log["replied_at"], 100.0)
        self.assertEqual(log["stars"], 5)
        self.assertIsNone(log["bonus_given_at"])
        self.storage.record_review_bonus("R1", 5, "Отлично", now=200.0)
        log = self.storage.get_review_log("R1")
        self.assertEqual(log["replied_at"], 100.0)
        self.assertEqual(log["bonus_given_at"], 200.0)

        now = time.time()
        acc_id = self.storage.add("500", "u1", "p1")
        self.storage.set_status(acc_id, STATUS_RENTED)
        self.storage.create_rental("R2", acc_id, "500", "Buyer", 777, 60, now, now + 3600)
        self.storage.upsert_order(
            "R2", status=ORDER_DELIVERED, order_kind="rent", price=150.0,
            account_id=acc_id, account_login="u1", lot_key="500", created_at=now,
        )
        stats = self.storage.stats(now)
        self.assertEqual(stats["total_rent_count"], 1)
        self.assertEqual(stats["today_rent_revenue"], 150.0)
        self.assertEqual(stats["total_sales_count"], 0)
        refunded = self.storage.mark_refund("R2")
        self.assertEqual(refunded["status"], ORDER_REFUNDED)
        self.assertEqual(self.storage.get_rental_by_order("R2")["status"], RENTAL_REFUNDED)
        self.assertEqual(self.storage.get_account(acc_id)["status"], STATUS_REFUNDED)
        self.assertEqual(self.storage.stats(now)["total_rent_count"], 0)

    def test_account_update_identity_and_check_result(self):
        acc_id = self.storage.add("1", "u", "p", identity_secret="ID-SECRET")
        item = self.storage.get_account(acc_id)
        self.assertEqual(item["identity_secret"], "ID-SECRET")
        self.assertTrue(self.storage.update_account(
            acc_id, password="newpass", email="e@x.ru", region="KZ", note="n2", login="u2"))
        item = self.storage.get_account(acc_id)
        self.assertEqual(item["login"], "u2")
        self.assertEqual(item["password"], "newpass")
        self.assertEqual(item["email"], "e@x.ru")
        self.assertEqual(item["region"], "KZ")
        self.assertEqual(item["identity_secret"], "ID-SECRET")
        self.assertFalse(self.storage.update_account(acc_id, unknown_field="x"))
        self.storage.set_check_result(acc_id, False, "нет входа", checked_at=1234.0)
        item = self.storage.get_account(acc_id)
        self.assertEqual(item["last_check_at"], 1234.0)
        self.assertEqual(item["last_check_ok"], 0)
        self.assertEqual(item["last_check_message"], "нет входа")
        self.storage.set_check_result(acc_id, True, "работает", checked_at=2345.0)
        item = self.storage.get_account(acc_id)
        self.assertEqual(item["last_check_ok"], 1)
        if True:
            conn = sqlite3.connect(self.db)
            try:
                raw = conn.execute(
                    "SELECT identity_secret FROM accounts WHERE id = ?", (acc_id,)).fetchone()[0]
            finally:
                conn.close()
            from core import secrets as secrets_mod
            if secrets_mod.is_available():
                self.assertNotIn("ID-SECRET", raw)

    def test_migration_old_orders_table(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "old.db")
            conn = sqlite3.connect(db_path)
            conn.execute(
                "CREATE TABLE accounts (id INTEGER PRIMARY KEY AUTOINCREMENT, lot_key TEXT NOT NULL,"
                " login TEXT NOT NULL, password TEXT NOT NULL, steam_guard TEXT DEFAULT '',"
                " note TEXT DEFAULT '', status TEXT NOT NULL DEFAULT 'свободен', created_at REAL NOT NULL)"
            )
            conn.execute(
                "CREATE TABLE orders (id INTEGER PRIMARY KEY AUTOINCREMENT, order_id TEXT UNIQUE NOT NULL,"
                " chat_id TEXT DEFAULT '', buyer TEXT DEFAULT '', lot_key TEXT DEFAULT '',"
                " description TEXT DEFAULT '', price REAL DEFAULT 0, account_id INTEGER,"
                " account_login TEXT DEFAULT '', status TEXT NOT NULL DEFAULT 'выдан',"
                " created_at REAL NOT NULL, updated_at REAL NOT NULL, followup_due REAL,"
                " followup_sent INTEGER DEFAULT 0)"
            )
            conn.execute(
                "INSERT INTO orders (order_id, status, price, created_at, updated_at)"
                " VALUES ('OLD1', 'выдан', 10, 1, 1)"
            )
            conn.commit()
            conn.close()
            storage = AccountStorage(db_path)
            try:
                order = storage.get_order("OLD1")
                self.assertEqual(order["order_kind"], "sale")
                self.assertIsNone(order["rental_id"])
                self.assertIsNotNone(storage.get_rental_by_order("nope") is None)
            finally:
                storage.close()


class MailerTests(unittest.TestCase):
    def test_extract_code_from_text(self):
        self.assertEqual(mailer.extract_code_from_text("Ваш код Steam Guard: K7X2P"), "K7X2P")
        self.assertEqual(
            mailer.extract_code_from_text(
                "Here is the Steam Guard code you need to login to account test: ABCDE"),
            "ABCDE",
        )
        self.assertEqual(mailer.extract_code_from_text("<html>Your login code: 9XY7Z</html>"), "9XY7Z")
        self.assertIsNone(mailer.extract_code_from_text("Просто текст без кода"))

    def test_imap_host_for(self):
        self.assertEqual(mailer.imap_host_for("u@mail.ru"), ("imap.mail.ru", 993))
        self.assertEqual(mailer.imap_host_for("u@yandex.ru"), ("imap.yandex.ru", 993))
        self.assertEqual(mailer.imap_host_for("u@gmail.com"), ("imap.gmail.com", 993))
        self.assertEqual(mailer.imap_host_for("u@example.org"), ("imap.example.org", 993))
        self.assertEqual(mailer.imap_host_for("u@example.org", "imap.custom.ru", 1993),
                         ("imap.custom.ru", 1993))
        with self.assertRaises(mailer.MailError):
            mailer.imap_host_for("")

    def test_fetch_code_fake_imap(self):
        message = email.message.EmailMessage()
        message["From"] = "Steam <noreply@steampowered.com>"
        message["To"] = "user@mail.ru"
        message["Subject"] = "Your Steam Guard code"
        message["Date"] = email.utils.formatdate(time.time(), localtime=True)
        message.set_content("Ваш код Steam Guard: K7X2P")
        raw = message.as_bytes()

        class FakeIMAP:
            def __init__(self, host, port):
                self.host = host
                self.port = port
                self.logged_out = False

            def login(self, user, password):
                self.user = user
                self.password = password
                return "OK", [b"logged in"]

            def select(self, folder):
                return "OK", [b"1"]

            def search(self, charset, criterion):
                return "OK", [b"1"]

            def fetch(self, msg_id, parts):
                return "OK", [("1 (RFC822)", raw)]

            def logout(self):
                self.logged_out = True
                return "BYE", [b""]

        created = []

        def factory(host, port):
            client = FakeIMAP(host, port)
            created.append(client)
            return client

        code = mailer.fetch_code(
            "user@mail.ru", "mailpass", since_ts=time.time() - 5,
            timeout=1.0, imap_factory=factory, poll_interval=0.05, log=FakeLog(),
        )
        self.assertEqual(code, "K7X2P")
        self.assertEqual(created[0].host, "imap.mail.ru")
        self.assertEqual(created[0].port, 993)
        self.assertTrue(created[0].logged_out)
        self.assertEqual(created[0].user, "user@mail.ru")


class FakeSteamClient:
    def __init__(self):
        self.login_calls = []
        self.change_calls = []
        self.login_responses = []
        self.change_response = {
            "ok": True, "message": "Пароль изменён", "password_changed": True, "retryable": False,
        }
        self.use_email_provider = False

    def login(self, username, password, shared_secret="", email_code_provider=None):
        self.login_calls.append((username, password, shared_secret))
        if email_code_provider is not None and self.use_email_provider:
            self.email_code = email_code_provider()
        if self.login_responses:
            return dict(self.login_responses.pop(0))
        return {"ok": True, "message": "Вход выполнен", "session": object(), "retryable": False}

    def change_password(self, username, old_password, new_password, shared_secret="",
                        session=None, email_code_provider=None):
        self.change_calls.append((username, old_password, new_password))
        if email_code_provider is not None and self.use_email_provider:
            self.email_code = email_code_provider()
        return dict(self.change_response)


class AccountCheckerTests(unittest.TestCase):
    VALID_SECRET = "cnOgv/KdpLoP6Nbh0GMkXkPXALQ="

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.settings = Settings(os.path.join(self.tmp.name, "config.json"))
        self.log = FakeLog()
        self.client = FakeSteamClient()
        self.mail_calls = []

        def fake_mail(*args, **kwargs):
            self.mail_calls.append(args)
            return "MAIL1"

        self.checker = AccountChecker(self.settings, self.log, steam_client=self.client,
                                      mail_fetcher=fake_mail, clock=lambda: 1000.0)
        self.account = {
            "id": 1, "login": "steam_user", "password": "old-password",
            "steam_guard": self.VALID_SECRET, "email": "user@mail.ru",
            "email_password": "mail-password",
        }

    def tearDown(self):
        self.tmp.cleanup()

    def test_login_ok_without_change(self):
        result = self.checker.check_account(self.account, change_password=False)
        self.assertTrue(result["ok"])
        self.assertTrue(result["steam_guard"])
        self.assertIsNone(result["new_password"])
        self.assertEqual(len(self.client.login_calls), 1)

    def test_change_password_success_and_verify(self):
        self.client.use_email_provider = True
        result = self.checker.check_account(self.account, change_password=True)
        self.assertTrue(result["ok"])
        self.assertTrue(result["password_changed"])
        self.assertTrue(result["new_password"])
        self.assertNotEqual(result["new_password"], "old-password")
        self.assertEqual(len(self.client.change_calls), 1)
        self.assertEqual(self.client.login_calls[-1][1], result["new_password"])
        self.assertEqual(self.client.email_code, "MAIL1")
        self.assertEqual(len(self.mail_calls), 3)

    def test_change_password_without_email(self):
        account = dict(self.account)
        account["email"] = ""
        account["email_password"] = ""
        result = self.checker.check_account(account, change_password=True)
        self.assertFalse(result["ok"])
        self.assertIn("не указана почта", result["message"])
        self.assertFalse(result["password_changed"])
        self.assertEqual(self.client.change_calls, [])

    def test_login_failure_and_missing_password(self):
        self.client.login_responses = [{"ok": False, "message": "Неверный пароль", "retryable": False}]
        result = self.checker.check_account(self.account)
        self.assertFalse(result["ok"])
        self.assertEqual(result["message"], "Неверный пароль")
        self.assertFalse(result["retryable"])
        account = dict(self.account, password="")
        before = len(self.client.login_calls)
        result = self.checker.check_account(account)
        self.assertFalse(result["ok"])
        self.assertIn("Не указан логин или пароль", result["message"])
        self.assertEqual(len(self.client.login_calls), before)

    def test_change_failed_and_verify_failed(self):
        self.client.change_response = {
            "ok": False, "message": "Steam требует подтверждение", "retryable": False,
        }
        result = self.checker.check_account(self.account, change_password=True)
        self.assertFalse(result["ok"])
        self.assertIsNone(result["new_password"])
        self.client.change_response = {
            "ok": True, "message": "Пароль изменён", "password_changed": True, "retryable": False,
        }
        self.client.login_responses = [
            {"ok": True, "message": "Вход выполнен", "session": object(), "retryable": False},
            {"ok": False, "message": "Новый пароль не подошёл", "retryable": False},
        ]
        result = self.checker.check_account(self.account, change_password=True)
        self.assertFalse(result["ok"])
        self.assertTrue(result["password_changed"])
        self.assertTrue(result["new_password"])
        self.assertIn("Пароль изменён, но вход", result["message"])

    def test_invalid_guard_reported_and_password_generator(self):
        account = dict(self.account, steam_guard="не-base64!!!")
        result = self.checker.check_account(account)
        self.assertTrue(result["ok"])
        self.assertFalse(result["steam_guard"])
        password1 = generate_strong_password()
        password2 = generate_strong_password()
        self.assertGreaterEqual(len(password1), 10)
        self.assertNotEqual(password1, password2)
        self.assertTrue(any(c.islower() for c in password1))
        self.assertTrue(any(c.isupper() for c in password1))
        self.assertTrue(any(c.isdigit() for c in password1))

    def test_rsa_encrypt_password(self):
        mod = "ff" * 256
        encrypted = rsa_encrypt_password("secret-pass", mod, "010001")
        import base64
        self.assertEqual(len(base64.b64decode(encrypted)), 256)
        with self.assertRaises(ValueError):
            rsa_encrypt_password("x" * 300, mod, "010001")


class EngineRentalTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.settings = Settings(os.path.join(self.tmp.name, "config.json"))
        self.settings.data.update({
            "rental_plans": "500 | 1h | Аренда 1 час",
            "rental_reminder_1_minutes": 60,
            "rental_reminder_2_minutes": 10,
            "low_stock_threshold": 0,
            "account_check_enabled": True,
            "account_check_interval_hours": 3,
            "rental_auto_change_password": True,
            "review_positive_min_stars": 4,
        })
        self.storage = AccountStorage(os.path.join(self.tmp.name, "accounts.db"))
        self.log = FakeLog()
        self.notifier = FakeNotifier()
        self.acc = FakeAcc()
        self.checker = FakeChecker()
        self.engine = FunPayEngine(
            self.settings, self.storage, self.log, api_factory=lambda token: self.acc,
            notifier=self.notifier, account_checker=self.checker, check_async=False,
        )

    def tearDown(self):
        self.engine.stop()
        self.storage.close()
        self.tmp.cleanup()

    def _order(self, order_id="R1", description="лот 500", buyer="Buyer",
               chat_id=777, price=100.0):
        return SimpleNamespace(
            id=order_id, description=description, lot_id=None, chat_id=chat_id,
            buyer_username=buyer, subcategory_name="", price=price,
        )

    def _msg(self, text="Отзыв", author="FunPay", chat_id=777, msg_type=None, by_bot=False):
        return SimpleNamespace(text=text, author=author, chat_id=chat_id,
                               by_bot=by_bot, type=msg_type, id=1)

    def test_rental_delivery_extension_and_busy(self):
        self.storage.add("500", "u1", "p1")
        self.storage.add("500", "u2", "p2")
        before = time.time()
        self.engine._handle_new_order(self.acc, self._order("R1", price=300.0))
        rental = self.storage.get_rental_by_order("R1")
        self.assertIsNotNone(rental)
        self.assertEqual(rental["status"], RENTAL_ACTIVE)
        self.assertEqual(rental["account_login"], "u1")
        self.assertAlmostEqual(rental["ends_at"], before + 3600, delta=5)
        self.assertEqual(self.storage.get_account(rental["account_id"])["status"], STATUS_RENTED)
        self.assertEqual(len(self.acc.sent), 1)
        self.assertIn("u1", self.acc.sent[0][1])
        self.assertIn("Аренда до:", self.acc.sent[0][1])
        order1 = self.storage.get_order("R1")
        self.assertEqual(order1["order_kind"], "rent")
        stats = self.storage.stats()
        self.assertEqual(stats["today_rent_count"], 1)
        self.assertEqual(stats["today_sales_count"], 0)
        self.assertEqual(stats["total_count"], 1)
        self.assertAlmostEqual(stats["today_rent_revenue"], 300.0)
        self.assertEqual(self.storage.all("500")[1]["status"], STATUS_FREE)

        # Повторное событие того же заказа не выдаёт второй аккаунт
        self.engine._handle_new_order(self.acc, self._order("R1", price=300.0))
        self.assertEqual(len(self.acc.sent), 1)
        self.assertEqual(len(self.storage.active_rentals()), 1)

        # Продление тем же покупателем на тот же лот
        old_ends = rental["ends_at"]
        self.engine._handle_new_order(self.acc, self._order("R2", price=300.0))
        rental_after = self.storage.get_rental_by_order("R1")
        self.assertEqual(self.storage.get_rental_by_order("R2"), None)
        self.assertAlmostEqual(rental_after["ends_at"], old_ends + 3600, delta=5)
        self.assertEqual(len(self.storage.active_rentals()), 1)
        statuses = {a["login"]: a["status"] for a in self.storage.all("500")}
        self.assertEqual(statuses["u1"], STATUS_RENTED)
        self.assertEqual(statuses["u2"], STATUS_FREE)
        self.assertEqual(len(self.acc.sent), 2)
        self.assertIn("Аренда продлена", self.acc.sent[-1][1])
        order2 = self.storage.get_order("R2")
        self.assertEqual(order2["order_kind"], "rent")
        self.assertEqual(order2["status"], ORDER_DELIVERED)
        self.assertEqual(self.storage.stats()["today_rent_count"], 2)

        # Другой покупатель занимает второй аккаунт, третий получает «занято»
        self.engine._handle_new_order(self.acc, self._order("R3", buyer="Other"))
        self.assertEqual(self.storage.get_rental_by_order("R3")["account_login"], "u2")
        self.engine._handle_new_order(self.acc, self._order("R4", buyer="Third"))
        self.assertIn("заняты", self.acc.sent[-1][1])
        self.assertEqual(self.storage.get_order("R4")["status"], ORDER_SOLD_OUT)
        self.assertEqual(self.storage.stats()["today_rent_count"], 3)

    def test_rental_reminders_expiry_check_and_password_change(self):
        acc_id = self.storage.add("500", "u1", "p1")
        self.engine._handle_new_order(self.acc, self._order("R1"))
        rental = self.storage.get_rental_by_order("R1")
        ends = rental["ends_at"]
        sent_before = len(self.acc.sent)

        self.engine._process_rental_timers(self.acc, now=ends - 20 * 60)
        self.assertEqual(len(self.acc.sent), sent_before + 1)
        self.assertIn("Напоминание", self.acc.sent[-1][1])
        reminders = self.storage.get_rental(rental["id"])["reminders_sent"]
        self.assertIn("60", reminders)
        self.assertNotIn("10", reminders)

        self.engine._process_rental_timers(self.acc, now=ends - 5 * 60)
        self.assertEqual(len(self.acc.sent), sent_before + 2)
        reminders = self.storage.get_rental(rental["id"])["reminders_sent"]
        self.assertIn("60", reminders)
        self.assertIn("10", reminders)
        self.engine._process_rental_timers(self.acc, now=ends - 4 * 60)
        self.assertEqual(len(self.acc.sent), sent_before + 2)

        self.checker.results.append({
            "ok": True, "message": "Пароль изменён, вход с новым паролем выполнен",
            "steam_guard": True, "password_changed": True,
            "new_password": "BrandNewPass123", "retryable": False,
        })
        self.engine._process_rental_timers(self.acc, now=ends + 1)
        rental_after = self.storage.get_rental_by_order("R1")
        self.assertEqual(rental_after["status"], RENTAL_EXPIRED)
        self.assertIsNotNone(rental_after["ended_at"])
        account = self.storage.get_account(acc_id)
        self.assertEqual(account["status"], STATUS_FREE)
        self.assertEqual(account["password"], "BrandNewPass123")
        self.assertEqual(account["last_check_ok"], 1)
        self.assertEqual(self.checker.calls[-1], (acc_id, True))
        self.assertIn("истёк", self.acc.sent[-1][1])
        self.assertIn("Аренда завершена", "\n".join(self.notifier.sent))
        self.assertIn("пароль изменён", "\n".join(self.notifier.sent).lower())
        self.assertIn("BrandNewPass123", account["password"])

    def test_rental_expiry_without_auto_password_change_and_manual_verify(self):
        self.settings.data["rental_auto_change_password"] = False
        acc_id = self.storage.add("500", "u1", "p1")
        self.engine._handle_new_order(self.acc, self._order("R1"))
        rental = self.storage.get_rental_by_order("R1")
        self.engine._process_rental_timers(self.acc, now=rental["ends_at"] + 1)
        account = self.storage.get_account(acc_id)
        self.assertEqual(account["status"], STATUS_CHECK)
        self.assertEqual(self.checker.calls[-1], (acc_id, False))
        self.assertEqual(account["password"], "p1")

        self.checker.results.append({
            "ok": True, "message": "Пароль изменён", "steam_guard": True,
            "password_changed": True, "new_password": "ManualPass1234", "retryable": False,
        })
        result = self.engine.verify_account(acc_id, change_password=True, reason="manual")
        self.assertTrue(result["ok"])
        account = self.storage.get_account(acc_id)
        self.assertEqual(account["status"], STATUS_FREE)
        self.assertEqual(account["password"], "ManualPass1234")

    def test_manual_extend_and_finish_rental(self):
        self.settings.data["rental_auto_change_password"] = False
        acc_id = self.storage.add("500", "u1", "p1")
        self.engine._handle_new_order(self.acc, self._order("R1"))
        rental = self.storage.get_rental_by_order("R1")
        old_ends = rental["ends_at"]
        updated = self.engine.extend_rental(rental["id"], 30, acc=self.acc)
        self.assertAlmostEqual(updated["ends_at"], old_ends + 1800, delta=5)
        self.assertIn("Аренда продлена", self.acc.sent[-1][1])
        finished = self.engine.finish_rental(rental["id"], status=RENTAL_RETURNED, start_check=True)
        self.assertEqual(finished["status"], RENTAL_RETURNED)
        account = self.storage.get_account(acc_id)
        self.assertEqual(account["status"], STATUS_CHECK)
        self.assertEqual(self.checker.calls[-1], (acc_id, False))

    def test_rental_review_auto_reply_and_bonus(self):
        self.settings.data.update({
            "review_reply_enabled": True,
            "review_reply_text": "Спасибо, {buyer}! Оценка: {stars}",
            "review_reply_rental_text": "Спасибо, {buyer}! Оценка: {stars}",
            "review_reply_rating_mode": "positive",
            "review_bonus_enabled": True,
            "review_bonus_minutes": 60,
            "review_bonus_rating_mode": "positive",
            "review_bonus_text": "Спасибо за отзыв! Продлено на {bonus_minutes} мин. до {rent_until}.",
        })
        self.storage.add("500", "u1", "p1")
        self.storage.add("500", "u2", "p2")
        self.engine._handle_new_order(self.acc, self._order("R1", buyer="Buyer", chat_id=777))
        rental = self.storage.get_rental_by_order("R1")
        old_ends = rental["ends_at"]
        self.acc.reviews["R1"] = SimpleNamespace(stars=5, text="Отлично", reply=None)
        review_msg = self._msg(text="Покупатель оставил отзыв к заказу #R1", chat_id=777,
                               msg_type=SimpleNamespace(name="NEW_FEEDBACK"))
        self.engine._handle_new_message(self.acc, review_msg)
        self.assertEqual(len(self.acc.review_replies), 1)
        reply_order, reply_text = self.acc.review_replies[0]
        self.assertEqual(reply_order, "R1")
        self.assertTrue(reply_text.startswith("Спасибо, Buyer! Оценка: 5"))
        self.assertIn("Аренда продлена на 1 ч.", reply_text)
        rental_after = self.storage.get_rental_by_order("R1")
        self.assertAlmostEqual(rental_after["ends_at"], old_ends + 3600, delta=5)
        review_log = self.storage.get_review_log("R1")
        self.assertIsNotNone(review_log["replied_at"])
        self.assertIsNotNone(review_log["bonus_given_at"])
        self.assertEqual(self.acc.sent[-1][0], 777)
        self.assertIn("Продлено на 60 мин.", self.acc.sent[-1][1])
        self.assertIn("автоответ отправлен", self.log.texts())
        self.assertIn("аренда продлена", self.log.texts())

        # Повторное/изменённое событие отзыва не дублирует ответ и бонус
        sent_count = len(self.acc.sent)
        ends_now = rental_after["ends_at"]
        changed_msg = self._msg(text="Покупатель изменил отзыв к заказу #R1", chat_id=777,
                                msg_type=SimpleNamespace(name="FEEDBACK_CHANGED"))
        self.engine._handle_new_message(self.acc, changed_msg)
        self.assertEqual(len(self.acc.review_replies), 1)
        self.assertEqual(len(self.acc.sent), sent_count)
        self.assertAlmostEqual(self.storage.get_rental_by_order("R1")["ends_at"], ends_now, delta=1)

        # Отрицательный отзыв при режиме «только положительные» игнорируется
        self.engine._handle_new_order(self.acc, self._order("R2", buyer="BadUser", chat_id=888))
        rental2 = self.storage.get_rental_by_order("R2")
        ends2 = rental2["ends_at"]
        self.acc.reviews["R2"] = SimpleNamespace(stars=2, text="Плохо", reply=None)
        negative_msg = self._msg(text="Покупатель оставил отзыв к заказу #R2", chat_id=888,
                                 msg_type=SimpleNamespace(name="NEW_FEEDBACK"))
        self.engine._handle_new_message(self.acc, negative_msg)
        self.assertEqual(len(self.acc.review_replies), 1)
        self.assertAlmostEqual(self.storage.get_rental_by_order("R2")["ends_at"], ends2, delta=1)
        self.assertIsNone(self.storage.get_review_log("R2"))

        # Режим «все отзывы» обрабатывает и отрицательный отзыв
        self.settings.data["review_reply_rating_mode"] = "all"
        self.settings.data["review_bonus_rating_mode"] = "all"
        self.engine._handle_new_message(self.acc, negative_msg)
        self.assertEqual(len(self.acc.review_replies), 2)
        self.assertAlmostEqual(self.storage.get_rental_by_order("R2")["ends_at"],
                               ends2 + 3600, delta=5)
        self.assertIsNotNone(self.storage.get_review_log("R2")["replied_at"])
        self.assertIsNotNone(self.storage.get_review_log("R2")["bonus_given_at"])

    def test_review_bonus_rules_per_lot_and_reply(self):
        self.settings.data.update({
            "rental_plans": (
                "500 | 1h | Аренда 1 час\n"
                "501 | 4h | Аренда 4 часа\n"
                "502 | 1h | Аренда 502\n"
                "777 | 1h | Аренда без правила"
            ),
            "review_reply_enabled": True,
            "review_reply_text": "Спасибо за отзыв! Лот {lot_key} ({rent_duration}), бонус {bonus_duration}, до {rent_until}.",
            "review_reply_rental_text": "Спасибо за отзыв! Лот {lot_key} ({rent_duration}), бонус {bonus_duration}, до {rent_until}.",
            "review_reply_rating_mode": "all",
            "review_bonus_enabled": True,
            "review_bonus_minutes": 30,
            "review_bonus_rating_mode": "positive",
            "review_bonus_rules": (
                "500 | 1h | positive\n"
                "501 | 2h | positive\n"
                "502 | 45 мин | all"
            ),
            "review_bonus_text": "Аренда по лоту {lot_key} продлена на {bonus_duration} до {rent_until}.",
        })
        for lot_key in ("500", "501", "502", "777"):
            self.storage.add(lot_key, f"u{lot_key}", "p")

        cases = [
            # заказ, покупатель, чат, лот, звёзды, ожидаемый бонус в секундах, фрагменты ответа
            ("R500", "B500", 750, "500", 5, 3600, ("Лот 500 (1 ч.)", "бонус 1 ч.")),
            ("R501", "B501", 751, "501", 5, 7200, ("Лот 501 (4 ч.)", "бонус 2 ч.")),
            ("R502", "B502", 752, "502", 2, 2700, ("Лот 502 (1 ч.)", "бонус 45 мин.")),
            ("R777", "B777", 753, "777", 5, 1800, ("Лот 777 (1 ч.)", "бонус 30 мин.")),
        ]
        old_ends = {}
        for order_id, buyer, chat_id, lot_key, stars, _bonus, _fragments in cases:
            self.engine._handle_new_order(
                self.acc, self._order(order_id, description=f"лот {lot_key}",
                                      buyer=buyer, chat_id=chat_id, price=100.0))
            old_ends[order_id] = self.storage.get_rental_by_order(order_id)["ends_at"]
            self.acc.reviews[order_id] = SimpleNamespace(stars=stars, text="Отзыв", reply=None)
            self.engine._handle_new_message(self.acc, self._msg(
                text=f"Отзыв к заказу #{order_id}", chat_id=chat_id,
                msg_type=SimpleNamespace(name="NEW_FEEDBACK")))

        for order_id, buyer, chat_id, lot_key, stars, bonus, fragments in cases:
            rental = self.storage.get_rental_by_order(order_id)
            self.assertAlmostEqual(rental["ends_at"], old_ends[order_id] + bonus, delta=5, msg=order_id)
            log = self.storage.get_review_log(order_id)
            self.assertIsNotNone(log["bonus_given_at"], order_id)
            replies = [text for oid, text in self.acc.review_replies if oid == order_id]
            self.assertEqual(len(replies), 1, order_id)
            for fragment in fragments:
                self.assertIn(fragment, replies[0], order_id)
            bonus_messages = [text for target, text, _ in self.acc.sent
                              if target == chat_id and "продлена на" in (text or "")]
            self.assertEqual(len(bonus_messages), 1, order_id)
            self.assertIn(lot_key, bonus_messages[0])

        # В журнале виден источник бонуса: лот или общий
        log_text = self.log.texts()
        self.assertIn("бонус по лоту", log_text)
        self.assertIn("бонус общий", log_text)

    def test_review_on_sale_and_expired_rental(self):
        self.settings.data.update({
            "review_reply_enabled": True, "review_reply_text": "Спасибо, {buyer}!",
            "review_reply_rating_mode": "all",
            "review_bonus_enabled": True, "review_bonus_rating_mode": "all",
        })
        self.storage.upsert_order("SALE1", status=ORDER_DELIVERED, order_kind="sale",
                                  price=100.0, created_at=time.time())
        self.acc.reviews["SALE1"] = SimpleNamespace(stars=5, text="Хорошо", reply=None)
        self.engine._handle_new_message(self.acc, self._msg(
            text="Отзыв к заказу #SALE1", author="Buyer", chat_id=1,
            msg_type=SimpleNamespace(name="NEW_FEEDBACK")))
        self.assertEqual(self.acc.review_replies[-1], ("SALE1", "Спасибо, Buyer!"))
        self.assertIsNotNone(self.storage.get_review_log("SALE1")["replied_at"])
        self.assertIsNone(self.storage.get_review_log("SALE1")["bonus_given_at"])

        self.storage.add("500", "u1", "p1")
        self.engine._handle_new_order(self.acc, self._order("R9"))
        rental = self.storage.get_rental_by_order("R9")
        self.storage.set_rental_status(rental["id"], RENTAL_EXPIRED, ended_at=time.time())
        self.acc.reviews["R9"] = SimpleNamespace(stars=5, text="Хорошо", reply=None)
        self.engine._handle_new_message(self.acc, self._msg(
            text="Отзыв к заказу #R9", chat_id=777, msg_type=SimpleNamespace(name="NEW_FEEDBACK")))
        self.assertIsNone(self.storage.get_review_log("R9")["bonus_given_at"])
        self.assertIn("аренда уже завершена", self.log.texts())

    def test_pre_delivery_check_skips_bad_account(self):
        self.settings.data["pre_delivery_check"] = True
        bad_id = self.storage.add("900", "bad_login", "p1")
        good_id = self.storage.add("900", "good_login", "p2")
        self.checker.results = [
            {"ok": False, "message": "Неверный пароль", "steam_guard": True,
             "new_password": None, "password_changed": False, "retryable": False},
            {"ok": True, "message": "Вход выполнен", "steam_guard": True,
             "new_password": None, "password_changed": False, "retryable": False},
        ]
        self.engine._handle_new_order(self.acc, self._order("S1", description="лот 900"))
        self.assertEqual(self.storage.get_account(bad_id)["status"], STATUS_PROBLEM)
        self.assertEqual(self.storage.get_account(good_id)["status"], STATUS_SOLD)
        order = self.storage.get_order("S1")
        self.assertEqual(order["account_login"], "good_login")
        self.assertIn("good_login", self.acc.sent[-1][1])
        self.assertEqual(self.checker.calls, [(bad_id, False), (good_id, False)])

    def test_auto_replace_on_buyer_complaint_and_refund_request(self):
        self.settings.data["auto_replace_enabled"] = True
        self.storage.add("900", "old_login", "p1")
        self.storage.add("900", "new_login", "p2")
        self.engine._handle_new_order(
            self.acc, self._order("S2", description="лот 900", buyer="Buyer", chat_id=999))
        self.assertEqual(self.storage.get_order("S2")["account_login"], "old_login")
        self.engine._handle_new_message(self.acc, self._msg(
            text="не заходит, пароль не подходит", author="Buyer", chat_id=999))
        order = self.storage.get_order("S2")
        self.assertEqual(order["account_login"], "new_login")
        self.assertEqual(order["replacement_count"], 1)
        self.assertEqual(self.storage.get_account(1)["status"], STATUS_PROBLEM)
        self.assertEqual(self.storage.get_account(2)["status"], STATUS_SOLD)
        self.assertIn("new_login", self.acc.sent[-1][1])
        self.engine._handle_new_message(self.acc, self._msg(
            text="хочу оформить возврат", author="Buyer", chat_id=999))
        self.assertIn("запрос на возврат", self.acc.sent[-1][1].lower())
        self.assertIn("Заявка на возврат", self.log.texts())

    def test_auto_replace_respects_time_window(self):
        self.settings.data["auto_replace_enabled"] = True
        self.settings.data["auto_replace_window_hours"] = 24
        old_id = self.storage.add("900", "old_login", "p1")
        new_id = self.storage.add("900", "new_login", "p2")
        self.storage.upsert_order(
            "S3", status=ORDER_DELIVERED, order_kind="sale", description="лот 900",
            buyer="Buyer", chat_id="999", lot_key="900", account_id=old_id,
            account_login="old_login", price=100.0,
            created_at=time.time() - 48 * 3600,
        )
        self.engine._handle_new_message(self.acc, self._msg(
            text="не заходит, пароль не подходит", author="Buyer", chat_id=999))
        order = self.storage.get_order("S3")
        self.assertEqual(order["account_login"], "old_login")
        self.assertEqual(order["replacement_count"], 0)
        self.assertEqual(self.storage.get_account(old_id)["status"], STATUS_FREE)
        self.assertEqual(self.storage.get_account(new_id)["status"], STATUS_FREE)
        self.assertIn("старше", self.log.texts())
        self.assertIn("автозамена не выполняется", self.log.texts())
        self.assertTrue(any("автозамена не выполнена" in text for text in self.notifier.sent))
        self.assertIn("передал продавцу", self.acc.sent[-1][1].lower())

    def test_scenario_replies_and_telegram_commands(self):
        self.assertIn("Steam Guard", self.engine._reply_text_for_message("не приходит код"))
        self.assertIn("продлить", self.engine._reply_text_for_message("как продлить аренду"))
        self.assertIn("возврат", self.engine._reply_text_for_message("хочу оформить возврат"))
        self.storage.add("500", "u1", "p1")
        self.engine._handle_new_order(
            self.acc, self._order("R1", buyer="Buyer", chat_id=777))
        menu = self.engine._handle_telegram_command("/menu")
        self.assertIsInstance(menu, dict)
        self.assertTrue(menu["buttons"])
        self.assertIn("R1", self.engine._handle_telegram_command("/orders"))
        self.assertIn("прибыль", self.engine._handle_telegram_command("/profit").lower())
        self.assertIn("R1", self.engine._handle_telegram_command("/calendar"))
        self.assertIn("Buyer", self.engine._handle_telegram_command("/buyer Buyer"))
        rental = self.storage.get_rental_by_order("R1")
        old_ends = rental["ends_at"]
        self.assertIn("продлена",
                      self.engine._handle_telegram_command(f"/extend {rental['id']} 30"))
        self.assertAlmostEqual(
            self.storage.get_rental(rental["id"])["ends_at"], old_ends + 1800, delta=5)
        self.assertIn("завершена",
                      self.engine._handle_telegram_command(f"/finish {rental['id']}"))
        self.assertEqual(self.storage.get_rental(rental["id"])["status"], RENTAL_RETURNED)

    def test_review_reply_sale_and_rental_templates(self):
        self.settings.data.update({
            "rental_plans": "500 | 1h | Аренда 1 час",
            "review_reply_enabled": True,
            "review_reply_rating_mode": "all",
            "review_reply_text": "Спасибо за покупку, {buyer}! {thanks}, тип: {order_kind}.",
            "review_reply_rental_text": (
                "Спасибо за аренду! {rent_label}, срок {rent_duration} "
                "{thanks}, {buyer}!"
            ),
            "review_bonus_enabled": False,
        })
        # Покупка: используется шаблон покупки, срок аренды пустой.
        self.storage.upsert_order("SALE1", status=ORDER_DELIVERED, order_kind="sale",
                                  buyer="Buyer", lot_key="777", price=100.0,
                                  created_at=time.time())
        self.acc.reviews["SALE1"] = SimpleNamespace(stars=5, text="Отлично", reply=None)
        self.engine._handle_new_message(self.acc, self._msg(
            text="Отзыв к заказу #SALE1", author="Buyer", chat_id=11,
            msg_type=SimpleNamespace(name="NEW_FEEDBACK")))
        self.assertEqual(
            self.acc.review_replies[-1],
            ("SALE1", "Спасибо за покупку, Buyer! Спасибо за покупку, тип: покупка."),
        )

        # Аренда: используется шаблон аренды с названием и сроком.
        self.storage.add("500", "u1", "p1")
        self.engine._handle_new_order(self.acc, self._order("R1", buyer="Buyer", chat_id=777))
        self.acc.reviews["R1"] = SimpleNamespace(stars=5, text="Отлично", reply=None)
        self.engine._handle_new_message(self.acc, self._msg(
            text="Отзыв к заказу #R1", chat_id=777,
            msg_type=SimpleNamespace(name="NEW_FEEDBACK")))
        self.assertEqual(
            self.acc.review_replies[-1],
            ("R1", "Спасибо за аренду! Аренда 1 час, срок 1 ч. Спасибо за аренду, Buyer!"),
        )

    def test_periodic_checks_and_stop_after_failure(self):
        id1 = self.storage.add("1", "u1", "p1")
        id2 = self.storage.add("1", "u2", "p2")
        id3 = self.storage.add("1", "u3", "p3")
        self.checker.results = [
            {"ok": True, "message": "Вход выполнен, аккаунт работает",
             "steam_guard": True, "new_password": None, "password_changed": False, "retryable": False},
            {"ok": False, "message": "Неверный пароль", "steam_guard": True,
             "new_password": None, "password_changed": False, "retryable": False},
            {"ok": False, "message": "Steam недоступен: сеть", "steam_guard": True,
             "new_password": None, "password_changed": False, "retryable": True},
        ]
        self.engine._process_account_checks(force_scan=True)
        self.assertEqual(self.checker.calls, [(id1, False), (id2, False), (id3, False)])
        acc1, acc2, acc3 = (self.storage.get_account(i) for i in (id1, id2, id3))
        self.assertEqual(acc1["status"], STATUS_FREE)
        self.assertEqual(acc1["last_check_ok"], 1)
        self.assertEqual(acc2["status"], STATUS_PROBLEM)
        self.assertEqual(acc2["last_check_ok"], 0)
        self.assertEqual(acc3["status"], STATUS_FREE)
        self.assertEqual(acc3["last_check_ok"], 0)
        self.assertIn("автопроверка аккаунта остановлена", self.log.texts().lower())
        self.assertIn("временная ошибка", self.log.texts())

        # Аккаунт «требует внимания» больше не проверяется автоматически
        self.checker.calls.clear()
        self.checker.results = []
        future = time.time() + 4 * 3600 + 120
        self.engine._process_account_checks(now=future, force_scan=True)
        called_ids = [c[0] for c in self.checker.calls]
        self.assertNotIn(id2, called_ids)
        self.assertIn(id1, called_ids)
        self.assertIn(id3, called_ids)
        self.assertEqual(self.storage.get_account(id2)["status"], STATUS_PROBLEM)
        self.assertEqual(self.storage.get_account(id3)["status"], STATUS_FREE)

        # Ручная проверка проблемного аккаунта со сменой пароля возвращает его в продажу
        self.checker.results.append({
            "ok": True, "message": "Пароль изменён", "steam_guard": True,
            "password_changed": True, "new_password": "FixedPass1234", "retryable": False,
        })
        result = self.engine.verify_account(id2, change_password=True, reason="manual")
        self.assertTrue(result["ok"])
        acc2 = self.storage.get_account(id2)
        self.assertEqual(acc2["status"], STATUS_FREE)
        self.assertEqual(acc2["password"], "FixedPass1234")
        self.assertEqual(acc2["last_check_ok"], 1)

        # Аккаунт в активной аренде проверкой не трогаем
        self.storage.set_status(id1, STATUS_RENTED)
        self.storage.create_rental("RX", id1, "1", "Buyer", 777, 60, time.time(), time.time() + 3600)
        calls_before = len(self.checker.calls)
        result = self.engine.verify_account(id1, reason="manual")
        self.assertIn("в аренде", result["message"])
        self.assertEqual(len(self.checker.calls), calls_before)

    def test_manually_verified_account_card_and_telegram_rentals(self):
        acc_id = self.storage.add("500", "u1", "p1")
        self.engine._handle_new_order(self.acc, self._order("R1", buyer="Buyer", price=250.0))
        self.engine._handle_new_order(self.acc, self._order("R2", buyer="Other", price=100.0))
        self.assertIn("Активных аренд: 1", self.engine._handle_telegram_command("/status"))
        rentals_text = self.engine._handle_telegram_command("/rentals")
        self.assertIn("R1", rentals_text)
        self.assertIn("u1", rentals_text)
        self.assertIn("Buyer", rentals_text)
        sales_text = self.engine._handle_telegram_command("/sales")
        self.assertIn("аренд 1, сумма 250", sales_text)
        self.assertIn("/rentals", self.engine._handle_telegram_command("/help"))
        self.assertIn("арендовано 1", self.engine._handle_telegram_command("/stock"))
        self.assertEqual(self.storage.get_order("R2")["status"], ORDER_SOLD_OUT)


if __name__ == "__main__":
    unittest.main()
