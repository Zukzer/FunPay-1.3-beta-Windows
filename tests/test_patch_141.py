# -*- coding: utf-8 -*-
"""Тесты патча 1.4.1: темы, вывод средств, журнал и настройки аккаунта."""
import os
import sys
import tempfile
import unittest
from types import SimpleNamespace

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

from core import theme, withdrawal
from core.logger import archive_previous_log
from core.settings import Settings


class ThemeRegistryTests(unittest.TestCase):
    def test_theme_registry_and_labels(self):
        self.assertEqual(theme.theme_ids(),
                         ["light", "dark", "neon", "midnight", "emerald",
                          "sunset", "graphite"])
        self.assertEqual(theme.theme_names(), [
            "Светлая", "Тёмная Zukzer", "Неоновая бирюза", "Полночная синяя",
            "Изумруд", "Закат", "Графит",
        ])
        self.assertEqual(theme.normalize_theme_id(""), "light")
        self.assertEqual(theme.normalize_theme_id("unknown-theme"), "light")
        self.assertEqual(theme.normalize_theme_id("dark"), "dark")
        self.assertEqual(theme.theme_id_for_label("Изумруд"), "emerald")
        self.assertEqual(theme.theme_label("midnight"), "Полночная синяя")
        self.assertEqual(theme.theme_label("unknown"), "Светлая")
        for tid in theme.theme_ids():
            palette = theme.THEMES[tid]
            for key in ("bg", "header_bg", "surface", "surface_alt", "input_bg",
                        "border", "text", "muted", "accent", "accent_dark",
                        "accent_hover", "danger", "danger_hover", "on_accent",
                        "disabled_bg", "disabled_fg", "select_bg", "select_fg",
                        "hover_bg", "heading_hover"):
                self.assertIn(key, palette, f"{tid}: {key}")


class WithdrawalHelperTests(unittest.TestCase):
    def test_currency_wallet_codes(self):
        self.assertEqual(withdrawal.label_to_code(
            withdrawal.CURRENCY_LABELS, "USD — доллары"), "USD")
        self.assertEqual(withdrawal.label_to_code(
            withdrawal.CURRENCY_LABELS, "RUB"), "RUB")
        self.assertEqual(withdrawal.label_to_code(
            withdrawal.WALLET_LABELS, "Банковская карта (RUB)"), "CARD_RUB")
        self.assertEqual(withdrawal.label_to_code(
            withdrawal.WALLET_LABELS, "TRC"), "TRC")
        self.assertEqual(withdrawal.label_to_code(
            withdrawal.WALLET_LABELS, "неизвестно", "QIWI"), "QIWI")
        self.assertIn("CARD_USD", withdrawal.WALLET_LABELS)
        self.assertIn("YOUMONEY", withdrawal.WALLET_LABELS)

    def test_parse_amount_and_address(self):
        self.assertEqual(withdrawal.parse_amount("500"), 500.0)
        self.assertEqual(withdrawal.parse_amount(" 500,50 "), 500.5)
        for bad in ("", "abc", "0", "-10", "nan", "inf"):
            with self.assertRaises(ValueError, msg=bad):
                withdrawal.parse_amount(bad)
        with self.assertRaises(ValueError):
            withdrawal.validate_address("")
        with self.assertRaises(ValueError):
            withdrawal.validate_address("123")
        self.assertEqual(withdrawal.validate_address(" 1234567890 "), "1234567890")

    def test_mask_address(self):
        self.assertEqual(withdrawal.mask_address("41001234567890"), "***7890")
        self.assertEqual(withdrawal.mask_address("1234"), "****")
        self.assertEqual(withdrawal.mask_address(""), "***")

    def test_format_balance(self):
        balance = SimpleNamespace(total_rub=1000.0, available_rub=750.0,
                                  total_usd=0.0, available_usd=0.0,
                                  total_eur=20.0, available_eur=10.0)
        text = withdrawal.format_balance(balance)
        self.assertIn("RUB: всего 1000.00, доступно к выводу 750.00", text)
        self.assertIn("EUR: всего 20.00, доступно к выводу 10.00", text)
        self.assertNotIn("USD", text)
        self.assertEqual(withdrawal.available_for(balance, "RUB"), 750.0)
        self.assertEqual(withdrawal.available_for(balance, "USD"), 0.0)
        empty = SimpleNamespace(total_rub=0.0, available_rub=0.0,
                                total_usd=0.0, available_usd=0.0,
                                total_eur=0.0, available_eur=0.0)
        self.assertEqual(withdrawal.format_balance(empty), "Баланс пуст")


class LogSessionTests(unittest.TestCase):
    def test_archive_previous_log_replaces_prev(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_path = os.path.join(tmp, "app.log")
            prev_path = log_path + ".prev"
            with open(prev_path, "w", encoding="utf-8") as f:
                f.write("older session\n")
            with open(log_path, "w", encoding="utf-8") as f:
                f.write("previous session\n")
            result = archive_previous_log(log_path)
            self.assertEqual(result, prev_path)
            self.assertFalse(os.path.exists(log_path))
            with open(prev_path, "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), "previous session\n")
            # Новый лог снова архивируется с заменой старого .prev
            with open(log_path, "w", encoding="utf-8") as f:
                f.write("another session\n")
            archive_previous_log(log_path)
            with open(prev_path, "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), "another session\n")


class SettingsDefaultsTests(unittest.TestCase):
    def test_new_settings_defaults(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = Settings(os.path.join(tmp, "config.json"))
            self.assertEqual(settings.get("funpay_account"), "")
            self.assertEqual(settings.get("theme"), "light")
            settings.set("funpay_account", "denis211de")
            settings.set("theme", "graphite")
            loaded = Settings(os.path.join(tmp, "config.json"))
            self.assertEqual(loaded.get("funpay_account"), "denis211de")
            self.assertEqual(loaded.get("theme"), "graphite")


if __name__ == "__main__":
    unittest.main()
