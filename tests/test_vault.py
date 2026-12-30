# -*- coding: utf-8 -*-
"""Тесты защищённого vault: мастер-пароль, привязка к ПК, хостинг, миграция DPAPI."""
import base64
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

from core import device, dpapi, secrets as secrets_mod, vault as vault_mod
from core.settings import Settings
from core.storage import AccountStorage

LOW_KDF = {"n": 1024, "r": 8, "p": 1}


class VaultCoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "vault.json")
        self.fp = "fp-device-a"
        self.boot = "boot-1"

    def tearDown(self):
        secrets_mod.set_vault(None)
        self.tmp.cleanup()

    def _create(self, password="CorrectHorse1", hosting_key=None, **kwargs):
        return vault_mod.Vault.create(
            self.path, password,
            hosting_key=hosting_key,
            fingerprint_fn=kwargs.get("fingerprint_fn", lambda: self.fp),
            boot_id_fn=kwargs.get("boot_id_fn", lambda: self.boot),
            kdf_params=LOW_KDF,
        )

    def _open(self, fp=None, boot=None):
        return vault_mod.Vault(
            self.path,
            fingerprint_fn=lambda: self.fp if fp is None else fp,
            boot_id_fn=lambda: self.boot if boot is None else boot,
        )

    def test_password_encrypt_and_change(self):
        v = self._create()
        self.assertTrue(v.exists)
        self.assertTrue(v.is_unlocked)
        encrypted = v.encrypt_text("секретный пароль")
        self.assertTrue(encrypted.startswith(vault_mod.VAULT_PREFIX))
        self.assertNotIn("секретный пароль", encrypted)
        self.assertEqual(v.decrypt_text(encrypted), "секретный пароль")
        with open(self.path, "r", encoding="utf-8") as f:
            raw_file = f.read()
        self.assertNotIn("CorrectHorse1", raw_file)
        self.assertNotIn("секретный пароль", raw_file)

        v.lock()
        self.assertFalse(v.is_unlocked)
        with self.assertRaises(vault_mod.VaultError):
            v.decrypt_text(encrypted)
        with self.assertRaises(vault_mod.VaultError):
            v.unlock_with_password("wrong-password")
        self.assertTrue(v.unlock_with_password("CorrectHorse1"))
        self.assertEqual(v.decrypt_text(encrypted), "секретный пароль")

        v.change_password("NewPassword2")
        v.lock()
        with self.assertRaises(vault_mod.VaultError):
            v.unlock_with_password("CorrectHorse1")
        self.assertTrue(v.unlock_with_password("NewPassword2"))
        self.assertEqual(v.decrypt_text(encrypted), "секретный пароль")

    def test_default_scrypt_and_tamper_detection(self):
        v = vault_mod.Vault.create(self.path, "DefaultPass123",
                                   fingerprint_fn=lambda: self.fp,
                                   boot_id_fn=lambda: self.boot)
        self.assertTrue(v.is_unlocked)
        with open(self.path, "r", encoding="utf-8") as f:
            data = json.load(f)
        self.assertEqual(data["kdf"]["algorithm"], "scrypt")
        blob = bytearray(base64.b64decode(data["password_wrap"]["ciphertext"]))
        blob[0] ^= 0xFF
        data["password_wrap"]["ciphertext"] = base64.b64encode(bytes(blob)).decode("ascii")
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(data, f)
        broken = self._open()
        with self.assertRaises(vault_mod.VaultError):
            broken.unlock_with_password("DefaultPass123")

    @unittest.skipUnless(dpapi.is_available(), "Windows DPAPI недоступен")
    def test_device_and_boot_binding(self):
        v = self._create()
        v.lock()
        # Та же загрузка того же ПК — вход без мастер-пароля.
        same = self._open()
        self.assertTrue(same.try_auto_unlock())
        self.assertTrue(same.is_unlocked)
        # После перезагрузки Windows автовход запрещён, нужен мастер-пароль.
        rebooted = self._open(boot="boot-2")
        self.assertFalse(rebooted.try_auto_unlock())
        self.assertFalse(rebooted.is_unlocked)
        self.assertTrue(rebooted.unlock_with_password("CorrectHorse1"))
        rebooted.lock()
        self.assertTrue(self._open(boot="boot-2").try_auto_unlock())
        # Другой компьютер: автовход запрещён; после пароля привязка обновляется.
        new_pc = self._open(fp="fp-device-b", boot="boot-2")
        self.assertFalse(new_pc.try_auto_unlock())
        self.assertTrue(new_pc.unlock_with_password("CorrectHorse1"))
        new_pc.lock()
        self.assertTrue(self._open(fp="fp-device-b", boot="boot-2").try_auto_unlock())
        self.assertFalse(self._open(fp="fp-device-a", boot="boot-2").try_auto_unlock())

    def test_hosting_key_unlocks_on_another_machine(self):
        hkey = vault_mod.generate_hosting_key()
        v = self._create(hosting_key=hkey)
        self.assertTrue(v.has_hosting_wrap())
        v.lock()
        other = self._open(fp="hosting-fp", boot="hosting-boot")
        self.assertFalse(other.try_auto_unlock())
        with self.assertRaises(vault_mod.VaultError):
            other.unlock_with_hosting_key(b"\x00" * 32)
        self.assertTrue(other.unlock_with_hosting_key(hkey))
        enc = other.encrypt_text("hosting secret")
        self.assertEqual(other.decrypt_text(enc), "hosting secret")
        # Ключ хостинга можно добавить и позже, после разблокировки паролем.
        other_path = os.path.join(self.tmp.name, "vault2.json")
        v2 = vault_mod.Vault.create(other_path, "CorrectHorse1",
                                    fingerprint_fn=lambda: self.fp,
                                    boot_id_fn=lambda: self.boot,
                                    kdf_params=LOW_KDF)
        with self.assertRaises(vault_mod.VaultError):
            v2.unlock_with_hosting_key(hkey)
        v2.enable_hosting_key(hkey)
        v2.lock()
        v3 = vault_mod.Vault(other_path, fingerprint_fn=lambda: "x", boot_id_fn=lambda: "y")
        self.assertTrue(v3.unlock_with_hosting_key(hkey))

    def test_hosting_key_file_and_env(self):
        key = vault_mod.generate_hosting_key()
        key_path = os.path.join(self.tmp.name, "hosting.key")
        vault_mod.save_hosting_key_file(key_path, key)
        self.assertEqual(vault_mod.load_hosting_key_file(key_path), key)
        with mock.patch.dict(os.environ, {"FUNPAY_VAULT_KEY_FILE": key_path}, clear=False):
            self.assertEqual(vault_mod.load_hosting_key_from_env(), key)
        env_value = base64.b64encode(key).decode("ascii")
        with mock.patch.dict(os.environ, {"FUNPAY_VAULT_KEY": env_value}, clear=False):
            os.environ.pop("FUNPAY_VAULT_KEY_FILE", None)
            self.assertEqual(vault_mod.load_hosting_key_from_env(), key)
        bad_path = os.path.join(self.tmp.name, "bad.key")
        with open(bad_path, "w", encoding="ascii") as f:
            f.write("not-a-key")
        with self.assertRaises(vault_mod.VaultError):
            vault_mod.load_hosting_key_file(bad_path)

    def test_hosting_key_file_raw_bytes_with_newline_byte(self):
        raw_key = b"\n" + bytes(range(1, 32))
        key_path = os.path.join(self.tmp.name, "raw.key")
        with open(key_path, "wb") as f:
            f.write(raw_key)
        self.assertEqual(vault_mod.load_hosting_key_file(key_path), raw_key)

    def test_password_min_length_and_corrupt_vault(self):
        with self.assertRaises(vault_mod.VaultError):
            vault_mod.Vault.create(
                os.path.join(self.tmp.name, "short.json"), "1234567",
                fingerprint_fn=lambda: self.fp, boot_id_fn=lambda: self.boot,
                kdf_params=LOW_KDF)
        broken_path = os.path.join(self.tmp.name, "broken.json")
        with open(broken_path, "w", encoding="utf-8") as f:
            f.write("{not-json")
        with self.assertRaises(vault_mod.VaultCorruptError):
            vault_mod.Vault(broken_path)
        self._create()
        with open(self.path, "r", encoding="utf-8") as f:
            data = json.load(f)
        data["password_wrap"]["nonce"] = "@@@"
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(data, f)
        corrupted = self._open()
        with self.assertRaises(vault_mod.VaultCorruptError):
            corrupted.unlock_with_password("CorrectHorse1")

    def test_unlock_survives_binding_save_failure(self):
        v = self._create()
        v.lock()
        with mock.patch.object(v, "save", side_effect=OSError("read-only")):
            self.assertTrue(v.unlock_with_password("CorrectHorse1"))
        self.assertTrue(v.is_unlocked)
        self.assertIn("привязку", v.last_warning)
        self.assertEqual(v.decrypt_text(v.encrypt_text("секрет")), "секрет")
        v.lock()
        self.assertTrue(v.unlock_with_password("CorrectHorse1"))
        self.assertEqual(v.last_warning, "")

    def test_change_password_rolls_back_on_save_failure(self):
        v = self._create()
        with mock.patch.object(v, "save", side_effect=OSError("disk full")):
            with self.assertRaises(Exception):
                v.change_password("AnotherPass2")
        v.lock()
        reopened = self._open()
        self.assertTrue(reopened.unlock_with_password("CorrectHorse1"))
        reopened.lock()
        with self.assertRaises(vault_mod.VaultError):
            reopened.unlock_with_password("AnotherPass2")

    def test_remove_hosting_key(self):
        hkey = vault_mod.generate_hosting_key()
        v = self._create(hosting_key=hkey)
        self.assertTrue(v.has_hosting_wrap())
        v.remove_hosting_key()
        self.assertFalse(v.has_hosting_wrap())
        v.lock()
        self.assertTrue(v.unlock_with_password("CorrectHorse1"))
        v.lock()
        with self.assertRaises(vault_mod.VaultError):
            v.unlock_with_hosting_key(hkey)


class SecretsMigrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        secrets_mod.set_vault(None)
        self.fp = "fp"
        self.boot = "boot"

    def tearDown(self):
        secrets_mod.set_vault(None)
        self.tmp.cleanup()

    @unittest.skipUnless(dpapi.is_available(), "Windows DPAPI недоступен")
    def test_dpapi_values_reencrypt_into_vault(self):
        db_path = os.path.join(self.tmp.name, "accounts.db")
        config_path = os.path.join(self.tmp.name, "config.json")
        storage = AccountStorage(db_path)
        acc_id = storage.add("500", "login", "pass-plain", "guard-plain", "note",
                             email="mail@example.com", email_password="mail-pass",
                             backup_codes="codes", region="RU")
        storage.close()
        settings = Settings(config_path)
        settings.update({"golden_key": "golden-plain", "telegram_token": "token-plain"})

        vault = vault_mod.Vault.create(
            os.path.join(self.tmp.name, "vault.json"), "CorrectHorse1",
            fingerprint_fn=lambda: self.fp, boot_id_fn=lambda: self.boot,
            kdf_params=LOW_KDF)
        secrets_mod.set_vault(vault)
        storage = AccountStorage(db_path)
        try:
            changed = storage.reencrypt_secrets()
            self.assertGreaterEqual(changed, 1)
            item = storage.get_account(acc_id)
            self.assertEqual(item["password"], "pass-plain")
            self.assertEqual(item["steam_guard"], "guard-plain")
            row = storage._conn.execute(
                "SELECT password, steam_guard, email_password, backup_codes"
                " FROM accounts WHERE id = ?", (acc_id,)).fetchone()
            for value in row:
                self.assertTrue(value.startswith(secrets_mod.PREFIX_VAULT), value)
                self.assertNotIn("plain", value)
        finally:
            storage.close()

        settings.save()
        with open(config_path, "r", encoding="utf-8") as f:
            raw = f.read()
        self.assertNotIn("golden-plain", raw)
        self.assertNotIn("token-plain", raw)
        self.assertTrue(json.loads(raw)["golden_key"].startswith(secrets_mod.PREFIX_VAULT))
        loaded = Settings(config_path)
        self.assertEqual(loaded.get("golden_key"), "golden-plain")
        self.assertEqual(loaded.get("telegram_token"), "token-plain")

    @unittest.skipUnless(dpapi.is_available(), "Windows DPAPI недоступен")
    def test_reencrypt_continues_after_bad_value(self):
        db_path = os.path.join(self.tmp.name, "accounts.db")
        storage = AccountStorage(db_path)
        acc_id = storage.add("500", "login", "pass-plain", "guard-plain")
        storage._conn.execute(
            "UPDATE accounts SET password = ?, steam_guard = ? WHERE id = ?",
            ("dpapi:v1:@@@not-base64@@@", "guard-plain", acc_id))
        storage._conn.commit()
        storage.close()
        vault = vault_mod.Vault.create(
            os.path.join(self.tmp.name, "vault.json"), "CorrectHorse1",
            fingerprint_fn=lambda: self.fp, boot_id_fn=lambda: self.boot,
            kdf_params=LOW_KDF)
        secrets_mod.set_vault(vault)
        storage = AccountStorage(db_path)
        try:
            changed = storage.reencrypt_secrets()
            self.assertGreaterEqual(changed, 1)
            self.assertTrue(storage.last_migration_errors)
            row = storage._conn.execute(
                "SELECT password, steam_guard FROM accounts WHERE id = ?", (acc_id,)).fetchone()
            self.assertEqual(row["password"], "dpapi:v1:@@@not-base64@@@")
            self.assertTrue(row["steam_guard"].startswith(secrets_mod.PREFIX_VAULT))
        finally:
            storage.close()


class SettingsSafetyTests(unittest.TestCase):
    def setUp(self):
        secrets_mod.set_vault(None)
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        secrets_mod.set_vault(None)
        self.tmp.cleanup()

    def test_settings_preserves_undecrypted_secret_on_save(self):
        path = os.path.join(self.tmp.name, "config.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"golden_key": "vault:v2:broken", "poll_delay": 5}, f)
        settings = Settings(path)
        self.assertEqual(settings.get("golden_key"), "")
        self.assertIn("golden_key", settings.decrypt_failures)
        settings.set("poll_delay", 7)
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
        self.assertEqual(raw["golden_key"], "vault:v2:broken")
        self.assertEqual(raw["poll_delay"], 7)
        if secrets_mod.is_available():
            settings.set("golden_key", "new-secret-key-123")
            with open(path, "r", encoding="utf-8") as f:
                raw = json.load(f)
            self.assertNotEqual(raw["golden_key"], "vault:v2:broken")
            self.assertNotIn("new-secret-key-123", raw["golden_key"])
            self.assertEqual(settings.decrypt_failures, [])

    def test_protect_fails_closed_when_vault_locked(self):
        path = os.path.join(self.tmp.name, "vault.json")
        vault = vault_mod.Vault.create(
            path, "CorrectHorse1", fingerprint_fn=lambda: "fp", boot_id_fn=lambda: "boot",
            kdf_params=LOW_KDF)
        secrets_mod.set_vault(vault)
        vault.lock()
        self.assertFalse(secrets_mod.is_available())
        with self.assertRaises(secrets_mod.SecretsError):
            secrets_mod.protect("секрет")


class FailClosedTests(unittest.TestCase):
    def setUp(self):
        secrets_mod.set_vault(None)

    def tearDown(self):
        secrets_mod.set_vault(None)

    def test_no_plaintext_fallback_without_encryption(self):
        with mock.patch("core.dpapi.is_available", return_value=False):
            self.assertFalse(secrets_mod.is_available())
            with self.assertRaises(secrets_mod.SecretsError):
                secrets_mod.protect("secret")
            self.assertEqual(secrets_mod.unprotect("legacy plain"), "legacy plain")
            with self.assertRaises(secrets_mod.SecretsError):
                secrets_mod.unprotect("vault:v2:AAAA")

    def test_device_fingerprint_and_boot_id_shape(self):
        fp = device.device_fingerprint()
        self.assertEqual(len(fp), 64)
        self.assertEqual(device.device_fingerprint(), fp)
        self.assertTrue(str(device.boot_id()))
        self.assertEqual(device.boot_id(), device.boot_id())

    def test_device_parts_ignore_user_account(self):
        with mock.patch.dict(os.environ, {
                "USERNAME": "user-a", "USERDOMAIN": "dom-a", "USER": "user-a"}):
            parts_a = device._collect_parts()
        with mock.patch.dict(os.environ, {
                "USERNAME": "user-b", "USERDOMAIN": "dom-b", "USER": "user-b"}):
            parts_b = device._collect_parts()
        self.assertEqual(parts_a, parts_b)


if __name__ == "__main__":
    unittest.main()
