# -*- coding: utf-8 -*-
"""Smoke-тест: приложение импортируется и (если доступен Tk) окно создаётся и закрывается."""
import os
import sys
import tempfile
import unittest
from types import SimpleNamespace

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)


class SmokeTests(unittest.TestCase):
    def test_import_without_gui(self):
        import app
        from core import engine, importer, logger, settings, steamguard, storage, secrets, version
        self.assertTrue(hasattr(app, "FunPayBotApp"))
        self.assertTrue(hasattr(engine, "FunPayEngine"))
        self.assertTrue(hasattr(settings, "Settings"))
        self.assertTrue(hasattr(storage, "AccountStorage"))
        self.assertTrue(hasattr(secrets, "protect"))
        self.assertEqual(version.APP_VERSION, "1.6 beta")
        self.assertEqual(os.path.abspath(app.BASE_DIR), os.path.abspath(BASE))

    def test_backup_rotation_keeps_newest_per_type(self):
        import app
        with tempfile.TemporaryDirectory() as tmp:
            for i in range(3):
                for prefix, ext in (("accounts-", ".db"), ("config-", ".json"),
                                    ("vault-", ".json")):
                    name = f"{prefix}2026010{i}-000000{ext}"
                    with open(os.path.join(tmp, name), "w", encoding="utf-8") as f:
                        f.write("x")
            with open(os.path.join(tmp, "FunPay-before-update.exe"), "wb") as f:
                f.write(b"exe")
            app.FunPayBotApp._rotate_backups(tmp, keep=2)
            names = sorted(os.listdir(tmp))
            self.assertEqual(len([n for n in names if n.startswith("accounts-")]), 2)
            self.assertEqual(len([n for n in names if n.startswith("config-")]), 2)
            self.assertEqual(len([n for n in names if n.startswith("vault-")]), 2)
            self.assertIn("FunPay-before-update.exe", names)
            self.assertNotIn("accounts-20260100-000000.db", names)
            self.assertIn("accounts-20260102-000000.db", names)

    def test_gui_constructs_and_closes(self):
        import tkinter as tk
        try:
            probe = tk.Tk()
            probe.withdraw()
            probe.destroy()
        except Exception as exc:  # noqa: BLE001
            self.skipTest(f"Tk недоступен: {exc}")

        import app
        from core.settings import Settings

        tmp = tempfile.TemporaryDirectory()
        old_paths = (app.DATA_DIR, app.CONFIG_PATH, app.DB_PATH, app.LOG_PATH)
        old_is = app.autostart_mod.is_autostart_enabled
        old_set = app.autostart_mod.set_autostart
        app.autostart_mod.is_autostart_enabled = lambda: False
        app.autostart_mod.set_autostart = lambda enabled, path: (True, "")
        import tkinter.messagebox as mb
        old_info = mb.showinfo
        old_warn = mb.showwarning
        mb.showinfo = lambda *a, **k: None
        mb.showwarning = lambda *a, **k: None
        window = None
        try:
            app.DATA_DIR = tmp.name
            app.CONFIG_PATH = os.path.join(tmp.name, "config.json")
            app.DB_PATH = os.path.join(tmp.name, "accounts.db")
            app.LOG_PATH = os.path.join(tmp.name, "app.log")

            window = app.FunPayBotApp()
            window.update()
            self.assertIn("1.6 beta", window.title())
            self.assertTrue(hasattr(window, "accounts_paned"))
            self.assertEqual(str(window.accounts_paned.cget("orient")), "vertical")
            self.assertEqual(len(window.accounts_paned.panes()), 2)
            sash = window.accounts_paned.sashpos(0)
            window.accounts_paned.sashpos(0, sash + 25)
            window.update_idletasks()
            self.assertGreater(window.accounts_paned.sashpos(0), sash)
            tabs = [window.notebook.tab(t, "text") for t in window.notebook.tabs()]
            self.assertEqual(tabs, ["Аккаунты", "Аренды", "Заказы и статистика",
                                    "Настройки", "Журнал"])
            self.assertEqual(app.theme.current_theme_id(), "light")
            self.assertEqual(window.s_theme.get(), "Светлая")
            self.assertIn("Светлая", window.btn_theme.cget("text"))
            self.assertIn("Тема: Светлая", window.theme_toggle_var.get())
            window._apply_theme("graphite")
            self.assertEqual(app.theme.current_theme_id(), "graphite")
            self.assertEqual(window.cget("bg"), app.theme.THEMES["graphite"]["bg"])
            window.on_toggle_light_dark()
            self.assertEqual(app.theme.current_theme_id(), "light")
            self.assertEqual(window.settings.get("theme"), "light")
            window._set_funpay_account("denis211de")
            self.assertIn("denis211de", window.funpay_account_var.get())

            # При изменении размера тяжёлая вкладка «Аккаунты» временно прячется
            self.assertTrue(window.accounts_body.place_info())
            window._on_accounts_frame_configure(
                SimpleNamespace(widget=window.tab_accounts, width=900, height=640))
            self.assertTrue(window._window_resizing)
            self.assertEqual(window.accounts_body.place_info(), {})
            self.assertIsNotNone(window._accounts_resize_after)
            window._fit_accounts_body()
            self.assertFalse(window._window_resizing)
            self.assertTrue(window.accounts_body.place_info())

            # Добавление через форму с дополнительными полями
            window.v_lot.set("42")
            window.v_login.set("gui_login")
            window.v_password.set("gui_pass")
            window.v_email.set("mail@example.com")
            window.v_region.set("RU")
            window.v_cost.set("35")
            window.on_add_account()
            self.assertEqual(len(window.tree.get_children()), 1)
            self.assertIn("свободно 1", window.stock_var.get())
            self.assertEqual(window.tree.item("1", "values")[4], "нет")
            window.tree.selection_set("1")
            window._update_account_card()
            self.assertEqual(window.card_vars["sg"].get(), "нет")
            self.assertIn("gui_login", window.card_vars["login"].get())
            self.assertEqual(window.card_vars["cost"].get(), "35.00")
            self.assertEqual(window.storage.get_account(1)["purchase_cost"], 35.0)
            self.assertTrue(window.on_copy_account_field("login"))
            self.assertEqual(window.clipboard_get(), "gui_login")
            self.assertTrue(window.tree.bind("<Control-c>"))
            self.assertTrue(window.tree.bind("<Button-3>"))
            self.assertTrue(window.tree.bind("<Double-1>"))
            window.on_preview_delivery(False)
            window.update_idletasks()
            for child in list(window.winfo_children()):
                if isinstance(child, tk.Toplevel):
                    child.destroy()

            # Настройки: сохранение не прячет вкладку за заглушкой «Изменение размера…»
            window.notebook.select(window.tab_settings)
            window.update()
            self.assertTrue(window.settings_body.winfo_manager())
            self.assertFalse(window.settings_resize_placeholder.winfo_manager())
            window._on_settings_frame_configure(SimpleNamespace(
                widget=window.tab_settings, width=window.tab_settings.winfo_width(),
                height=window.tab_settings.winfo_height()))
            window.update_idletasks()
            self.assertTrue(window.settings_body.winfo_manager())
            self.assertFalse(window.settings_resize_placeholder.winfo_manager())

            # Настройки: сохранение
            window.s_golden.set("key123")
            window.s_poll.set("5")
            window.s_interval.set("30")
            window.s_jitter.set("60")
            window.s_low_stock.set("2")
            window.s_work_start.set("09:00")
            window.s_work_end.set("23:00")
            window.t_delivery.delete("1.0", "end")
            window.t_delivery.insert("1.0", "Данные: {login}/{password}/{steam_guard}/{email}")
            window.t_sold_out.delete("1.0", "end")
            window.t_sold_out.insert("1.0", "Нет товара")
            window.t_auto_reply.delete("1.0", "end")
            window.t_auto_reply.insert("1.0", "Здравствуйте!")
            window.t_auto_reply_rules.delete("1.0", "end")
            window.t_auto_reply_rules.insert("1.0", "не заходит | Напишите нам")
            window.s_auto_reply.set(True)
            window.s_reminder_1.set("30")
            window.s_reminder_2.set("5")
            window.t_rental_plans.delete("1.0", "end")
            window.t_rental_plans.insert("1.0", "42 | 1h | Аренда 1 час")
            window.s_review_reply_enabled.set(True)
            window.s_review_reply_mode.set("все отзывы")
            window.t_review_reply.delete("1.0", "end")
            window.t_review_reply.insert("1.0", "Спасибо за отзыв, {buyer}!")
            window.t_review_reply_rental.delete("1.0", "end")
            window.t_review_reply_rental.insert("1.0", "Спасибо за аренду, {rent_label}!")
            window.s_review_bonus_mode.set("только положительные")
            window.s_review_bonus_minutes.set("90")
            window._refresh_bonus_lot_choices()
            lot_labels = [label for label in window.cmb_bonus_lot["values"]
                          if label.startswith("42 ")]
            self.assertTrue(lot_labels)
            window.v_bonus_lot.set(lot_labels[0])
            window.v_bonus_lot_hours.set("2")
            self.assertTrue(window._add_bonus_rule())
            self.assertEqual(window._collect_bonus_rules_text(), "42 | 2h")
            window.s_review_min_stars.set("5")
            window.s_check_interval_hours.set("4")
            window.s_pre_delivery_check.set(True)
            window.s_auto_replace.set(False)
            window.s_auto_reply_scenarios.set(False)
            window.s_autostart.set(False)
            lolka_url = "https://lolka.app/api/webhooks/123/test-token"
            window.s_lolka_enabled.set(True)
            window.s_lolka_webhook_url.set(lolka_url)
            window.s_github_repo.set("Zukzer/FunPay-1.2-beta-Windows")
            window.s_theme.set("Тёмная Zukzer")
            window.on_save_settings()
            window.update_idletasks()
            self.assertEqual(app.theme.current_theme_id(), "dark")
            self.assertTrue(window.settings_body.winfo_manager())
            self.assertFalse(window.settings_resize_placeholder.winfo_manager())
            self.assertEqual(window.notebook.select(), str(window.tab_settings))

            saved = Settings(app.CONFIG_PATH)
            self.assertEqual(saved.get("golden_key"), "key123")
            self.assertEqual(saved.get("theme"), "dark")
            self.assertEqual(saved.get("funpay_account"), "")
            self.assertEqual(saved.get("poll_delay"), 5)
            self.assertEqual(saved.get("delivery_template"),
                             "Данные: {login}/{password}/{steam_guard}/{email}")
            self.assertTrue(saved.get("auto_reply"))
            self.assertIn("не заходит", saved.get("auto_reply_rules"))
            self.assertEqual(saved.get("rental_plans"), "42 | 1h | Аренда 1 час")
            self.assertEqual(saved.get("rental_reminder_1_minutes"), 30)
            self.assertTrue(saved.get("review_reply_enabled"))
            self.assertEqual(saved.get("review_reply_text"), "Спасибо за отзыв, {buyer}!")
            self.assertEqual(saved.get("review_reply_rental_text"),
                             "Спасибо за аренду, {rent_label}!")
            self.assertEqual(saved.get("review_reply_rating_mode"), "all")
            self.assertEqual(saved.get("review_bonus_minutes"), 90)
            self.assertEqual(saved.get("review_bonus_rules"), "42 | 2h")
            self.assertEqual(saved.get("review_positive_min_stars"), 5)
            self.assertTrue(saved.get("lolka_enabled"))
            self.assertEqual(saved.get("lolka_webhook_url"), lolka_url)
            self.assertEqual(saved.get("github_repo"), "Zukzer/FunPay-1.2-beta-Windows")
            self.assertIsNotNone(window.btn_update)
            self.assertEqual(saved.get("account_check_interval_hours"), 4)
            self.assertTrue(saved.get("pre_delivery_check"))
            self.assertFalse(saved.get("auto_replace_enabled"))
            self.assertFalse(saved.get("auto_reply_scenarios"))
            window._refresh_accounts()
            window._refresh_orders()
            window._refresh_rentals()
            # Сворачивание оставляет окно в панели задач и Alt-Tab: withdraw() не вызывается
            withdraw_calls = []
            tray_calls = []
            original_withdraw = window.withdraw
            original_setup_tray = window._setup_tray
            window.withdraw = lambda: withdraw_calls.append("withdraw")
            window._setup_tray = lambda: tray_calls.append("tray") or True
            window.settings.set("minimize_to_tray", True)
            self.assertTrue(window._minimize_to_tray())
            self.assertEqual(tray_calls, ["tray"])
            self.assertEqual(withdraw_calls, [])
            window.withdraw = original_withdraw
            window._setup_tray = original_setup_tray

            # Закрытие окна крестиком всегда завершает приложение, даже если включён трей
            original_close = window.on_close
            closed = []
            window.s_minimize_tray.set(True)
            window.on_close = lambda: closed.append("closed")
            window._on_window_close()
            self.assertEqual(closed, ["closed"])
            window.on_close = original_close
            window.update()
        finally:
            if window is not None:
                try:
                    window.on_close()
                except Exception:  # noqa: BLE001
                    pass
            mb.showinfo = old_info
            mb.showwarning = old_warn
            app.autostart_mod.is_autostart_enabled = old_is
            app.autostart_mod.set_autostart = old_set
            app.DATA_DIR, app.CONFIG_PATH, app.DB_PATH, app.LOG_PATH = old_paths
            tmp.cleanup()


if __name__ == "__main__":
    unittest.main()
