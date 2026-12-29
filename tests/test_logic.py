# -*- coding: utf-8 -*-
"""Тесты базовой логики: Steam Guard, импорт, склад, настройки."""
import os
import sys
import tempfile
import unittest

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

from core.steamguard import generate_steam_guard_code, STEAM_ALPHABET
from core.importer import parse_text, parse_csv
from core.storage import AccountStorage, STATUS_FREE, STATUS_SOLD
from core.settings import Settings


class SteamGuardTests(unittest.TestCase):
    def test_known_vector_fixed_time(self):
        # Открытый пример shared_secret (степ-тотп / документация), фиксированное время
        secret = "cnOgv/KdpLoP6Nbh0GMkXkPXALQ="
        code = generate_steam_guard_code(secret, 1700000000)
        self.assertEqual(code, "X45RP")

    def test_code_format_and_alphabet(self):
        code = generate_steam_guard_code("cnOgv/KdpLoP6Nbh0GMkXkPXALQ=", 1700000030)
        self.assertEqual(len(code), 5)
        self.assertTrue(all(c in STEAM_ALPHABET for c in code))

    def test_invalid_secret(self):
        with self.assertRaises(ValueError):
            generate_steam_guard_code("не-base64!!!", 1700000000)
        with self.assertRaises(ValueError):
            generate_steam_guard_code("", 1700000000)


class ImporterTests(unittest.TestCase):
    def test_parse_text(self):
        text = "login1;pass1;SECRET1=\n\n# комментарий\nlogin2;pass2\nbad_line\nlogin3;pass3;"
        rows = parse_text(text)
        self.assertEqual(rows, [("login1", "pass1", "SECRET1="),
                                ("login2", "pass2", ""),
                                ("login3", "pass3", "")])

    def test_parse_csv_with_header(self):
        text = 'login,password,steam_guard\r\nuser1,pa,"ss,1"\r\nuser2,pw2\r\n'
        rows = parse_csv(text)
        self.assertEqual(rows, [("user1", "pa", "ss,1"), ("user2", "pw2", "")])


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "accounts.db")
        self.storage = AccountStorage(self.db)

    def tearDown(self):
        self.storage.close()
        self.tmp.cleanup()

    def test_add_and_search(self):
        self.storage.add("12345", "login1", "pass1", "sec", "заметка")
        self.storage.add("лот-рогатка", "login2", "pass2")
        self.assertEqual(len(self.storage.all()), 2)
        self.assertEqual(len(self.storage.all("login2")), 1)
        self.assertEqual(len(self.storage.all("рогатка")), 1)

    def test_find_free_by_lot_id_and_description(self):
        self.storage.add("111", "a", "1")
        self.storage.add("222", "b", "2")
        acc = self.storage.find_free_for_order("Покупка лота №222", lot_id="222")
        self.assertEqual(acc["login"], "b")
        acc2 = self.storage.find_free_for_order("аккаунт 111 для игры", None)
        self.assertEqual(acc2["login"], "a")

    def test_sold_not_returned(self):
        acc_id = self.storage.add("111", "a", "1")
        self.storage.set_status(acc_id, STATUS_SOLD)
        self.assertIsNone(self.storage.find_free_for_order("лот 111", "111"))

    def test_import_text_and_csv_records(self):
        n = self.storage.add_many("333", parse_text("u1;p1;s1\nu2;p2"))
        self.assertEqual(n, 2)
        csv_rows = parse_csv("login,password,steam_guard\nu3,p3,s3\n")
        self.assertEqual(self.storage.add_many("333", csv_rows), 1)
        items = self.storage.all("333")
        self.assertEqual(len(items), 3)
        self.assertTrue(all(i["status"] == STATUS_FREE for i in items))

    def test_delete(self):
        acc_id = self.storage.add("1", "u", "p")
        self.storage.delete(acc_id)
        self.assertEqual(self.storage.all(), [])


class SettingsTests(unittest.TestCase):
    def test_save_load_and_corrupt(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "config.json")
            s = Settings(path)
            s.set("golden_key", "abc")
            s.update({"poll_delay": 7, "auto_raise": True})
            s2 = Settings(path)
            self.assertEqual(s2.get("golden_key"), "abc")
            self.assertEqual(s2.get("poll_delay"), 7)
            self.assertTrue(s2.get("auto_raise"))
            with open(path, "w", encoding="utf-8") as f:
                f.write("{битый json")
            s3 = Settings(path)
            self.assertEqual(s3.get("golden_key"), "")


if __name__ == "__main__":
    unittest.main()
