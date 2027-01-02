# -*- coding: utf-8 -*-
"""Тесты возможностей FunPay 1.6 beta: копирование, дубли, цены, бэкап, maFile, превью."""
import json
import os
import sys
import tempfile
import unittest
import zipfile

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

from core.engine import render_delivery_preview
from core.importer import parse_mafile, find_account_details_for_login
from core.lots import adjust_lot_price, apply_price_changes, list_user_lots
from core.settings import Settings
from core.storage import AccountStorage
from core.warehouse_backup import create_backup_zip, read_backup_zip, DB_NAME, VAULT_NAME


class ImporterDetailsTests(unittest.TestCase):
    def _write_mafile(self, path, data):
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)

    def test_mafile_email_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "acc.maFile")
            self._write_mafile(path, {
                "account_name": "u1", "shared_secret": "SEC=",
                "Email": "u1@example.com", "email_password": "MailPass1",
            })
            data = parse_mafile(path)
            self.assertEqual(data["email"], "u1@example.com")
            self.assertEqual(data["email_password"], "MailPass1")

    def test_sidecar_combines_password_email_and_email_password(self):
        with tempfile.TemporaryDirectory() as tmp:
            mafiles = os.path.join(tmp, "maFiles")
            os.makedirs(mafiles)
            path = os.path.join(mafiles, "acc.maFile")
            self._write_mafile(path, {"account_name": "u1", "shared_secret": "SEC="})
            with open(os.path.join(tmp, "logpass.txt"), "w", encoding="utf-8") as f:
                f.write("other:111\nu1:Pass1\n")
            with open(os.path.join(tmp, "emails.csv"), "w", encoding="utf-8") as f:
                f.write("login,email,email_password\nU1,u1@example.com,MailPass1\n")
            details = find_account_details_for_login(path, "u1")
            self.assertEqual(details, {
                "password": "Pass1",
                "email": "u1@example.com",
                "email_password": "MailPass1",
            })

    def test_sidecar_colon_four_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "acc.maFile")
            self._write_mafile(path, {"account_name": "u2", "shared_secret": "SEC="})
            with open(os.path.join(tmp, "contacts.txt"), "w", encoding="utf-8") as f:
                f.write("u2:Pass2:u2@example.com:MailPass2\n")
            details = find_account_details_for_login(path, "u2")
            self.assertEqual(details["password"], "Pass2")
            self.assertEqual(details["email"], "u2@example.com")
            self.assertEqual(details["email_password"], "MailPass2")


class DuplicateLoginTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.storage = AccountStorage(os.path.join(self.tmp.name, "accounts.db"))

    def tearDown(self):
        self.storage.close()
        self.tmp.cleanup()

    def test_duplicate_login_groups_across_lots(self):
        self.storage.add("500", "SteamUser", "p1")
        self.storage.add("777", "steamuser", "p2")
        self.storage.add("777", "unique_user", "p3")
        groups = self.storage.duplicate_login_groups()
        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0]["login"], "SteamUser")
        self.assertEqual({item["lot_key"] for item in groups[0]["items"]}, {"500", "777"})
        self.assertEqual(len(groups[0]["items"]), 2)


class LotPriceTests(unittest.TestCase):
    def test_adjust_lot_price(self):
        self.assertEqual(adjust_lot_price(100, 10, "markup"), 110.0)
        self.assertEqual(adjust_lot_price(99.99, 15, "markup"), 114.99)
        self.assertEqual(adjust_lot_price(100, 10, "discount"), 90.0)
        self.assertEqual(adjust_lot_price("99,99", 10, "discount"), 89.99)
        with self.assertRaises(ValueError):
            adjust_lot_price(100, 100, "discount")
        with self.assertRaises(ValueError):
            adjust_lot_price(100, -1, "markup")
        with self.assertRaises(ValueError):
            adjust_lot_price(0, 10, "markup")
        with self.assertRaises(ValueError):
            adjust_lot_price(100, 10, "unknown")

    def test_list_and_apply_price_changes_with_fake_account(self):
        class Sub:
            name = "Аккаунты"
        class Lot:
            def __init__(self, lot_id, title, price):
                self.id = lot_id
                self.title = title
                self.description = title
                self.price = price
                self.subcategory = Sub()
        class Profile:
            def get_lots(self):
                return [Lot(11, "Лот 1", 100.0), Lot(22, "Лот 2", 50.0)]
        class Fields:
            def __init__(self, price):
                self.price = price
        class Acc:
            id = 123
            def get_user(self, user_id):
                assert user_id == 123
                return Profile()
            def __init__(self):
                self.prices = {11: 100.0, 22: 50.0}
                self.saved = []
            def get_lot_fields(self, lot_id):
                return Fields(self.prices[lot_id])
            def save_lot(self, fields):
                self.saved.append(fields.price)

        acc = Acc()
        lots = list_user_lots(acc)
        self.assertEqual(len(lots), 2)
        self.assertEqual(lots[0], {"id": "11", "title": "Лот 1", "price": 100.0,
                                   "category": "Аккаунты"})
        results = apply_price_changes(acc, [
            {"id": "11", "title": "Лот 1"},
            {"id": "22", "title": "Лот 2"},
            {"id": "bad", "title": "Ошибка"},
        ], 10, "markup")
        self.assertTrue(results[0]["ok"])
        self.assertEqual(results[0]["new_price"], 110.0)
        self.assertTrue(results[1]["ok"])
        self.assertEqual(results[1]["new_price"], 55.0)
        self.assertFalse(results[2]["ok"])
        self.assertEqual(acc.saved, [110.0, 55.0])


class WarehouseBackupTests(unittest.TestCase):
    def test_backup_and_read_zip(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "accounts.db")
            vault_path = os.path.join(tmp, "vault.json")
            target = os.path.join(tmp, "backup.zip")
            with open(db_path, "wb") as f:
                f.write(b"SQLite format 3\x00" + b"test-db-data")
            with open(vault_path, "wb") as f:
                f.write(b'{"test": "vault"}')
            included = create_backup_zip(target, db_path, vault_path)
            self.assertEqual(included, [DB_NAME, VAULT_NAME])
            payload = read_backup_zip(target)
            self.assertTrue(payload[DB_NAME].startswith(b"SQLite format 3\x00"))
            self.assertEqual(payload[VAULT_NAME], b'{"test": "vault"}')

    def test_backup_without_vault_and_invalid_archives(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "accounts.db")
            target = os.path.join(tmp, "backup.zip")
            with open(db_path, "wb") as f:
                f.write(b"SQLite format 3\x00")
            self.assertEqual(create_backup_zip(target, db_path), [DB_NAME])
            self.assertIsNone(read_backup_zip(target)[VAULT_NAME])

            bad_zip = os.path.join(tmp, "bad.zip")
            with zipfile.ZipFile(bad_zip, "w") as zf:
                zf.writestr("note.txt", "not a backup")
            with self.assertRaises(ValueError):
                read_backup_zip(bad_zip)

            corrupt_zip = os.path.join(tmp, "corrupt.zip")
            with zipfile.ZipFile(corrupt_zip, "w") as zf:
                zf.writestr(DB_NAME, "not sqlite")
            with self.assertRaises(ValueError):
                read_backup_zip(corrupt_zip)


class ReviewSettingsMigrationTests(unittest.TestCase):
    def test_old_default_replaced_and_custom_text_preserved(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "config.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"review_reply_text": "Спасибо за отзыв!"}, f,
                          ensure_ascii=False)
            settings = Settings(path)
            self.assertEqual(settings.get("review_reply_text"),
                             "Спасибо за покупку! Будем рады видеть вас снова.")
            self.assertIn("{rent_duration}", settings.get("review_reply_rental_text"))

            with open(path, "w", encoding="utf-8") as f:
                json.dump({"review_reply_text": "Мой текст покупки",
                           "review_reply_rental_text": "Мой текст аренды"}, f,
                          ensure_ascii=False)
            settings = Settings(path)
            self.assertEqual(settings.get("review_reply_text"), "Мой текст покупки")
            self.assertEqual(settings.get("review_reply_rental_text"), "Мой текст аренды")


class DeliveryPreviewTests(unittest.TestCase):
    def test_preview_sale_and_rental(self):
        text = render_delivery_preview(
            "L:{login} P:{password} G:{steam_guard} M:{email} MP:{email_password} "
            "B:{backup_codes} R:{region} U:{buyer} O:{order_id} K:{lot_key}")
        for expected in ("demo_login", "DemoPass123", "ABC12", "demo@example.com",
                         "DemoMailPass", "11111", "RU", "Покупатель", "DEMO-1", "500"):
            self.assertIn(expected, text)
        rental = render_delivery_preview(
            "До {rent_until}, срок {rent_duration}", rental=True)
        self.assertIn("01.01.2027 12:00", rental)
        self.assertIn("1 ч.", rental)


if __name__ == "__main__":
    unittest.main()
