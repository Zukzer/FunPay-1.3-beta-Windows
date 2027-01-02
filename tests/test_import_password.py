# -*- coding: utf-8 -*-
"""Тесты импорта maFile: пароль из вариантов полей и из соседних файлов."""
import json
import os
import sys
import tempfile
import unittest

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

from core.importer import parse_mafile, find_password_for_login


class MaFilePasswordTests(unittest.TestCase):
    def _write(self, path, data):
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)

    def test_password_variants_and_nested_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "acc.maFile")
            self._write(path, {
                "AccountName": "login1",
                "SharedSecret": "SHARED=",
                "Password": "PassWord1",
            })
            self.assertEqual(parse_mafile(path)["password"], "PassWord1")
            self.assertEqual(parse_mafile(path)["login"], "login1")
            self.assertEqual(parse_mafile(path)["steam_guard"], "SHARED=")

            self._write(path, {
                "Session": {"AccountName": "login2", "SharedSecret": "S2="},
                "account_password": "PassWord2",
            })
            data = parse_mafile(path)
            self.assertEqual(data["login"], "login2")
            self.assertEqual(data["steam_guard"], "S2=")
            self.assertEqual(data["password"], "PassWord2")

            self._write(path, {
                "account": {"login": "login3", "shared_secret": "S3="},
                "credentials": {"password": "PassWord3"},
            })
            data = parse_mafile(path)
            self.assertEqual(data["login"], "login3")
            self.assertEqual(data["password"], "PassWord3")

    def test_password_from_sibling_and_parent_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            mafiles = os.path.join(tmp, "maFiles")
            os.makedirs(mafiles)
            path = os.path.join(mafiles, "steam_user.maFile")
            self._write(path, {"account_name": "Steam_User", "shared_secret": "SEC="})

            with open(os.path.join(tmp, "logpass.txt"), "w", encoding="utf-8") as f:
                f.write("other:111\nSteam_User:ParentPass\n")
            self.assertEqual(find_password_for_login(path, "steam_user"), "ParentPass")

            with open(os.path.join(mafiles, "passwords.csv"), "w", encoding="utf-8") as f:
                f.write("login,password\nSteam_User,CsvPass\n")
            self.assertEqual(find_password_for_login(path, "Steam_User"), "CsvPass")

            with open(os.path.join(mafiles, "accounts.txt"), "w", encoding="utf-8") as f:
                f.write("Steam_User;SemiPass;extra\n")
            self.assertEqual(find_password_for_login(path, "steam_user"), "SemiPass")

    def test_missing_password_returns_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "acc.maFile")
            self._write(path, {"account_name": "nopass", "shared_secret": "SEC="})
            self.assertEqual(find_password_for_login(path, "nopass"), "")


if __name__ == "__main__":
    unittest.main()
