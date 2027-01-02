# -*- coding: utf-8 -*-
"""FunPay 1.6 beta — приложение для автоматизации продаж на FunPay.

Запуск: FunPay.exe (собранная версия), python app.py или start.bat. Интерфейс на
русском, данные хранятся локально в папке data рядом с приложением. Золотой
ключ и пароли шифруются Windows DPAPI.
"""
import os
import queue
import shutil
import sys
import threading
import time
import tkinter as tk
import traceback
import webbrowser
from datetime import datetime
from tkinter import ttk, messagebox, filedialog, simpledialog

from core.paths import resolve_base_dir

BASE_DIR = resolve_base_dir(getattr(sys, "frozen", False), sys.executable, __file__)
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from core.version import APP_TITLE, APP_VERSION
from core.settings import Settings
from core.storage import (
    AccountStorage, STATUS_FREE, STATUS_SOLD, STATUS_RESERVED, STATUS_REFUNDED,
    STATUS_RENTED, STATUS_CHECK, STATUS_PROBLEM,
    RENTAL_ACTIVE, RENTAL_RETURNED, RENTAL_EXPIRED, RENTAL_REFUNDED,
)
from core.logger import EventLog, archive_previous_log
from core.importer import (
    parse_text_records, parse_csv_records_with_lot, parse_csv_records_with_lot_cost,
    read_text_file, export_csv, export_csv_safe, parse_mafile,
    find_account_details_for_login,
)
from core.engine import (
    FunPayEngine, parse_time_hhmm, parse_rental_plans, parse_duration_minutes,
    parse_review_bonus_rules, format_ts, format_duration_minutes,
    render_delivery_preview,
)
from core.steamguard import generate_steam_guard_code
from core.notifications import validate_lolka_webhook_url, send_lolka_webhook
from core import autostart as autostart_mod
from core import updater as updater_mod
from core import theme
from core import withdrawal as withdrawal_mod
from core import vault as vault_mod
from core import secrets as secrets_mod
from core import lots as lots_mod
from core import warehouse_backup as warehouse_backup_mod

DATA_DIR = os.path.join(BASE_DIR, "data")
CONFIG_PATH = os.path.join(DATA_DIR, "config.json")
DB_PATH = os.path.join(DATA_DIR, "accounts.db")
LOG_PATH = os.path.join(DATA_DIR, "app.log")
ERROR_LOG_PATH = os.path.join(DATA_DIR, "error.log")


def append_error_log(message: str) -> None:
    """Дописывает аварийную ошибку в data/error.log (не роняет приложение)."""
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        with open(ERROR_LOG_PATH, "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {str(message).rstrip()}\n")
    except Exception:  # noqa: BLE001
        pass


def install_error_handlers() -> None:
    def handle(exc_type, exc_value, tb):
        try:
            append_error_log("".join(traceback.format_exception(exc_type, exc_value, tb)))
        except Exception:  # noqa: BLE001
            pass

    sys.excepthook = handle

    def thread_handle(args):
        try:
            append_error_log("".join(traceback.format_exception(
                args.exc_type, args.exc_value, args.exc_traceback)))
        except Exception:  # noqa: BLE001
            pass

    threading.excepthook = thread_handle


class FunPayBotApp(tk.Tk):
    """Главное окно приложения."""

    def __init__(self):
        super().__init__()
        os.makedirs(DATA_DIR, exist_ok=True)
        self.vault = None
        self._vault_unlock_mode = ""
        self._vault_startup_warning = ""
        self._init_vault()
        self.settings = Settings(CONFIG_PATH)
        theme.apply(self, self.settings.get("theme") or "light")
        self.title(f"{APP_TITLE} — автоматизация продаж")
        self.geometry("1120x860")
        self.minsize(960, 700)
        self.storage = AccountStorage(DB_PATH)
        archive_previous_log(LOG_PATH)
        self.log = EventLog(LOG_PATH)
        if self.vault is not None:
            if self._vault_unlock_mode == "hosting":
                self.log.info("Vault разблокирован ключом хостинга (AES-256-GCM)")
            elif self._vault_unlock_mode == "auto":
                self.log.info("Vault разблокирован автоматически для текущего ПК и загрузки")
            else:
                self.log.info("Vault разблокирован мастер-паролем (AES-256-GCM)")
        if getattr(self, "_vault_startup_warning", ""):
            self.log.warn(self._vault_startup_warning)
            append_error_log(self._vault_startup_warning)
        decrypt_failures = list(getattr(self.settings, "decrypt_failures", []) or [])
        if decrypt_failures:
            warning = (
                "Настройки: не удалось расшифровать секретные поля ("
                + ", ".join(decrypt_failures)
                + "). Исходные шифрованные значения сохранены до ввода новых.")
            self.log.warn(warning)
            append_error_log(warning)
        if self.vault is not None and self.vault.is_unlocked:
            self._migrate_secrets_on_startup()
        self.engine = FunPayEngine(self.settings, self.storage, self.log)
        self._ui_queue = queue.Queue()
        self._test_results = queue.Queue()
        self._withdraw_results = queue.Queue()
        self._lot_price_results = queue.Queue()
        self._lolka_results = queue.Queue()
        self._update_results = queue.Queue()
        self._update_busy = False
        self._check_progress_total = 0
        self._check_progress_done = 0
        self._tray_icon = None
        self._force_exit = False
        self._handling_unmap = False
        self._poll_count = 0
        self._poll_after = None
        self._vault_prompt_after = None
        self._make_backups()

        self._build_top()
        self._build_tabs()
        theme.style_text_widgets(self)
        self._refresh_accounts()
        self._load_settings_to_form()
        self._refresh_funpay_account_label()
        self._refresh_orders()
        self._refresh_rentals()
        self.log.info(f"{APP_TITLE}: приложение запущено")
        updater_mod.write_health_marker(BASE_DIR, APP_VERSION)
        self.protocol("WM_DELETE_WINDOW", self._on_window_close)
        self.bind("<Unmap>", self._on_window_unmap, add="+")
        self._poll_after = self.after(300, self._poll_log)
        if (getattr(sys, "frozen", False) and self.vault is None
                and not bool(self.settings.get("vault_setup_offered"))):
            self._vault_prompt_after = self.after(1200, self._offer_vault_setup)
        if getattr(sys, "frozen", False) and bool(self.settings.get("check_updates_on_startup")):
            self.after(2000, lambda: self.on_check_updates(silent=True))

    # ---------- Vault / защита секретов ----------
    @staticmethod
    def _vault_file_path() -> str:
        return os.path.join(DATA_DIR, "vault.json")

    def _prompt_vault_password(self, vault) -> bool:
        attempts = 0
        while attempts < 5:
            password = simpledialog.askstring(
                "FunPay — разблокировка",
                "Введите мастер-пароль для расшифровки данных:",
                show="*", parent=self)
            if password is None:
                return False
            try:
                vault.unlock_with_password(password)
                return True
            except Exception as exc:  # noqa: BLE001
                attempts += 1
                if attempts >= 5:
                    messagebox.showerror(
                        "Защита данных",
                        f"Не удалось разблокировать хранилище: {exc}", parent=self)
                    return False
                time.sleep(min(attempts, 2))
                messagebox.showerror("Защита данных", str(exc), parent=self)
        return False

    def _init_vault(self):
        path = self._vault_file_path()
        secrets_mod.set_vault(None)
        if not os.path.isfile(path):
            return
        try:
            vault = vault_mod.Vault(path)
        except Exception as exc:  # noqa: BLE001
            append_error_log(f"Vault: ошибка загрузки: {exc}")
            messagebox.showerror("Защита данных", f"Не удалось открыть vault:\n{exc}")
            try:
                self.destroy()
            except Exception:  # noqa: BLE001
                pass
            raise SystemExit(1) from exc

        try:
            hosting_key = vault_mod.load_hosting_key_from_env()
        except Exception as exc:  # noqa: BLE001
            append_error_log(f"Vault: ключ хостинга из окружения не загружен: {exc}")
            self._remember_vault_startup_warning(
                f"Ключ хостинга из окружения не загружен: {exc}. "
                "Продолжена разблокировка без ключа хостинга.")
            hosting_key = None

        if hosting_key is not None:
            try:
                vault.unlock_with_hosting_key(hosting_key)
                self.vault = vault
                self._vault_unlock_mode = "hosting"
                secrets_mod.set_vault(vault)
                return
            except Exception as exc:  # noqa: BLE001
                append_error_log(f"Vault: ключ хостинга не подошёл: {exc}")
                self._remember_vault_startup_warning(
                    f"Не удалось разблокировать vault ключом хостинга: {exc}. "
                    "Продолжена разблокировка мастер-паролем.")

        try:
            if vault.try_auto_unlock():
                self.vault = vault
                self._vault_unlock_mode = "auto"
                secrets_mod.set_vault(vault)
                return
        except Exception as exc:  # noqa: BLE001
            append_error_log(f"Vault: авторасблокировка не выполнена: {exc}")

        self.withdraw()
        try:
            unlocked = self._prompt_vault_password(vault)
        finally:
            pass
        if not unlocked:
            try:
                self.destroy()
            except Exception:  # noqa: BLE001
                pass
            raise SystemExit(0)
        self.vault = vault
        self._vault_unlock_mode = "password"
        secrets_mod.set_vault(vault)
        if getattr(vault, "last_warning", ""):
            self._remember_vault_startup_warning(vault.last_warning)
            append_error_log(f"Vault: {vault.last_warning}")
        try:
            self.deiconify()
        except Exception:  # noqa: BLE001
            pass

    def _remember_vault_startup_warning(self, message: str):
        existing = getattr(self, "_vault_startup_warning", "")
        self._vault_startup_warning = f"{existing}; {message}" if existing else message

    def _migrate_secrets_on_startup(self):
        """Повторно переносит оставшиеся DPAPI-секреты в разблокированный vault."""
        try:
            migrated = self.storage.reencrypt_secrets()
            errors = list(getattr(self.storage, "last_migration_errors", []) or [])
            if migrated:
                self.log.info(f"Секреты аккаунтов перешифрованы в vault: {migrated}")
            if errors:
                message = (
                    "Не все секреты аккаунтов удалось перешифровать в vault: "
                    + "; ".join(errors[:5]))
                append_error_log(message)
                self.log.warn(message)
            self.settings.save()
        except Exception as exc:  # noqa: BLE001
            append_error_log(f"Миграция секретов в vault при запуске: {exc}")
            self.log.warn(f"Миграция секретов в vault при запуске не выполнена: {exc}")

    # ---------- Резервные копии ----------
    BACKUP_PREFIXES = ("accounts-", "config-", "vault-")

    @classmethod
    def _rotate_backups(cls, backup_dir: str, keep: int = 10):
        """Оставляет не больше `keep` последних копий каждого типа."""
        try:
            names = os.listdir(backup_dir)
        except OSError:
            return
        for prefix in cls.BACKUP_PREFIXES:
            group = sorted(name for name in names if name.startswith(prefix))
            if len(group) <= keep:
                continue
            for old in group[:-keep]:
                try:
                    os.remove(os.path.join(backup_dir, old))
                except OSError:
                    pass

    def _make_backups(self):
        try:
            backup_dir = os.path.join(DATA_DIR, "backups")
            os.makedirs(backup_dir, exist_ok=True)
            try:
                self.storage.checkpoint()
            except Exception as exc:  # noqa: BLE001
                self.log.warn(f"Резервные копии: не удалось сбросить WAL: {exc}")
            stamp = time.strftime("%Y%m%d-%H%M%S")
            for src, prefix, ext in ((CONFIG_PATH, "config", ".json"),
                                     (DB_PATH, "accounts", ".db"),
                                     (self._vault_file_path(), "vault", ".json")):
                if os.path.isfile(src):
                    shutil.copy2(src, os.path.join(backup_dir, f"{prefix}-{stamp}{ext}"))
            self._rotate_backups(backup_dir, keep=10)
        except Exception as exc:  # noqa: BLE001
            append_error_log(f"Резервные копии: {exc}")
            try:
                self.log.warn(f"Резервные копии: {exc}")
            except Exception:  # noqa: BLE001
                pass

    # ---------- Привязанный аккаунт FunPay ----------
    def _funpay_account_label(self) -> str:
        name = str(self.settings.get("funpay_account") or "").strip()
        return f"Привязан аккаунт: {name}" if name else "Привязан аккаунт: не проверен"

    def _refresh_funpay_account_label(self):
        if not hasattr(self, "funpay_account_var"):
            return
        text = self._funpay_account_label()
        if self.funpay_account_var.get() != text:
            self.funpay_account_var.set(text)

    def _set_funpay_account(self, name):
        name = str(name or "").strip()
        if name and self.settings.get("funpay_account") != name:
            self.settings.set("funpay_account", name)
        self._refresh_funpay_account_label()

    # ---------- Верхняя панель ----------
    def _build_top(self):
        bar = ttk.Frame(self, style="Header.TFrame", padding=(16, 10))
        bar.pack(fill=tk.X)
        brand = ttk.Frame(bar, style="Header.TFrame")
        brand.pack(side=tk.LEFT)
        badge = tk.Canvas(brand, width=34, height=34, bg=theme.HEADER_BG,
                          highlightthickness=0)
        badge.create_rectangle(2, 2, 32, 32, fill=theme.ACCENT, outline="")
        badge.create_text(17, 17, text="Z", fill=theme.ON_ACCENT,
                          font=(theme.FONT, 16, "bold"))
        badge._theme_role = "brand_badge"
        self.brand_badge = badge
        badge.pack(side=tk.LEFT, padx=(0, 8))
        ttk.Label(brand, text="FunPay", style="Brand.TLabel").pack(side=tk.LEFT)
        ttk.Label(brand, text=APP_VERSION, style="BrandAccent.TLabel").pack(
            side=tk.LEFT, padx=(6, 0))
        self.btn_start = ttk.Button(bar, text="▶ Старт", command=self.on_start,
                                    style="Accent.TButton")
        self.btn_start.pack(side=tk.LEFT, padx=(16, 4))
        self.btn_stop = ttk.Button(bar, text="■ Стоп", command=self.on_stop,
                                   state=tk.DISABLED, style="Danger.TButton")
        self.btn_stop.pack(side=tk.LEFT, padx=4)
        self.status_var = tk.StringVar(value="Движок остановлен")
        ttk.Label(bar, textvariable=self.status_var, style="Status.TLabel").pack(
            side=tk.LEFT, padx=12)
        ttk.Label(bar, text=f"v{APP_VERSION}", style="MutedHeader.TLabel").pack(
            side=tk.RIGHT, padx=6)
        self.btn_update = ttk.Button(bar, text="Обновления", command=self.on_check_updates,
                                     style="Ghost.TButton")
        self.btn_update.pack(side=tk.RIGHT, padx=6)
        self.theme_toggle_var = tk.StringVar(value=self._theme_button_text())
        self.btn_theme = ttk.Button(bar, textvariable=self.theme_toggle_var,
                                    command=self.on_toggle_light_dark,
                                    style="Ghost.TButton")
        self.btn_theme.pack(side=tk.RIGHT, padx=6)

    # ---------- Темы оформления ----------
    def _theme_button_text(self) -> str:
        return f"Тема: {theme.theme_label(theme.current_theme_id())}"

    def _update_theme_controls(self):
        if hasattr(self, "theme_toggle_var"):
            self.theme_toggle_var.set(self._theme_button_text())
        if hasattr(self, "s_theme"):
            label = theme.theme_label(theme.current_theme_id())
            if self.s_theme.get() != label:
                self.s_theme.set(label)

    def _apply_theme(self, theme_id, persist=False):
        applied = theme.apply(self, theme_id)
        self._update_theme_controls()
        if persist:
            self.settings.set("theme", applied)
        return applied

    def on_toggle_light_dark(self):
        current = theme.current_theme_id()
        target = "dark" if current == "light" else "light"
        self._apply_theme(target, persist=True)

    def _on_theme_selected(self, _event=None):
        selected = theme.theme_id_for_label(self.s_theme.get())
        if selected and selected != theme.current_theme_id():
            self._apply_theme(selected, persist=False)

    def _build_tabs(self):
        self.notebook = ttk.Notebook(self)
        self.notebook.pack(fill=tk.BOTH, expand=True, padx=8, pady=(0, 8))
        self.tab_accounts = ttk.Frame(self.notebook, padding=8)
        self.tab_rentals = ttk.Frame(self.notebook, padding=8)
        self.tab_orders = ttk.Frame(self.notebook, padding=8)
        self.tab_settings = ttk.Frame(self.notebook, padding=8)
        self.tab_log = ttk.Frame(self.notebook, padding=8)
        self.notebook.add(self.tab_accounts, text="Аккаунты")
        self.notebook.add(self.tab_rentals, text="Аренды")
        self.notebook.add(self.tab_orders, text="Заказы и статистика")
        self.notebook.add(self.tab_settings, text="Настройки")
        self.notebook.add(self.tab_log, text="Журнал")
        self._build_accounts_tab()
        self._build_rentals_tab()
        self._build_orders_tab()
        self._build_settings_tab()
        self._build_log_tab()
        self.notebook.bind("<<NotebookTabChanged>>", self._on_tab_changed)

    def _on_tab_changed(self, _event=None):
        try:
            selected = self.notebook.select()
            if selected != str(self.tab_accounts):
                self._cancel_accounts_resize()
            if selected != str(self.tab_settings):
                self._cancel_settings_resize()
            if selected == str(self.tab_orders):
                self._refresh_orders()
            elif selected == str(self.tab_rentals):
                self._refresh_rentals()
            elif selected == str(self.tab_accounts):
                self._fit_accounts_body()
                self._refresh_accounts()
        except Exception:  # noqa: BLE001
            pass

    # ---------- Плавное изменение размера вкладки «Настройки» ----------
    def _restore_settings_view(self):
        self._settings_resizing = False
        self._window_resizing = False
        try:
            if hasattr(self, "settings_resize_placeholder"):
                self.settings_resize_placeholder.pack_forget()
            if hasattr(self, "settings_body") and not self.settings_body.winfo_manager():
                self.settings_body.pack(fill=tk.BOTH, expand=True)
        except Exception:  # noqa: BLE001
            pass

    def _cancel_settings_resize(self, reset_fit=True):
        if getattr(self, "_settings_resize_after", None) is not None:
            try:
                self.after_cancel(self._settings_resize_after)
            except Exception:  # noqa: BLE001
                pass
            self._settings_resize_after = None
        self._restore_settings_view()
        if reset_fit:
            self._settings_body_fitted = False
            self._settings_last_size = None

    def _ensure_settings_visible(self):
        if hasattr(self, "settings_body") and self.notebook.select() == str(self.tab_settings):
            self._cancel_settings_resize(reset_fit=False)

    def _on_settings_frame_configure(self, event):
        if event.widget is not self.tab_settings or event.width < 10 or event.height < 10:
            return
        if self.notebook.select() != str(self.tab_settings):
            self._settings_body_fitted = False
            self._settings_last_size = None
            return
        size = (event.width, event.height)
        if not self._settings_body_fitted:
            self._settings_body_fitted = True
            self._settings_last_size = size
            self._restore_settings_view()
            return
        if size == self._settings_last_size:
            return
        self._settings_last_size = size
        if not self._settings_resizing:
            self._settings_resizing = True
            self._window_resizing = True
            try:
                self.settings_body.pack_forget()
                self.settings_resize_placeholder.pack(expand=True)
            except Exception:  # noqa: BLE001
                pass
        if self._settings_resize_after is not None:
            try:
                self.after_cancel(self._settings_resize_after)
            except Exception:  # noqa: BLE001
                pass
        self._settings_resize_after = self.after(180, self._finish_settings_resize)

    def _finish_settings_resize(self):
        self._settings_resize_after = None
        self._restore_settings_view()
        try:
            self._settings_last_size = (self.tab_settings.winfo_width(),
                                        self.tab_settings.winfo_height())
        except Exception:  # noqa: BLE001
            pass

    # ---------- Плавное изменение размера вкладки «Аккаунты» ----------
    def _cancel_accounts_resize(self):
        if getattr(self, "_accounts_resize_after", None) is not None:
            try:
                self.after_cancel(self._accounts_resize_after)
            except Exception:  # noqa: BLE001
                pass
            self._accounts_resize_after = None
        self._window_resizing = False
        if hasattr(self, "accounts_resize_placeholder"):
            try:
                self.accounts_resize_placeholder.place_forget()
            except Exception:  # noqa: BLE001
                pass
        if hasattr(self, "accounts_body"):
            self._accounts_body_fitted = False

    def _on_accounts_frame_configure(self, event):
        if event.widget is not self.tab_accounts or event.width < 10 or event.height < 10:
            return
        if self.notebook.select() != str(self.tab_accounts):
            self._accounts_body_fitted = False
            return
        if not self._accounts_body_fitted:
            self.accounts_body.place_configure(x=0, y=0, width=event.width, height=event.height)
            self._accounts_body_fitted = True
            return
        try:
            info = self.accounts_body.place_info()
            old_size = (int(info.get("width", 0)), int(info.get("height", 0)))
        except (TypeError, ValueError):
            old_size = (0, 0)
        if old_size == (event.width, event.height) and not self._window_resizing:
            return
        # Во время изменения размера прячем тяжёлую вкладку и показываем
        # лёгкую заглушку. Полная отрисовка выполняется один раз после остановки.
        self._window_resizing = True
        try:
            self.accounts_body.place_forget()
            self.accounts_resize_placeholder.place(relx=0.5, rely=0.5, anchor="center")
        except Exception:  # noqa: BLE001
            pass
        if self._accounts_resize_after is not None:
            try:
                self.after_cancel(self._accounts_resize_after)
            except Exception:  # noqa: BLE001
                pass
        self._accounts_resize_after = self.after(180, self._fit_accounts_body)

    def _fit_accounts_body(self):
        self._accounts_resize_after = None
        self._window_resizing = False
        if not hasattr(self, "accounts_body") or not hasattr(self, "tab_accounts"):
            return
        try:
            if hasattr(self, "accounts_resize_placeholder"):
                self.accounts_resize_placeholder.place_forget()
            width = self.tab_accounts.winfo_width()
            height = self.tab_accounts.winfo_height()
            if width > 1 and height > 1:
                self.accounts_body.place(x=0, y=0, width=width, height=height)
                self._accounts_body_fitted = True
        except Exception:  # noqa: BLE001
            pass

    # ---------- Вкладка «Аккаунты» ----------
    def _build_accounts_tab(self):
        # Содержимое вкладки живёт в отдельном фрейме с фиксированным размером:
        # во время перетаскивания границ окна его размер не меняется, поэтому
        # Tkinter не перерисовывает десятки виджетов на каждом шаге resize.
        self.accounts_body = ttk.Frame(self.tab_accounts)
        self.accounts_body.place(x=0, y=0, width=1, height=1)
        self.accounts_resize_placeholder = ttk.Label(
            self.tab_accounts, text="Изменение размера…", foreground=theme.MUTED)
        self._accounts_body_fitted = False
        self._accounts_resize_after = None
        self._window_resizing = False
        parent = self.accounts_body
        self.tab_accounts.bind("<Configure>", self._on_accounts_frame_configure, add="+")

        form = ttk.LabelFrame(parent, text="Добавить аккаунт", padding=8)
        form.pack(fill=tk.X)
        self.v_lot = tk.StringVar()
        self.v_login = tk.StringVar()
        self.v_password = tk.StringVar()
        self.v_secret = tk.StringVar()
        self.v_email = tk.StringVar()
        self.v_email_password = tk.StringVar()
        self.v_backup = tk.StringVar()
        self.v_region = tk.StringVar()
        self.v_note = tk.StringVar()
        self.v_cost = tk.StringVar()

        ttk.Label(form, text="Ключ лота / ID / часть названия:").grid(row=0, column=0, sticky="w", pady=2)
        ttk.Entry(form, textvariable=self.v_lot, width=76).grid(
            row=0, column=1, columnspan=3, sticky="we", padx=6, pady=2)
        pairs = [
            (1, "Логин:", self.v_login, "", "Пароль:", self.v_password, "*"),
            (2, "Steam Guard секрет (base64):", self.v_secret, "",
             "Почта (необязательно):", self.v_email, ""),
            (3, "Пароль почты (необязательно):", self.v_email_password, "*",
             "Резервные коды:", self.v_backup, ""),
            (4, "Регион (необязательно):", self.v_region, "",
             "Заметка:", self.v_note, ""),
        ]
        for row, label1, var1, show1, label2, var2, show2 in pairs:
            ttk.Label(form, text=label1).grid(row=row, column=0, sticky="w", pady=2)
            ttk.Entry(form, textvariable=var1, width=30, show=show1).grid(
                row=row, column=1, sticky="we", padx=6, pady=2)
            ttk.Label(form, text=label2).grid(row=row, column=2, sticky="w", pady=2)
            ttk.Entry(form, textvariable=var2, width=30, show=show2).grid(
                row=row, column=3, sticky="we", padx=6, pady=2)
        form.columnconfigure(1, weight=1)
        form.columnconfigure(3, weight=1)

        ttk.Label(form, text="Цена закупки (необязательно):").grid(
            row=5, column=0, sticky="w", pady=2)
        ttk.Entry(form, textvariable=self.v_cost, width=30).grid(
            row=5, column=1, sticky="we", padx=6, pady=2)

        btns = ttk.Frame(form)
        btns.grid(row=6, column=0, columnspan=4, sticky="w", pady=6)
        ttk.Button(btns, text="Добавить", command=self.on_add_account).pack(side=tk.LEFT, padx=2)
        ttk.Button(btns, text="Импорт из текста", command=self.on_import_text).pack(side=tk.LEFT, padx=2)
        ttk.Button(btns, text="Импорт из CSV", command=self.on_import_csv).pack(side=tk.LEFT, padx=2)
        ttk.Button(btns, text="Импорт maFile", command=self.on_import_mafile).pack(side=tk.LEFT, padx=2)

        search_frame = ttk.Frame(parent, padding=(0, 8))
        search_frame.pack(fill=tk.X)
        ttk.Label(search_frame, text="Поиск:").pack(side=tk.LEFT)
        self.v_search = tk.StringVar()
        ent = ttk.Entry(search_frame, textvariable=self.v_search, width=22)
        ent.pack(side=tk.LEFT, padx=4)
        ent.bind("<KeyRelease>", self._on_search_key)
        ttk.Label(search_frame, text="Статус:").pack(side=tk.LEFT)
        self.v_filter_status = tk.StringVar(value="Все статусы")
        self.cmb_filter_status = ttk.Combobox(
            search_frame, textvariable=self.v_filter_status, width=15, state="readonly",
            values=["Все статусы", STATUS_FREE, STATUS_RESERVED, STATUS_SOLD, STATUS_REFUNDED,
                    STATUS_RENTED, STATUS_CHECK, STATUS_PROBLEM])
        self.cmb_filter_status.pack(side=tk.LEFT, padx=3)
        self.cmb_filter_status.bind("<<ComboboxSelected>>", lambda e: self._refresh_accounts())
        ttk.Label(search_frame, text="Лот:").pack(side=tk.LEFT, padx=(3, 0))
        self.v_filter_lot = tk.StringVar(value="Все лоты")
        self.cmb_filter_lot = ttk.Combobox(search_frame, textvariable=self.v_filter_lot,
                                           values=["Все лоты"], width=14, state="readonly")
        self.cmb_filter_lot.pack(side=tk.LEFT, padx=3)
        self.cmb_filter_lot.bind("<<ComboboxSelected>>", lambda e: self._refresh_accounts())
        ttk.Button(search_frame, text="Обновить", command=self._refresh_accounts).pack(side=tk.LEFT, padx=3)
        ttk.Button(search_frame, text="Удалить выбранные", command=self.on_delete_account).pack(side=tk.RIGHT)

        ops_frame = ttk.Frame(parent, padding=(0, 2))
        ops_frame.pack(fill=tk.X)
        ttk.Button(ops_frame, text="Вернуть в продажу", command=self.on_return_to_sale).pack(side=tk.LEFT, padx=2)
        ttk.Button(ops_frame, text="Изменить статус", command=self.on_bulk_status).pack(side=tk.LEFT, padx=2)
        ttk.Button(ops_frame, text="Сменить лот", command=self.on_bulk_lot).pack(side=tk.LEFT, padx=2)
        ttk.Button(ops_frame, text="Удалить проданные", command=self.on_delete_sold).pack(side=tk.LEFT, padx=2)
        ops_frame2 = ttk.Frame(parent, padding=(0, 2))
        ops_frame2.pack(fill=tk.X)
        ttk.Button(ops_frame2, text="Экспорт без паролей", command=self.on_export_csv_safe).pack(side=tk.LEFT, padx=2)
        ttk.Button(ops_frame2, text="Экспорт CSV", command=self.on_export_csv).pack(side=tk.LEFT, padx=2)
        ttk.Button(ops_frame2, text="Проверить свободные", command=self.on_check_free_accounts).pack(side=tk.LEFT, padx=2)
        ttk.Button(ops_frame2, text="Проверить дубли", command=self.on_check_duplicates).pack(side=tk.LEFT, padx=2)
        ttk.Button(ops_frame2, text="Резервная копия", command=self.on_backup_warehouse).pack(side=tk.LEFT, padx=2)
        ttk.Button(ops_frame2, text="Восстановить", command=self.on_restore_warehouse).pack(side=tk.LEFT, padx=2)
        self.check_progress_var = tk.StringVar(value="")
        ttk.Label(ops_frame2, textvariable=self.check_progress_var, foreground=theme.MUTED).pack(side=tk.RIGHT, padx=4)

        self.stock_var = tk.StringVar(value="Остатки: склад пуст")
        ttk.Label(parent, textvariable=self.stock_var, wraplength=980,
                  foreground=theme.TEXT).pack(anchor="w", pady=(4, 2))

        # Таблица и карточка в вертикальном PanedWindow: границу между ними
        # можно перетаскивать мышью, меняя высоту таблицы.
        self.accounts_paned = ttk.Panedwindow(parent, orient=tk.VERTICAL)
        self.accounts_paned.pack(fill=tk.BOTH, expand=True, pady=(4, 0))
        tree_frame = ttk.Frame(self.accounts_paned)
        self.accounts_paned.add(tree_frame, weight=1)

        columns = ("id", "lot_key", "login", "email", "sg", "status", "note")
        self.tree = ttk.Treeview(tree_frame, columns=columns, show="headings", height=6,
                                 selectmode="extended")
        headers = {"id": "ID", "lot_key": "Ключ лота", "login": "Логин",
                   "email": "Почта", "sg": "Steam Guard", "status": "Статус", "note": "Заметка"}
        self._account_headers = headers
        self._account_sort_col = "id"
        self._account_sort_rev = False
        self._search_after = None
        widths = {"id": 45, "lot_key": 130, "login": 150, "email": 160, "sg": 95,
                  "status": 105, "note": 180}
        for col in columns:
            self.tree.heading(col, text=headers[col],
                              command=lambda c=col: self._sort_accounts(c))
            self.tree.column(col, width=widths[col], anchor="w")
        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.tree.bind("<<TreeviewSelect>>", lambda e: self._update_account_card())
        self.tree.bind("<Button-3>", self._on_account_context_menu)
        self.tree.bind("<Double-1>", self._on_account_double_click)
        self.tree.bind("<Control-c>", self._on_tree_copy_login)
        self.tree.bind("<Control-Shift-c>", self._on_tree_copy_password)
        self.tree.bind("<Control-g>", self._on_tree_copy_guard)
        self.tree.bind("<F2>", self._on_tree_edit)
        scroll = ttk.Scrollbar(tree_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side=tk.RIGHT, fill=tk.Y)

        # Карточка выбранного аккаунта
        self.show_password_var = tk.BooleanVar(value=False)
        self.card_vars = {
            "title": tk.StringVar(value="Выберите аккаунт в списке"),
            "login": tk.StringVar(), "password": tk.StringVar(),
            "email": tk.StringVar(), "sg": tk.StringVar(),
            "status": tk.StringVar(), "check": tk.StringVar(),
            "rent": tk.StringVar(), "cost": tk.StringVar(),
        }
        card = ttk.LabelFrame(self.accounts_paned, text="Карточка аккаунта", padding=6)
        self.accounts_paned.add(card, weight=0)
        card_rows = [
            ("title", "ID / лот:"), ("login", "Логин:"), ("password", "Пароль:"),
            ("email", "Почта:"), ("sg", "Steam Guard:"), ("status", "Статус:"),
            ("check", "Проверка:"), ("rent", "Аренда:"), ("cost", "Цена закупки:"),
        ]
        for row, (key, label) in enumerate(card_rows):
            ttk.Label(card, text=label).grid(row=row, column=0, sticky="w", padx=(0, 4), pady=1)
            ttk.Label(card, textvariable=self.card_vars[key]).grid(
                row=row, column=1, sticky="w", pady=1)
        ttk.Checkbutton(card, text="Показать пароль", variable=self.show_password_var,
                        command=self._update_account_card).grid(
            row=2, column=2, sticky="w", padx=12)
        card_btns = ttk.Frame(card)
        card_btns.grid(row=len(card_rows), column=0, columnspan=3, sticky="w", pady=(4, 0))
        ttk.Button(card_btns, text="Проверить сейчас",
                   command=lambda: self.on_check_account(False)).pack(side=tk.LEFT, padx=2)
        ttk.Button(card_btns, text="Сменить пароль",
                   command=lambda: self.on_check_account(True)).pack(side=tk.LEFT, padx=2)
        ttk.Button(card_btns, text="Отметить проверенным",
                   command=self.on_mark_verified).pack(side=tk.LEFT, padx=2)
        ttk.Button(card_btns, text="Редактировать",
                   command=self.on_edit_account).pack(side=tk.LEFT, padx=2)
        card_copy_btns = ttk.Frame(card)
        card_copy_btns.grid(row=len(card_rows) + 1, column=0, columnspan=3, sticky="w", pady=(4, 0))
        ttk.Button(card_copy_btns, text="Копировать логин",
                   command=lambda: self.on_copy_account_field("login")).pack(side=tk.LEFT, padx=2)
        ttk.Button(card_copy_btns, text="Копировать пароль",
                   command=lambda: self.on_copy_account_field("password")).pack(side=tk.LEFT, padx=2)
        ttk.Button(card_copy_btns, text="Копировать Steam Guard",
                   command=lambda: self.on_copy_account_field("steam_guard")).pack(side=tk.LEFT, padx=2)

    def _clear_account_form(self):
        for var in (self.v_lot, self.v_login, self.v_password, self.v_secret,
                    self.v_email, self.v_email_password, self.v_backup,
                    self.v_region, self.v_note, self.v_cost):
            var.set("")

    def on_add_account(self):
        lot_key = self.v_lot.get().strip()
        login = self.v_login.get().strip()
        password = self.v_password.get()
        if not lot_key or not login or not password:
            messagebox.showwarning("Не хватает данных", "Заполните ключ лота (ID/название), логин и пароль.")
            return
        try:
            purchase_cost = float(self.v_cost.get().strip().replace(",", ".") or 0)
            if purchase_cost < 0:
                raise ValueError
        except ValueError:
            messagebox.showwarning("Не хватает данных", "Цена закупки должна быть числом (0 или больше).")
            return
        self.storage.add(
            lot_key, login, password, self.v_secret.get().strip(), self.v_note.get().strip(),
            email=self.v_email.get().strip(), email_password=self.v_email_password.get(),
            backup_codes=self.v_backup.get().strip(), region=self.v_region.get().strip(),
            purchase_cost=purchase_cost,
        )
        self.log.info(f"Добавлен аккаунт: {login} (лот: {lot_key})")
        self._clear_account_form()
        self._refresh_accounts()

    def on_import_text(self):
        win = tk.Toplevel(self)
        win.configure(bg=theme.BG)
        win.title("Импорт из текста")
        win.geometry("640x460")
        ttk.Label(win, padding=8,
                  text="Ключ лота для всех импортируемых аккаунтов:").pack(anchor="w")
        lot_var = tk.StringVar(value=self.v_lot.get())
        ttk.Entry(win, textvariable=lot_var, width=50).pack(padx=8, anchor="w")
        ttk.Label(
            win, padding=8,
            text="По одной строке: логин;пароль;секрет;почта;пароль_почты;резервные_коды;регион\n"
                 "(обязательны только логин и пароль, остальное можно не указывать)",
        ).pack(anchor="w")
        txt = tk.Text(win, height=14)
        txt.pack(fill=tk.BOTH, expand=True, padx=8, pady=4)

        def do_import():
            lot_key = lot_var.get().strip()
            if not lot_key:
                messagebox.showwarning("Внимание", "Укажите ключ лота.", parent=win)
                return
            rows = parse_text_records(txt.get("1.0", tk.END))
            if not rows:
                messagebox.showwarning("Внимание", "Не найдено ни одной корректной строки.", parent=win)
                return
            added, skipped = self.storage.add_many_unique(lot_key, rows)
            self.log.info(
                f"Импортировано из текста: добавлено {added}, пропущено дублей {skipped} (лот: {lot_key})"
            )
            self._refresh_accounts()
            win.destroy()

        ttk.Button(win, text="Импортировать", command=do_import).pack(pady=6)

    def on_import_csv(self):
        path = filedialog.askopenfilename(title="Выберите CSV-файл",
                                          filetypes=[("CSV файлы", "*.csv"), ("Все файлы", "*.*")])
        if not path:
            return
        try:
            text = read_text_file(path)
            rows, csv_lot = parse_csv_records_with_lot_cost(text)
            lot_key = (csv_lot or self.v_lot.get()).strip()
            if not lot_key:
                messagebox.showwarning(
                    "Внимание",
                    "В CSV нет столбца lot_key — укажите ключ лота в поле добавления аккаунта.",
                )
                return
            if not rows:
                messagebox.showwarning("Внимание", "В CSV не найдено строк с логином и паролем.")
                return
            added, skipped = self.storage.add_many_unique(lot_key, rows)
            self.log.info(
                f"Импортировано из CSV: добавлено {added}, пропущено дублей {skipped} (лот: {lot_key})"
            )
            self._refresh_accounts()
        except Exception as exc:  # noqa: BLE001
            self.log.error(f"Ошибка импорта CSV: {exc}")
            messagebox.showerror("Ошибка", f"Не удалось импортировать CSV:\n{exc}")

    def _refresh_accounts(self):
        if getattr(self, "_window_resizing", False):
            return
        existing = {
            iid: tuple(str(v) for v in self.tree.item(iid, "values"))
            for iid in self.tree.get_children()
        }
        status_filter = getattr(self, "v_filter_status", None)
        lot_filter = getattr(self, "v_filter_lot", None)
        accounts = self.storage.list_accounts_summary(
            self.v_search.get().strip(),
            status_filter.get() if status_filter is not None else "",
            lot_filter.get() if lot_filter is not None else "",
        )
        sort_col = getattr(self, "_account_sort_col", "id")
        sort_rev = getattr(self, "_account_sort_rev", False)
        key_map = {
            "id": lambda a: int(a["id"]),
            "lot_key": lambda a: str(a.get("lot_key") or "").lower(),
            "login": lambda a: str(a.get("login") or "").lower(),
            "email": lambda a: str(a.get("email") or "").lower(),
            "sg": lambda a: bool(a.get("steam_guard_present")),
            "status": lambda a: str(a.get("status") or "").lower(),
            "note": lambda a: str(a.get("note") or "").lower(),
        }
        accounts.sort(key=key_map.get(sort_col, key_map["id"]), reverse=sort_rev)
        desired_ids = []
        for acc in accounts:
            iid = str(acc["id"])
            desired_ids.append(iid)
            values = (
                str(acc["id"]), str(acc["lot_key"]), str(acc["login"]),
                str(acc.get("email") or ""),
                "да" if acc.get("steam_guard_present") else "нет",
                str(acc["status"]), str(acc["note"] or ""),
            )
            if iid in existing:
                if existing[iid] != values:
                    self.tree.item(iid, values=values)
            else:
                self.tree.insert("", tk.END, iid=iid, values=values)
        desired = set(desired_ids)
        for iid in list(existing):
            if iid not in desired:
                self.tree.delete(iid)
        counts = self.storage.stock_counts()
        if hasattr(self, "cmb_filter_lot"):
            lot_values = ["Все лоты"] + [str(item["lot_key"]) for item in counts]
            if list(self.cmb_filter_lot["values"]) != lot_values:
                self.cmb_filter_lot["values"] = lot_values
            if self.v_filter_lot.get() not in lot_values:
                self.v_filter_lot.set("Все лоты")
        if not counts:
            stock_text = "Остатки: склад пуст"
        else:
            parts = []
            for item in counts:
                text = (f"{item['lot_key']}: свободно {item['free']}, резерв {item['reserved']}, "
                        f"продано {item['sold']}")
                for key, label in (("refunded", "возврат"), ("rented", "арендовано"),
                                   ("check", "ожидают проверки"), ("problem", "требуют внимания")):
                    if item.get(key):
                        text += f", {label} {item[key]}"
                parts.append(text)
            stock_text = "Остатки — " + " | ".join(parts)
        if self.stock_var.get() != stock_text:
            self.stock_var.set(stock_text)
        self._update_account_card()

    def _on_search_key(self, _event=None):
        if self._search_after is not None:
            try:
                self.after_cancel(self._search_after)
            except Exception:  # noqa: BLE001
                pass
        self._search_after = self.after(250, self._run_debounced_search)

    def _run_debounced_search(self):
        self._search_after = None
        self._refresh_accounts()

    def _sort_accounts(self, col):
        if self._account_sort_col == col:
            self._account_sort_rev = not self._account_sort_rev
        else:
            self._account_sort_col = col
            self._account_sort_rev = False
        for key, title in self._account_headers.items():
            arrow = ""
            if key == col:
                arrow = " ▼" if self._account_sort_rev else " ▲"
            self.tree.heading(key, text=title + arrow)
        self._refresh_accounts()

    def _selected_account_ids(self):
        ids = []
        for iid in self.tree.selection():
            try:
                ids.append(int(iid))
            except (TypeError, ValueError):
                continue
        return ids

    def _selected_account_id(self):
        selected = self.tree.selection()
        if len(selected) != 1:
            return None
        try:
            return int(selected[0])
        except (TypeError, ValueError):
            return None

    def _update_account_card(self):
        if not hasattr(self, "card_vars"):
            return
        selected = self.tree.selection()
        account_id = self._selected_account_id()
        if account_id is None:
            if len(selected) > 1:
                self.card_vars["title"].set(f"Выбрано аккаунтов: {len(selected)}")
            else:
                self.card_vars["title"].set("Выберите один аккаунт в списке")
            for key in ("login", "password", "email", "sg", "status", "check", "rent", "cost"):
                self.card_vars[key].set("")
            return
        acc = self.storage.get_account(account_id)
        if not acc:
            self.card_vars["title"].set("Аккаунт не найден")
            return
        self.card_vars["title"].set(f"ID {acc['id']} · Лот: {acc['lot_key']}")
        self.card_vars["login"].set(acc.get("login") or "")
        password = acc.get("password") or ""
        if not password:
            shown_password = "(не указан)"
        elif self.show_password_var.get():
            shown_password = password
        else:
            shown_password = "•" * min(12, max(6, len(password)))
        self.card_vars["password"].set(shown_password)
        self.card_vars["email"].set(acc.get("email") or "—")
        self.card_vars["sg"].set("да" if (acc.get("steam_guard") or "").strip() else "нет")
        try:
            cost_value = float(acc.get("purchase_cost") or 0)
        except (TypeError, ValueError):
            cost_value = 0.0
        self.card_vars["cost"].set(f"{cost_value:.2f}")
        status = acc.get("status") or ""
        self.card_vars["status"].set(status)
        if acc.get("last_check_at"):
            try:
                when = datetime.fromtimestamp(acc["last_check_at"]).strftime("%d.%m.%Y %H:%M")
            except (TypeError, ValueError, OSError):
                when = ""
            result = "работает" if acc.get("last_check_ok") else "ошибка"
            message = acc.get("last_check_message") or ""
            self.card_vars["check"].set(f"{when} — {result}" + (f": {message}" if message else ""))
        else:
            self.card_vars["check"].set("ещё не проверялся")
        rental = self.storage.active_rental_for_account(account_id)
        if rental:
            self.card_vars["rent"].set(
                f"до {format_ts(rental.get('ends_at'))} · покупатель {rental.get('buyer') or '—'} "
                f"· заказ №{rental.get('order_id')}"
            )
        else:
            self.card_vars["rent"].set("нет")
        if acc.get("status") == STATUS_RENTED and not rental:
            self.card_vars["rent"].set("статус «арендован», активная запись аренды не найдена")

    def on_import_mafile(self):
        paths = filedialog.askopenfilenames(
            title="Выберите файл(ы) maFile",
            filetypes=[("maFile", "*.maFile *.mafile *.json"), ("Все файлы", "*.*")],
        )
        if not paths:
            return
        win = tk.Toplevel(self)
        win.configure(bg=theme.BG)
        win.title("Импорт maFile")
        win.geometry("620x310")
        ttk.Label(win, padding=8, text="Ключ лота для импортируемых аккаунтов:").pack(anchor="w")
        lot_var = tk.StringVar(value=self.v_lot.get())
        ttk.Entry(win, textvariable=lot_var, width=50).pack(padx=8, anchor="w")
        ttk.Label(
            win, padding=(8, 8), wraplength=580, justify="left",
            text="Пароль аккаунта (необязательно: если в maFile или рядом logpass.txt его нет; можно указать один для всех):",
        ).pack(anchor="w")
        password_var = tk.StringVar(value=self.v_password.get())
        ttk.Entry(win, textvariable=password_var, width=40, show="*").pack(padx=8, anchor="w")
        ttk.Label(
            win, padding=8, foreground=theme.MUTED, wraplength=580, justify="left",
            text=f"Выбрано файлов: {len(paths)}. Из maFile берутся логин, shared_secret "
                 "и identity_secret. Пароль, почта и пароль почты подтягиваются из maFile "
                 "или из соседних logpass.txt/passwords.txt/accounts.csv по логину.",
        ).pack(anchor="w")

        def do_import():
            lot_key = lot_var.get().strip()
            if not lot_key:
                messagebox.showwarning("Внимание", "Укажите ключ лота.", parent=win)
                return
            shared_password = password_var.get()
            added = 0
            skipped = 0
            auto_passwords = 0
            auto_emails = 0
            errors = []
            for path in paths:
                try:
                    data = parse_mafile(path)
                    login = data["login"]
                    if self.storage.login_exists(lot_key, login):
                        skipped += 1
                        continue
                    sidecar = find_account_details_for_login(path, login)
                    password = (data.get("password") or sidecar.get("password")
                                or shared_password or "")
                    email = (data.get("email") or sidecar.get("email")
                             or self.v_email.get().strip())
                    email_password = (data.get("email_password") or sidecar.get("email_password")
                                      or self.v_email_password.get())
                    if data.get("password") or sidecar.get("password"):
                        auto_passwords += 1
                    if data.get("email") or sidecar.get("email"):
                        auto_emails += 1
                    self.storage.add(
                        lot_key, login, password, data["steam_guard"], note="Импорт maFile",
                        email=email, email_password=email_password,
                        backup_codes=self.v_backup.get().strip(), region=self.v_region.get().strip(),
                        identity_secret=data.get("identity_secret") or "",
                    )
                    added += 1
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"{os.path.basename(path)}: {exc}")
            self.log.info(
                f"Импорт maFile (лот {lot_key}): добавлено {added}, пропущено дублей {skipped}, "
                f"ошибок {len(errors)}, паролей подтянуто автоматически {auto_passwords}, "
                f"почт подтянуто автоматически {auto_emails}"
            )
            if errors:
                messagebox.showwarning(
                    "Импорт maFile",
                    f"Добавлено: {added}, пропущено дублей: {skipped}.\nОшибки:\n" + "\n".join(errors[:10]),
                    parent=win,
                )
            else:
                messagebox.showinfo(
                    "Импорт maFile",
                    f"Добавлено: {added}, пропущено дублей: {skipped}.",
                    parent=win,
                )
            self._refresh_accounts()
            win.destroy()

        ttk.Button(win, text="Импортировать", command=do_import).pack(pady=8)

    def on_check_account(self, change_password=False):
        account_id = self._selected_account_id()
        if account_id is None:
            messagebox.showinfo("Проверка аккаунта", "Выберите аккаунт в списке.")
            return
        self.log.info(f"Запущена проверка аккаунта №{account_id}"
                      + (" со сменой пароля" if change_password else ""))
        action_name = "Смена пароля" if change_password else "Проверка аккаунта"

        def done(result):
            self._ui_queue.put(lambda: self._on_check_finished(account_id, result, action_name))

        started = self.engine.request_account_check(
            account_id, change_password=change_password, reason="manual", on_done=done)
        if not started:
            messagebox.showinfo("Проверка аккаунта", "Проверка этого аккаунта уже выполняется.")

    def _on_check_finished(self, account_id, result, action_name):
        self._refresh_accounts()
        if self._selected_account_id() == account_id:
            self._update_account_card()
        message = (result or {}).get("message") or "Проверка завершена"
        if (result or {}).get("ok"):
            messagebox.showinfo(action_name, message)
        else:
            messagebox.showwarning(action_name, message)

    def on_mark_verified(self):
        account_id = self._selected_account_id()
        if account_id is None:
            messagebox.showinfo("Отметить проверенным", "Выберите аккаунт в списке.")
            return
        rental = self.storage.active_rental_for_account(account_id)
        if rental:
            messagebox.showwarning("Отметить проверенным", "Аккаунт сейчас в аренде — сначала завершите аренду.")
            return
        self.storage.set_status(account_id, STATUS_FREE)
        self.log.info(f"Аккаунт №{account_id} отмечен проверенным и возвращён в продажу")
        self._refresh_accounts()

    def on_edit_account(self):
        account_id = self._selected_account_id()
        if account_id is None:
            messagebox.showinfo("Редактирование", "Выберите аккаунт в списке.")
            return
        acc = self.storage.get_account(account_id)
        if not acc:
            return
        win = tk.Toplevel(self)
        win.configure(bg=theme.BG)
        win.title(f"Редактирование аккаунта №{account_id}")
        win.geometry("620x430")
        fields = [
            ("Ключ лота:", "lot_key", acc.get("lot_key") or ""),
            ("Логин:", "login", acc.get("login") or ""),
            ("Пароль:", "password", acc.get("password") or ""),
            ("Steam Guard секрет:", "steam_guard", acc.get("steam_guard") or ""),
            ("Почта:", "email", acc.get("email") or ""),
            ("Пароль почты:", "email_password", acc.get("email_password") or ""),
            ("Резервные коды:", "backup_codes", acc.get("backup_codes") or ""),
            ("Регион:", "region", acc.get("region") or ""),
            ("Заметка:", "note", acc.get("note") or ""),
            ("Цена закупки:", "purchase_cost", str(acc.get("purchase_cost") or "0")),
        ]
        vars_map = {}
        for row, (label, key, value) in enumerate(fields):
            ttk.Label(win, text=label).grid(row=row, column=0, sticky="w", padx=8, pady=3)
            var = tk.StringVar(value=value)
            show = "*" if key in ("password", "email_password") else ""
            ttk.Entry(win, textvariable=var, width=55, show=show).grid(
                row=row, column=1, sticky="we", padx=6, pady=3)
            vars_map[key] = var
        win.columnconfigure(1, weight=1)

        def save():
            lot_key = vars_map["lot_key"].get().strip()
            login = vars_map["login"].get().strip()
            if not lot_key or not login:
                messagebox.showwarning("Редактирование", "Ключ лота и логин обязательны.", parent=win)
                return
            try:
                purchase_cost = float(vars_map["purchase_cost"].get().strip().replace(",", ".") or 0)
                if purchase_cost < 0:
                    raise ValueError
            except ValueError:
                messagebox.showwarning("Редактирование",
                                       "Цена закупки должна быть числом (0 или больше).", parent=win)
                return
            self.storage.update_account(
                account_id,
                lot_key=lot_key, login=login, password=vars_map["password"].get(),
                steam_guard=vars_map["steam_guard"].get().strip(),
                email=vars_map["email"].get().strip(),
                email_password=vars_map["email_password"].get(),
                backup_codes=vars_map["backup_codes"].get().strip(),
                region=vars_map["region"].get().strip(),
                note=vars_map["note"].get().strip(),
                purchase_cost=purchase_cost,
            )
            self.log.info(f"Аккаунт №{account_id} отредактирован")
            self._refresh_accounts()
            win.destroy()

        ttk.Button(win, text="Сохранить", command=save).grid(
            row=len(fields), column=0, columnspan=2, pady=10)

    def on_delete_account(self):
        selected = self.tree.selection()
        if not selected:
            messagebox.showinfo("Удаление", "Выберите аккаунт в списке.")
            return
        if not messagebox.askyesno("Удаление", f"Удалить выбранные аккаунты ({len(selected)})?"):
            return
        for iid in selected:
            self.storage.delete(int(iid))
        self.log.info(f"Удалено аккаунтов: {len(selected)}")
        self._refresh_accounts()

    def _ask_choice(self, title, prompt, values, initial=None):
        win = tk.Toplevel(self)
        win.configure(bg=theme.BG)
        win.title(title)
        win.transient(self)
        win.resizable(False, False)
        var = tk.StringVar(value=initial if initial in values else values[0])
        ttk.Label(win, text=prompt, padding=10).pack(anchor="w")
        ttk.Combobox(win, textvariable=var, values=values, state="readonly", width=30).pack(
            padx=10, pady=4, fill=tk.X)
        result = {}
        def ok():
            result["value"] = var.get()
            win.destroy()
        btns = ttk.Frame(win, padding=8)
        btns.pack(fill=tk.X)
        ttk.Button(btns, text="Отмена", command=win.destroy).pack(side=tk.RIGHT, padx=4)
        ttk.Button(btns, text="OK", command=ok).pack(side=tk.RIGHT)
        win.bind("<Return>", lambda e: ok())
        win.bind("<Escape>", lambda e: win.destroy())
        win.grab_set()
        self.wait_window(win)
        return result.get("value")

    def on_bulk_status(self):
        ids = self._selected_account_ids()
        if not ids:
            messagebox.showinfo("Статус", "Выберите один или несколько аккаунтов.")
            return
        values = [STATUS_FREE, STATUS_RESERVED, STATUS_SOLD, STATUS_REFUNDED,
                  STATUS_RENTED, STATUS_CHECK, STATUS_PROBLEM]
        new_status = self._ask_choice("Изменить статус",
                                      f"Новый статус для {len(ids)} аккаунтов:", values)
        if not new_status:
            return
        for account_id in ids:
            self.storage.set_status(account_id, new_status)
        self.log.info(f"Статус «{new_status}» установлен для аккаунтов: {len(ids)}")
        self._refresh_accounts()

    def on_bulk_lot(self):
        ids = self._selected_account_ids()
        if not ids:
            messagebox.showinfo("Сменить лот", "Выберите один или несколько аккаунтов.")
            return
        lot = simpledialog.askstring("Сменить лот", f"Новый ключ лота для {len(ids)} аккаунтов:",
                                     parent=self)
        if lot is None or not lot.strip():
            return
        for account_id in ids:
            self.storage.update_account(account_id, lot_key=lot.strip())
        self.log.info(f"Лот «{lot.strip()}» установлен для аккаунтов: {len(ids)}")
        self._refresh_accounts()

    def on_export_csv_safe(self):
        path = filedialog.asksaveasfilename(
            title="Экспорт склада без паролей", defaultextension=".csv",
            initialfile="accounts-safe-export.csv", filetypes=[("CSV файлы", "*.csv")],
        )
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8-sig", newline="") as f:
                f.write(export_csv_safe(self.storage.list_accounts_summary()))
            self.log.info(f"Безопасный экспорт склада: {path}")
            messagebox.showinfo("Экспорт", f"Сохранено без паролей и секретов:\n{path}")
        except Exception as exc:  # noqa: BLE001
            self.log.error(f"Ошибка безопасного экспорта: {exc}")
            messagebox.showerror("Ошибка", f"Не удалось сохранить CSV:\n{exc}")

    def on_return_to_sale(self):
        selected = self.tree.selection()
        if not selected:
            messagebox.showinfo("Возврат в продажу", "Выберите аккаунт в списке.")
            return
        for iid in selected:
            self.storage.set_status(int(iid), STATUS_FREE)
        self.log.info(f"Возвращено в продажу аккаунтов: {len(selected)}")
        self._refresh_accounts()

    def _on_account_check_done_threadsafe(self, _result=None):
        self._ui_queue.put(self._account_check_progress_tick)

    def _account_check_progress_tick(self):
        if self._check_progress_total <= 0:
            return
        self._check_progress_done += 1
        total = self._check_progress_total
        if self._check_progress_done >= total:
            done = self._check_progress_done
            self._check_progress_total = 0
            self._check_progress_done = 0
            self.check_progress_var.set(f"Проверка завершена: {done}")
            self._refresh_accounts()
        else:
            self.check_progress_var.set(
                f"Проверка: {self._check_progress_done}/{total}")

    def on_check_free_accounts(self):
        if getattr(self, "_check_progress_total", 0) > 0:
            messagebox.showinfo("Проверка аккаунтов", "Проверка уже выполняется.")
            return
        accounts = self.storage.list_accounts_summary(status=STATUS_FREE)
        ids = [int(acc["id"]) for acc in accounts]
        if not ids:
            messagebox.showinfo("Проверка аккаунтов", "Свободных аккаунтов нет.")
            return
        self._check_progress_total = len(ids)
        self._check_progress_done = 0
        self.check_progress_var.set(f"Проверка: 0/{len(ids)}")
        accepted = 0
        for account_id in ids:
            if self.engine.request_account_check(
                    account_id, change_password=False, reason="manual",
                    on_done=self._on_account_check_done_threadsafe):
                accepted += 1
        if accepted == 0:
            self._check_progress_total = 0
            self._check_progress_done = 0
            self.check_progress_var.set("")
            messagebox.showinfo("Проверка аккаунтов", "Все выбранные аккаунты уже проверяются.")
            return
        self._check_progress_total = accepted
        self.log.info(f"Запущена проверка свободных аккаунтов: {accepted}")

    def on_delete_sold(self):
        sold = self.storage.list_accounts_summary(status=STATUS_SOLD)
        if not sold:
            messagebox.showinfo("Удаление проданных", "Проданных аккаунтов нет.")
            return
        if not messagebox.askyesno("Удаление проданных",
                                   f"Удалить проданные аккаунты ({len(sold)})? Это действие необратимо."):
            return
        count = self.storage.delete_sold()
        self.log.info(f"Удалено проданных аккаунтов: {count}")
        self._refresh_accounts()

    def on_export_csv(self):
        path = filedialog.asksaveasfilename(
            title="Экспорт склада в CSV", defaultextension=".csv",
            initialfile="accounts-export.csv", filetypes=[("CSV файлы", "*.csv")],
        )
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8-sig", newline="") as f:
                f.write(export_csv(self.storage.all()))
            self.log.info(f"Склад экспортирован в CSV: {path}")
            messagebox.showinfo("Экспорт", f"Сохранено: {path}")
        except Exception as exc:  # noqa: BLE001
            self.log.error(f"Ошибка экспорта CSV: {exc}")
            messagebox.showerror("Ошибка", f"Не удалось сохранить CSV:\n{exc}")

    # ---------- Копирование, дубли, резервная копия, цены лотов ----------
    def _clear_copy_status(self):
        if hasattr(self, "check_progress_var"):
            if str(self.check_progress_var.get()).startswith("Скопировано:"):
                self.check_progress_var.set("")

    def on_copy_account_field(self, field):
        account_id = self._selected_account_id()
        if account_id is None:
            messagebox.showinfo("Копирование", "Выберите один аккаунт в списке.")
            return False
        acc = self.storage.get_account(account_id)
        if not acc:
            messagebox.showwarning("Копирование", "Аккаунт не найден.")
            return False
        if field == "login":
            value = str(acc.get("login") or "").strip()
            label = "логин"
        elif field == "password":
            value = str(acc.get("password") or "")
            label = "пароль"
        elif field == "steam_guard":
            secret = str(acc.get("steam_guard") or "").strip()
            if not secret:
                messagebox.showwarning("Steam Guard", "У выбранного аккаунта нет секрета Steam Guard.")
                return False
            try:
                value = generate_steam_guard_code(secret)
            except Exception as exc:  # noqa: BLE001
                messagebox.showerror("Steam Guard", f"Не удалось сгенерировать код: {exc}")
                return False
            label = "код Steam Guard"
        else:
            return False
        if not value:
            messagebox.showinfo("Копирование", f"У выбранного аккаунта не указан {label}.")
            return False
        try:
            self.clipboard_clear()
            self.clipboard_append(value)
            self.update_idletasks()
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("Копирование", f"Не удалось скопировать: {exc}")
            return False
        self.log.info(f"Скопирован {label} аккаунта №{account_id} в буфер обмена")
        if hasattr(self, "check_progress_var"):
            self.check_progress_var.set(f"Скопировано: {label}")
            self.after(2500, self._clear_copy_status)
        return True

    def _on_account_context_menu(self, event):
        iid = self.tree.identify_row(event.y)
        if not iid:
            return
        if iid not in self.tree.selection():
            self.tree.selection_set(iid)
        self.tree.focus(iid)
        self._update_account_card()
        menu = tk.Menu(self, tearoff=0)
        menu.add_command(label="Копировать логин (Ctrl+C)",
                         command=lambda: self.on_copy_account_field("login"))
        menu.add_command(label="Копировать пароль (Ctrl+Shift+C)",
                         command=lambda: self.on_copy_account_field("password"))
        menu.add_command(label="Копировать Steam Guard (Ctrl+G)",
                         command=lambda: self.on_copy_account_field("steam_guard"))
        menu.add_separator()
        menu.add_command(label="Редактировать (F2 / двойной клик)",
                         command=self.on_edit_account)
        menu.add_command(label="Проверить сейчас",
                         command=lambda: self.on_check_account(False))
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def _on_account_double_click(self, event):
        if self.tree.identify_region(event.x, event.y) != "cell":
            return
        iid = self.tree.identify_row(event.y)
        if not iid:
            return
        self.tree.selection_set(iid)
        self.tree.focus(iid)
        self._update_account_card()
        self.on_edit_account()

    def _on_tree_copy_login(self, _event=None):
        if self.tree.selection():
            self.on_copy_account_field("login")
        return "break"

    def _on_tree_copy_password(self, _event=None):
        if self.tree.selection():
            self.on_copy_account_field("password")
        return "break"

    def _on_tree_copy_guard(self, _event=None):
        if self.tree.selection():
            self.on_copy_account_field("steam_guard")
        return "break"

    def _on_tree_edit(self, _event=None):
        self.on_edit_account()
        return "break"

    def on_check_duplicates(self):
        groups = self.storage.duplicate_login_groups()
        if not groups:
            messagebox.showinfo("Проверка дублей",
                                "Аккаунтов с одинаковым логином в разных лотах не найдено.")
            return
        lines = []
        for group in groups[:30]:
            entries = [
                f"лот {item['lot_key']} (ID {item['id']}, {item['status']})"
                for item in group["items"]
            ]
            lines.append(f"{group['login']}: " + ", ".join(entries))
        if len(groups) > 30:
            lines.append(f"... и ещё {len(groups) - 30} логинов")
        self.log.warn(f"Найдены дубликаты логинов по лотам: {len(groups)}")
        messagebox.showwarning(
            "Проверка дублей",
            f"Найдены одинаковые логины ({len(groups)}):\n\n" + "\n".join(lines),
        )

    def on_backup_warehouse(self):
        if not os.path.isfile(DB_PATH):
            messagebox.showwarning("Резервная копия", "База склада ещё не создана.")
            return
        stamp = time.strftime("%Y%m%d-%H%M%S")
        path = filedialog.asksaveasfilename(
            title="Сохранить резервную копию склада",
            defaultextension=".zip",
            initialfile=f"funpay-warehouse-{stamp}.zip",
            filetypes=[("ZIP архивы", "*.zip")],
        )
        if not path:
            return
        try:
            self.storage.checkpoint()
            included = warehouse_backup_mod.create_backup_zip(
                path, DB_PATH, self._vault_file_path())
            self.log.info(
                f"Резервная копия склада сохранена: {path} ({', '.join(included)})")
            messagebox.showinfo(
                "Резервная копия",
                f"Резервная копия склада сохранена:\n{path}\n\n"
                "В архиве зашифрованные данные — храните его в надёжном месте.",
            )
        except Exception as exc:  # noqa: BLE001
            self.log.error(f"Ошибка резервной копии склада: {exc}")
            messagebox.showerror("Резервная копия", f"Не удалось сохранить копию:\n{exc}")

    def on_restore_warehouse(self):
        if getattr(self.engine, "running", False):
            messagebox.showwarning(
                "Восстановление склада",
                "Сначала остановите движок — иначе база может быть перезаписана.")
            return
        path = filedialog.askopenfilename(
            title="Выберите резервную копию склада",
            filetypes=[("ZIP архивы", "*.zip"), ("Все файлы", "*.*")],
        )
        if not path:
            return
        try:
            payload = warehouse_backup_mod.read_backup_zip(path)
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("Восстановление склада", f"Не удалось прочитать архив:\n{exc}")
            return
        if not messagebox.askyesno(
            "Восстановление склада",
            "Текущий склад будет заменён данными из архива.\n"
            "Текущая база будет сохранена в data/backups. Продолжить?",
        ):
            return
        vault_path = self._vault_file_path()
        vault_changed = False
        try:
            self.storage.checkpoint()
            self.storage.close()
            backup_dir = os.path.join(DATA_DIR, "backups")
            os.makedirs(backup_dir, exist_ok=True)
            stamp = time.strftime("%Y%m%d-%H%M%S")
            if os.path.isfile(DB_PATH):
                shutil.copy2(DB_PATH, os.path.join(backup_dir, f"accounts-before-restore-{stamp}.db"))
            if os.path.isfile(vault_path):
                shutil.copy2(vault_path, os.path.join(backup_dir, f"vault-before-restore-{stamp}.json"))
            old_vault = None
            if os.path.isfile(vault_path):
                with open(vault_path, "rb") as f:
                    old_vault = f.read()
            with open(DB_PATH, "wb") as f:
                f.write(payload[warehouse_backup_mod.DB_NAME])
            for suffix in ("-wal", "-shm"):
                side = DB_PATH + suffix
                if os.path.exists(side):
                    os.remove(side)
            new_vault = payload.get(warehouse_backup_mod.VAULT_NAME)
            if new_vault is not None:
                if new_vault != old_vault:
                    vault_changed = True
                with open(vault_path, "wb") as f:
                    f.write(new_vault)
            self.storage = AccountStorage(DB_PATH)
            self.engine.storage = self.storage
            self._refresh_accounts()
            self._refresh_orders()
            self._refresh_rentals()
            self.log.info(f"Склад восстановлен из резервной копии: {path}")
            message = (
                "Склад восстановлен. Текущая база перед заменой сохранена в data/backups."
            )
            if vault_changed:
                message += (
                    "\nФайл vault.json отличался — перезапустите приложение, "
                    "чтобы секреты расшифровывались новым хранилищем."
                )
                self.log.warn(
                    "При восстановлении склада изменён vault.json — требуется перезапуск приложения.")
            messagebox.showinfo("Восстановление склада", message)
        except Exception as exc:  # noqa: BLE001
            try:
                self.storage = AccountStorage(DB_PATH)
                self.engine.storage = self.storage
            except Exception:  # noqa: BLE001
                pass
            self.log.error(f"Ошибка восстановления склада: {exc}")
            messagebox.showerror("Восстановление склада", f"Не удалось восстановить склад:\n{exc}")

    def on_manage_lot_prices(self):
        token = self.s_golden.get().strip() or str(self.settings.get("golden_key") or "").strip()
        if not token:
            messagebox.showwarning("Цены лотов", "Вставьте и сохраните золотой ключ FunPay.")
            return
        while True:
            try:
                self._lot_price_results.get_nowait()
            except queue.Empty:
                break
        win = tk.Toplevel(self)
        win.title("Массовое изменение цен лотов")
        win.configure(bg=theme.BG)
        win.geometry("900x560")
        win.transient(self)
        win.bind("<Escape>", lambda _event: win.destroy())
        body = ttk.Frame(win, padding=12)
        body.pack(fill=tk.BOTH, expand=True)
        ttk.Label(body, text="Лоты FunPay", foreground=theme.ACCENT,
                  font=(theme.FONT, 12, "bold")).pack(anchor="w")
        status_var = tk.StringVar(value="Загрузка лотов...")
        ttk.Label(body, textvariable=status_var, foreground=theme.MUTED,
                  wraplength=860, justify=tk.LEFT).pack(anchor="w", pady=(2, 6))

        tree_wrap = ttk.Frame(body)
        tree_wrap.pack(fill=tk.BOTH, expand=True)
        columns = ("id", "title", "price", "category")
        tree = ttk.Treeview(tree_wrap, columns=columns, show="headings", height=10,
                            selectmode="extended")
        headers = {"id": "ID", "title": "Название", "price": "Цена",
                   "category": "Категория"}
        widths = {"id": 80, "title": 410, "price": 100, "category": 210}
        for col in columns:
            tree.heading(col, text=headers[col])
            tree.column(col, width=widths[col], anchor="w")
        tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scroll = ttk.Scrollbar(tree_wrap, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side=tk.RIGHT, fill=tk.Y)

        controls = ttk.Frame(body)
        controls.pack(fill=tk.X, pady=(10, 0))
        ttk.Label(controls, text="Операция:").pack(side=tk.LEFT)
        mode_var = tk.StringVar(value="Наценка, %")
        cmb_mode = ttk.Combobox(controls, textvariable=mode_var, state="readonly", width=16,
                                values=("Наценка, %", "Скидка, %"))
        cmb_mode.pack(side=tk.LEFT, padx=6)
        ttk.Label(controls, text="Процент:").pack(side=tk.LEFT)
        pct_var = tk.StringVar(value="10")
        ttk.Entry(controls, textvariable=pct_var, width=8).pack(side=tk.LEFT, padx=6)
        ttk.Label(controls, text="Выделите лоты (Ctrl/Shift) и нажмите «Применить».",
                  foreground=theme.MUTED).pack(side=tk.LEFT, padx=(10, 0))

        btn_row = ttk.Frame(body)
        btn_row.pack(fill=tk.X, pady=(8, 0))
        apply_btn = ttk.Button(btn_row, text="Применить к выбранным", style="Accent.TButton")
        reload_btn = ttk.Button(btn_row, text="Обновить список")
        close_btn = ttk.Button(btn_row, text="Закрыть", command=win.destroy)
        apply_btn.pack(side=tk.LEFT)
        reload_btn.pack(side=tk.LEFT, padx=6)
        close_btn.pack(side=tk.RIGHT)
        state = {"closed": False, "lots": {}, "busy": False}

        def set_busy(busy, apply_text="Применить к выбранным"):
            state["busy"] = busy
            btn_state = tk.DISABLED if busy else tk.NORMAL
            apply_btn.configure(state=btn_state, text=apply_text if busy else "Применить к выбранным")
            reload_btn.configure(state=btn_state)

        def load_lots():
            if state["closed"]:
                return
            tree.delete(*tree.get_children())
            state["lots"] = {}
            status_var.set("Загрузка лотов...")
            set_busy(True, "Загрузка...")

            def worker():
                try:
                    from FunPayAPI import Account
                    acc = Account(token).get()
                    lots = lots_mod.list_user_lots(acc)
                    name = getattr(acc, "username", "") or ""
                    self._lot_price_results.put(("load", "ok", lots, name))
                except Exception as exc:  # noqa: BLE001
                    self._lot_price_results.put(("load", "err", [], str(exc)))

            threading.Thread(target=worker, name="LotPriceLoad", daemon=True).start()

        def apply_changes():
            if state["busy"]:
                return
            selected = list(tree.selection())
            if not selected:
                messagebox.showinfo("Цены лотов",
                                    "Выделите один или несколько лотов в списке.", parent=win)
                return
            mode = "markup" if mode_var.get().startswith("Наценка") else "discount"
            try:
                pct = float(pct_var.get().strip().replace(",", "."))
                if pct < 0:
                    raise ValueError
                if mode == "discount" and pct >= 100:
                    raise ValueError("Скидка должна быть меньше 100%.")
            except (TypeError, ValueError) as exc:
                messagebox.showwarning(
                    "Цены лотов",
                    str(exc) if isinstance(exc, ValueError) and str(exc) else "Укажите процент числом.",
                    parent=win)
                return
            lots = [state["lots"][iid] for iid in selected if iid in state["lots"]]
            action_text = (f"наценки {pct:g}%" if mode == "markup"
                           else f"скидки {pct:g}%")
            if not messagebox.askyesno(
                "Подтверждение",
                f"Применить {action_text} к выбранным лотам ({len(lots)})?\n"
                "Цены изменятся на FunPay.",
                parent=win,
            ):
                return
            set_busy(True, "Применение...")
            status_var.set(f"Применяется {action_text}...")

            def worker():
                try:
                    from FunPayAPI import Account
                    acc = Account(token).get()
                    results = lots_mod.apply_price_changes(acc, lots, pct, mode)
                    self._lot_price_results.put(("apply", "ok", results, ""))
                except Exception as exc:  # noqa: BLE001
                    self._lot_price_results.put(("apply", "err", [], str(exc)))

            threading.Thread(target=worker, name="LotPriceApply", daemon=True).start()

        def poll_results():
            if state["closed"]:
                return
            try:
                if not win.winfo_exists():
                    state["closed"] = True
                    return
            except Exception:  # noqa: BLE001
                state["closed"] = True
                return
            while True:
                try:
                    action, status, payload, message = self._lot_price_results.get_nowait()
                except queue.Empty:
                    break
                if action == "load":
                    set_busy(False)
                    if status == "ok":
                        state["lots"] = {}
                        for lot in payload:
                            iid = str(lot.get("id") or "")
                            if not iid:
                                continue
                            state["lots"][iid] = lot
                            try:
                                price = float(lot.get("price") or 0)
                            except (TypeError, ValueError):
                                price = 0.0
                            tree.insert("", tk.END, iid=iid,
                                        values=(iid, lot.get("title") or "",
                                                f"{price:.2f}", lot.get("category") or ""))
                        status_var.set(
                            f"Найдено лотов: {len(payload)}. Выделите нужные и укажите процент.")
                    else:
                        status_var.set(f"Не удалось загрузить лоты: {message}")
                elif action == "apply":
                    set_busy(False)
                    if status == "ok":
                        ok_results = [item for item in payload if item.get("ok")]
                        failed = [item for item in payload if not item.get("ok")]
                        for item in ok_results:
                            iid = str(item.get("id") or "")
                            if iid in state["lots"]:
                                state["lots"][iid]["price"] = item.get("new_price")
                                tree.item(iid, values=(
                                    iid,
                                    item.get("title") or state["lots"][iid].get("title") or "",
                                    f"{float(item.get('new_price') or 0):.2f}",
                                    state["lots"][iid].get("category") or "",
                                ))
                        self.log.info(
                            f"Массовое изменение цен лотов: изменено {len(ok_results)}, "
                            f"ошибок {len(failed)}")
                        if failed:
                            details = "\n".join(
                                f"Лот {item.get('id')}: {item.get('error')}"
                                for item in failed[:10])
                            messagebox.showwarning(
                                "Цены лотов",
                                f"Изменено лотов: {len(ok_results)}.\nОшибки:\n{details}",
                                parent=win)
                            status_var.set(
                                f"Готово: изменено {len(ok_results)}, ошибок {len(failed)}")
                        else:
                            messagebox.showinfo(
                                "Цены лотов",
                                f"Цены изменены у лотов: {len(ok_results)}.", parent=win)
                            status_var.set(f"Готово: изменено {len(ok_results)}")
                    else:
                        messagebox.showerror("Цены лотов",
                                             f"Не удалось изменить цены:\n{message}", parent=win)
                        status_var.set("Ошибка изменения цен")
            try:
                if win.winfo_exists():
                    win.after(200, poll_results)
            except Exception:  # noqa: BLE001
                pass

        reload_btn.configure(command=load_lots)
        apply_btn.configure(command=apply_changes)
        win.after(100, load_lots)
        win.after(200, poll_results)

    def on_preview_delivery(self, rental=False):
        if rental:
            template = self._get_text(self.t_rental_delivery)
            title = "Предпросмотр выдачи аренды"
        else:
            template = self._get_text(self.t_delivery)
            title = "Предпросмотр выдачи"
        text = render_delivery_preview(template, rental=rental)
        win = tk.Toplevel(self)
        win.title(title)
        win.configure(bg=theme.BG)
        win.geometry("620x420")
        win.transient(self)
        win.bind("<Escape>", lambda _event: win.destroy())
        body = ttk.Frame(win, padding=12)
        body.pack(fill=tk.BOTH, expand=True)
        ttk.Label(body, text=title, foreground=theme.ACCENT,
                  font=(theme.FONT, 12, "bold")).pack(anchor="w", pady=(0, 4))
        ttk.Label(body, text="Пример с демонстрационными данными аккаунта:",
                  foreground=theme.MUTED).pack(anchor="w", pady=(0, 4))
        widget = tk.Text(body, wrap="word", height=16, width=72)
        widget.pack(fill=tk.BOTH, expand=True, pady=6)
        widget.insert("1.0", text)
        widget.configure(state=tk.DISABLED)
        try:
            theme.style_text_widgets(win)
        except Exception:  # noqa: BLE001
            pass
        ttk.Button(body, text="Закрыть", command=win.destroy).pack(anchor="e", pady=(6, 0))

    # ---------- Вкладка «Аренды» ----------
    def _build_rentals_tab(self):
        top = ttk.Frame(self.tab_rentals)
        top.pack(fill=tk.X, pady=(0, 6))
        self.rentals_var = tk.StringVar(value="Активных аренд: 0")
        ttk.Label(top, textvariable=self.rentals_var).pack(side=tk.LEFT)
        ttk.Button(top, text="Завершить досрочно",
                   command=self.on_finish_rental).pack(side=tk.RIGHT, padx=2)
        ttk.Button(top, text="Продлить", command=self.on_extend_rental).pack(side=tk.RIGHT, padx=2)
        ttk.Button(top, text="Календарь аренд",
                   command=self.on_rental_calendar).pack(side=tk.RIGHT, padx=2)
        ttk.Button(top, text="Обновить", command=self._refresh_rentals).pack(side=tk.RIGHT, padx=2)

        columns = ("rental_id", "order_id", "lot_key", "account_login", "buyer",
                   "started", "ends", "left", "status")
        self.rentals_tree = ttk.Treeview(self.tab_rentals, columns=columns,
                                         show="headings", height=18)
        headers = {"rental_id": "ID", "order_id": "Заказ", "lot_key": "Лот",
                   "account_login": "Аккаунт", "buyer": "Покупатель",
                   "started": "Начало", "ends": "Окончание", "left": "Осталось",
                   "status": "Статус"}
        widths = {"rental_id": 40, "order_id": 105, "lot_key": 110, "account_login": 145,
                  "buyer": 135, "started": 120, "ends": 120, "left": 95, "status": 105}
        for col in columns:
            self.rentals_tree.heading(col, text=headers[col])
            self.rentals_tree.column(col, width=widths[col], anchor="w")
        self.rentals_tree.pack(fill=tk.BOTH, expand=True)
        scroll = ttk.Scrollbar(self.rentals_tree, orient="vertical", command=self.rentals_tree.yview)
        self.rentals_tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side=tk.RIGHT, fill=tk.Y)

    def _sync_treeview(self, tree, rows):
        """Обновляет Treeview построчно, не удаляя и не пересоздавая существующие строки."""
        existing = {
            iid: tuple(str(v) for v in tree.item(iid, "values"))
            for iid in tree.get_children()
        }
        desired_ids = []
        for iid, values in rows:
            iid = str(iid)
            desired_ids.append(iid)
            values_str = tuple(str(v) for v in values)
            if iid in existing:
                if existing[iid] != values_str:
                    tree.item(iid, values=values)
            else:
                tree.insert("", tk.END, iid=iid, values=values)
        desired = set(desired_ids)
        for iid in list(existing):
            if iid not in desired:
                tree.delete(iid)
        for index, iid in enumerate(desired_ids):
            try:
                if int(tree.index(iid)) != index:
                    tree.move(iid, "", index)
            except Exception:  # noqa: BLE001
                pass

    def _refresh_rentals(self):
        if not hasattr(self, "rentals_tree"):
            return
        rentals = self.storage.list_rentals(200)
        active_count = 0
        now = time.time()
        rows = []
        for rental in rentals:
            is_active = rental.get("status") == RENTAL_ACTIVE
            if is_active:
                active_count += 1
            left = ""
            if is_active:
                try:
                    minutes_left = max(0, int((float(rental["ends_at"]) - now) // 60))
                    left = format_duration_minutes(max(1, minutes_left)) if minutes_left > 0 else "меньше мин."
                except (TypeError, ValueError, OverflowError):
                    left = ""
            rows.append((str(rental["id"]), (
                rental["id"], rental.get("order_id") or "", rental.get("lot_key") or "",
                rental.get("account_login") or "", rental.get("buyer") or "",
                format_ts(rental.get("started_at")), format_ts(rental.get("ends_at")),
                left, rental.get("status") or "",
            )))
        self._sync_treeview(self.rentals_tree, rows)
        rentals_text = f"Активных аренд: {active_count}  (показано записей: {len(rentals)})"
        if self.rentals_var.get() != rentals_text:
            self.rentals_var.set(rentals_text)

    def on_rental_calendar(self):
        rentals = self.storage.active_rentals()
        now = time.time()
        day_start = datetime.fromtimestamp(now).replace(
            hour=0, minute=0, second=0, microsecond=0).timestamp()
        soon = today = tomorrow = 0
        rows = []
        for rental in rentals:
            try:
                ends = float(rental.get("ends_at") or 0)
            except (TypeError, ValueError):
                ends = 0.0
            if ends < now:
                group = "скоро истекает"
            elif ends <= now + 86400:
                group = "ближайшие 24 ч"
                soon += 1
            elif ends <= day_start + 2 * 86400:
                group = "завтра"
                tomorrow += 1
            else:
                group = "позже"
                continue
            if ends < day_start + 86400:
                today += 1
            try:
                left_min = max(0, int((ends - now) // 60))
            except (TypeError, ValueError):
                left_min = 0
            rows.append((str(rental["id"]), (
                rental["id"], group, rental.get("order_id") or "", rental.get("lot_key") or "",
                rental.get("account_login") or "", rental.get("buyer") or "",
                format_ts(ends),
                format_duration_minutes(max(1, left_min)) if left_min else "меньше мин.",
            )))
        win = tk.Toplevel(self)
        win.title("Календарь аренд")
        win.configure(bg=theme.BG)
        win.geometry("960x500")
        win.transient(self)
        win.bind("<Escape>", lambda _event: win.destroy())
        body = ttk.Frame(win, padding=10)
        body.pack(fill=tk.BOTH, expand=True)
        info = (f"Активных аренд: {len(rentals)} · заканчиваются в ближайшие 24 ч: {soon} · "
                f"сегодня: {today} · завтра: {tomorrow}")
        ttk.Label(body, text=info, foreground=theme.MUTED).pack(anchor="w", pady=(0, 6))
        wrap = ttk.Frame(body)
        wrap.pack(fill=tk.BOTH, expand=True)
        columns = ("id", "group", "order", "lot", "account", "buyer", "ends", "left")
        headers = {"id": "ID", "group": "Когда", "order": "Заказ", "lot": "Лот",
                   "account": "Аккаунт", "buyer": "Покупатель", "ends": "Окончание",
                   "left": "Осталось"}
        widths = {"id": 45, "group": 120, "order": 110, "lot": 100, "account": 145,
                  "buyer": 140, "ends": 125, "left": 95}
        tree = ttk.Treeview(wrap, columns=columns, show="headings", height=14)
        for col in columns:
            tree.heading(col, text=headers[col])
            tree.column(col, width=widths[col], anchor="w")
        tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scroll = ttk.Scrollbar(wrap, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side=tk.RIGHT, fill=tk.Y)
        for iid, values in rows:
            tree.insert("", tk.END, iid=iid, values=values)
        if not rows:
            ttk.Label(body, text="Активных аренд на ближайшие дни нет.",
                      foreground=theme.MUTED).pack(anchor="w", pady=6)
        ttk.Button(body, text="Закрыть", command=win.destroy).pack(anchor="e", pady=(8, 0))

    def _selected_rental(self):
        selected = self.rentals_tree.selection()
        if not selected:
            return None
        try:
            return self.storage.get_rental(int(selected[0]))
        except (TypeError, ValueError):
            return None

    def on_extend_rental(self):
        rental = self._selected_rental()
        if not rental:
            messagebox.showinfo("Продление аренды", "Выберите аренду в списке.")
            return
        if rental.get("status") != RENTAL_ACTIVE:
            messagebox.showwarning("Продление аренды", "Можно продлить только активную аренду.")
            return
        try:
            default_minutes = int(float(self.settings.get("review_bonus_minutes") or 60))
        except (TypeError, ValueError):
            default_minutes = 60
        minutes = simpledialog.askinteger(
            "Продление аренды",
            "На сколько минут продлить аренду?",
            initialvalue=max(1, default_minutes), minvalue=1, maxvalue=60 * 24 * 365,
            parent=self,
        )
        if not minutes:
            return
        self.engine.extend_rental(rental["id"], minutes)
        self._refresh_rentals()
        self._refresh_accounts()

    def on_finish_rental(self):
        rental = self._selected_rental()
        if not rental:
            messagebox.showinfo("Завершение аренды", "Выберите аренду в списке.")
            return
        if rental.get("status") != RENTAL_ACTIVE:
            messagebox.showwarning("Завершение аренды", "Аренда уже не активна.")
            return
        if not messagebox.askyesno(
            "Завершение аренды",
            "Завершить аренду досрочно? Аккаунт перейдёт в «ожидает проверки» "
            "и будет запущена проверка со сменой пароля (если включено).",
        ):
            return
        self.engine.finish_rental(rental["id"], status=RENTAL_RETURNED, start_check=True)
        self._refresh_rentals()
        self._refresh_accounts()

    # ---------- Вкладка «Заказы и статистика» ----------
    def _build_orders_tab(self):
        top = ttk.Frame(self.tab_orders)
        top.pack(fill=tk.X, pady=(0, 6))
        self.stats_var = tk.StringVar(value="Статистика загружается...")
        ttk.Label(top, textvariable=self.stats_var).pack(side=tk.LEFT)
        ttk.Button(top, text="Обновить", command=self._refresh_orders).pack(side=tk.RIGHT)
        ttk.Button(top, text="Вывод средств", command=self.on_withdraw_funds,
                   style="Accent.TButton").pack(side=tk.RIGHT, padx=(0, 8))
        ttk.Button(top, text="Цены лотов", command=self.on_manage_lot_prices).pack(
            side=tk.RIGHT, padx=(0, 8))

        columns = ("order_id", "kind", "created", "buyer", "lot_key",
                   "account_login", "price", "status")
        self.orders_tree = ttk.Treeview(self.tab_orders, columns=columns,
                                        show="headings", height=18)
        headers = {"order_id": "Заказ", "kind": "Тип", "created": "Время",
                   "buyer": "Покупатель", "lot_key": "Лот", "account_login": "Аккаунт",
                   "price": "Сумма", "status": "Статус"}
        widths = {"order_id": 105, "kind": 75, "created": 120, "buyer": 135,
                  "lot_key": 120, "account_login": 145, "price": 75, "status": 100}
        for col in columns:
            self.orders_tree.heading(col, text=headers[col])
            self.orders_tree.column(col, width=widths[col], anchor="w")
        self.orders_tree.pack(fill=tk.BOTH, expand=True)
        scroll = ttk.Scrollbar(self.orders_tree, orient="vertical", command=self.orders_tree.yview)
        self.orders_tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side=tk.RIGHT, fill=tk.Y)

    def on_withdraw_funds(self):
        token = self.s_golden.get().strip() or str(self.settings.get("golden_key") or "").strip()
        if not token:
            messagebox.showwarning("Вывод средств", "Вставьте и сохраните золотой ключ FunPay.")
            return
        while True:
            try:
                self._withdraw_results.get_nowait()
            except queue.Empty:
                break
        win = tk.Toplevel(self)
        win.title("Вывод средств FunPay")
        win.configure(bg=theme.BG)
        win.transient(self)
        win.resizable(False, False)
        win.geometry("580x470")
        win.bind("<Escape>", lambda _event: win.destroy())
        body = ttk.Frame(win, padding=14)
        body.pack(fill=tk.BOTH, expand=True)
        ttk.Label(body, text="Вывод средств FunPay", foreground=theme.ACCENT,
                  font=(theme.FONT, 12, "bold")).pack(anchor="w", pady=(0, 6))
        balance_var = tk.StringVar(value="Баланс: загрузка...")
        account_var = tk.StringVar(value=self._funpay_account_label())
        ttk.Label(body, textvariable=balance_var, wraplength=520,
                  justify=tk.LEFT).pack(anchor="w", pady=(0, 4))
        ttk.Label(body, textvariable=account_var, foreground=theme.MUTED).pack(
            anchor="w", pady=(0, 8))
        form = ttk.Frame(body)
        form.pack(fill=tk.X, pady=4)
        form.columnconfigure(1, weight=1)
        ttk.Label(form, text="Валюта:").grid(row=0, column=0, sticky="w", pady=4)
        currency_var = tk.StringVar(value=withdrawal_mod.CURRENCY_LABELS["RUB"])
        cmb_currency = ttk.Combobox(
            form, textvariable=currency_var, state="readonly", width=26,
            values=list(withdrawal_mod.CURRENCY_LABELS.values()))
        cmb_currency.grid(row=0, column=1, sticky="w", padx=6, pady=4)
        ttk.Label(form, text="Кошелёк:").grid(row=1, column=0, sticky="w", pady=4)
        wallet_var = tk.StringVar(value=withdrawal_mod.WALLET_LABELS["QIWI"])
        cmb_wallet = ttk.Combobox(
            form, textvariable=wallet_var, state="readonly", width=36,
            values=list(withdrawal_mod.WALLET_LABELS.values()))
        cmb_wallet.grid(row=1, column=1, sticky="w", padx=6, pady=4)
        ttk.Label(form, text="Сумма:").grid(row=2, column=0, sticky="w", pady=4)
        amount_var = tk.StringVar()
        ent_amount = ttk.Entry(form, textvariable=amount_var, width=20)
        ent_amount.grid(row=2, column=1, sticky="w", padx=6, pady=4)
        ttk.Label(form, text="Адрес кошелька:").grid(row=3, column=0, columnspan=2,
                                                      sticky="w", pady=(4, 0))
        address_var = tk.StringVar()
        ent_address = ttk.Entry(form, textvariable=address_var, width=52)
        ent_address.grid(row=4, column=0, columnspan=2, sticky="we", pady=4)
        ttk.Label(
            body,
            text="Вывод выполняется через FunPay. Проверьте валюту, кошелёк и адрес: "
                 "отменить операцию после подтверждения нельзя.",
            foreground=theme.MUTED, wraplength=520, justify=tk.LEFT,
        ).pack(anchor="w", pady=(8, 8))
        btn_row = ttk.Frame(body)
        btn_row.pack(fill=tk.X, pady=(8, 0))
        balance_btn = ttk.Button(btn_row, text="Обновить баланс")
        withdraw_btn = ttk.Button(btn_row, text="Вывести", style="Accent.TButton")
        close_btn = ttk.Button(btn_row, text="Закрыть", command=win.destroy)
        balance_btn.pack(side=tk.LEFT)
        withdraw_btn.pack(side=tk.LEFT, padx=8)
        close_btn.pack(side=tk.RIGHT)
        state = {"available": {}, "closed": False, "lot_id": None}

        def set_busy(busy, text="Вывести"):
            btn_state = tk.DISABLED if busy else tk.NORMAL
            balance_btn.configure(state=btn_state)
            withdraw_btn.configure(state=btn_state, text=text if busy else "Вывести")

        def refresh_balance():
            if state["closed"] or not win.winfo_exists():
                return
            balance_var.set("Баланс: загрузка...")
            set_busy(True)

            def worker():
                try:
                    from FunPayAPI import Account
                    account_obj = Account(token).get()
                    name = (getattr(account_obj, "username", "")
                            or getattr(account_obj, "nickname", "") or "")
                    balance, lot_id = withdrawal_mod.get_balance_with_fallback(
                        account_obj, state.get("lot_id"))
                    text = withdrawal_mod.format_balance(balance)
                    available = {
                        code: withdrawal_mod.available_for(balance, code)
                        for code in withdrawal_mod.CURRENCY_LABELS
                    }
                    self._withdraw_results.put(
                        ("balance", "ok", (text, available, name, lot_id), ""))
                except Exception as exc:  # noqa: BLE001
                    self._withdraw_results.put(
                        ("balance", "err", None, str(exc)))

            threading.Thread(target=worker, name="WithdrawBalance", daemon=True).start()

        def do_withdraw():
            currency_code = withdrawal_mod.label_to_code(
                withdrawal_mod.CURRENCY_LABELS, currency_var.get(), "RUB")
            wallet_code = withdrawal_mod.label_to_code(
                withdrawal_mod.WALLET_LABELS, wallet_var.get())
            try:
                amount = withdrawal_mod.parse_amount(amount_var.get())
                address = withdrawal_mod.validate_address(address_var.get())
            except ValueError as exc:
                messagebox.showwarning("Вывод средств", str(exc), parent=win)
                return
            if not wallet_code:
                messagebox.showwarning("Вывод средств", "Выберите кошелёк.", parent=win)
                return
            available = state["available"].get(currency_code)
            if available is not None and amount > float(available) + 1e-9:
                messagebox.showwarning(
                    "Вывод средств",
                    f"Сумма больше доступного к выводу: {available:.2f} {currency_code}.",
                    parent=win)
                return
            wallet_label = wallet_var.get()
            masked = withdrawal_mod.mask_address(address)
            if not messagebox.askyesno(
                "Подтверждение вывода",
                f"Вывести {amount:.2f} {currency_code}?\n"
                f"Кошелёк: {wallet_label}\nАдрес: {masked}\n\n"
                "Отменить операцию после подтверждения нельзя.",
                parent=win,
            ):
                return
            self.log.info(
                f"Запрос вывода средств: {amount:.2f} {currency_code}, "
                f"кошелёк {wallet_label}, адрес {masked}")
            set_busy(True, "Вывод...")

            def worker():
                try:
                    from FunPayAPI import Account
                    from FunPayAPI.common import enums
                    account_obj = Account(token).get()
                    currency = getattr(enums.Currency, currency_code)
                    wallet = getattr(enums.Wallet, wallet_code)
                    result = account_obj.withdraw(currency, wallet, amount, address)
                    self._withdraw_results.put(("withdraw", "ok", result, currency_code))
                except Exception as exc:  # noqa: BLE001
                    self._withdraw_results.put(
                        ("withdraw", "err", None, str(exc)))

            threading.Thread(target=worker, name="WithdrawFunds", daemon=True).start()

        def poll_results():
            if state["closed"]:
                return
            try:
                if not win.winfo_exists():
                    state["closed"] = True
                    return
            except Exception:  # noqa: BLE001
                state["closed"] = True
                return
            while True:
                try:
                    action, status, payload, message = self._withdraw_results.get_nowait()
                except queue.Empty:
                    break
                if action == "balance":
                    if status == "ok":
                        text, available, name, lot_id = payload
                        balance_var.set(f"Баланс: {text}")
                        state["available"] = available
                        state["lot_id"] = lot_id
                        if name:
                            self._set_funpay_account(name)
                            account_var.set(self._funpay_account_label())
                    else:
                        balance_var.set(f"Баланс: не удалось получить — {message}")
                    set_busy(False)
                elif action == "withdraw":
                    set_busy(False)
                    if status == "ok":
                        amount_text = ""
                        try:
                            amount_text = f"{float(payload):.2f}"
                        except (TypeError, ValueError):
                            amount_text = str(payload)
                        currency_text = message or ""
                        self.log.info(
                            f"Вывод средств выполнен: {amount_text} {currency_text}".strip())
                        messagebox.showinfo(
                            "Вывод средств",
                            f"Средства выведены: {amount_text} {currency_text}".strip(),
                            parent=win)
                        amount_var.set("")
                        refresh_balance()
                    else:
                        self.log.error(f"Ошибка вывода средств: {message}")
                        messagebox.showerror(
                            "Вывод средств",
                            f"Не удалось вывести средства:\n{message}",
                            parent=win)
            try:
                if win.winfo_exists():
                    win.after(200, poll_results)
            except Exception:  # noqa: BLE001
                pass

        balance_btn.configure(command=refresh_balance)
        withdraw_btn.configure(command=do_withdraw)
        win.protocol("WM_DELETE_WINDOW", lambda: (state.__setitem__("closed", True),
                                                 win.destroy()))
        win.grab_set()
        ent_amount.focus_set()
        win.after(50, refresh_balance)
        win.after(200, poll_results)

    def _refresh_orders(self):
        rows = []
        for order in self.storage.list_orders(200):
            created = ""
            if order.get("created_at"):
                try:
                    created = datetime.fromtimestamp(order["created_at"]).strftime("%d.%m.%Y %H:%M")
                except (TypeError, ValueError, OSError):
                    created = ""
            try:
                price = f"{float(order.get('price') or 0):.2f}"
            except (TypeError, ValueError):
                price = "0.00"
            kind = "аренда" if order.get("order_kind") == "rent" else "продажа"
            rows.append((str(order["id"]), (
                order["order_id"], kind, created, order.get("buyer") or "",
                order.get("lot_key") or "", order.get("account_login") or "",
                price, order.get("status") or "",
            )))
        self._sync_treeview(self.orders_tree, rows)
        stats = self.storage.stats()
        stats_text = (
            f"Сегодня: продаж {stats['today_sales_count']} (сумма {stats['today_sales_revenue']:.2f}), "
            f"аренд {stats['today_rent_count']} (сумма {stats['today_rent_revenue']:.2f})  |  "
            f"Всего: продаж {stats['total_sales_count']} ({stats['total_sales_revenue']:.2f}), "
            f"аренд {stats['total_rent_count']} ({stats['total_rent_revenue']:.2f})\n"
            f"Прибыль: сегодня {stats['today_profit']:.2f} (закупка {stats['today_cost']:.2f}), "
            f"всего {stats['total_profit']:.2f} (закупка {stats['total_cost']:.2f})"
        )
        if self.stats_var.get() != stats_text:
            self.stats_var.set(stats_text)

    # ---------- Вкладка «Настройки» ----------
    def _build_settings_tab(self):
        self.s_golden = tk.StringVar()
        self.funpay_account_var = tk.StringVar(value=self._funpay_account_label())
        self.s_theme = tk.StringVar(value=theme.theme_label(theme.current_theme_id()))
        self.s_poll = tk.StringVar()
        self.s_interval = tk.StringVar()
        self.s_jitter = tk.StringVar()
        self.s_raise_categories = tk.StringVar()
        self.s_auto_raise = tk.BooleanVar()
        self.s_auto_toggle = tk.BooleanVar()
        self.s_low_stock = tk.StringVar()
        self.s_auto_reply = tk.BooleanVar()
        self.s_auto_reply_delay = tk.StringVar()
        self.s_auto_reply_cooldown = tk.StringVar()
        self.s_auto_reply_scenarios = tk.BooleanVar()
        self.s_work_hours = tk.BooleanVar()
        self.s_work_start = tk.StringVar()
        self.s_work_end = tk.StringVar()
        self.s_post_delivery_delay = tk.StringVar()
        self.s_telegram_enabled = tk.BooleanVar()
        self.s_telegram_token = tk.StringVar()
        self.s_telegram_chat_id = tk.StringVar()
        self.s_lolka_enabled = tk.BooleanVar()
        self.s_lolka_webhook_url = tk.StringVar()
        self.s_daily_summary = tk.BooleanVar()
        self.s_daily_hour = tk.StringVar()
        self.s_auto_import = tk.BooleanVar()
        self.s_import_dir = tk.StringVar()
        self.s_minimize_tray = tk.BooleanVar()
        self.s_autostart = tk.BooleanVar()
        self.s_github_repo = tk.StringVar()
        self.s_update_on_startup = tk.BooleanVar()
        # Аренда
        self.s_reminder_1 = tk.StringVar()
        self.s_reminder_2 = tk.StringVar()
        # Отзывы
        self.s_review_reply_enabled = tk.BooleanVar()
        self.s_review_reply_mode = tk.StringVar()
        self.s_review_bonus_enabled = tk.BooleanVar()
        self.s_review_bonus_mode = tk.StringVar()
        self.s_review_bonus_minutes = tk.StringVar()
        self.s_review_min_stars = tk.StringVar()
        # Проверка аккаунтов
        self.s_account_check_enabled = tk.BooleanVar()
        self.s_check_interval_hours = tk.StringVar()
        self.s_pre_delivery_check = tk.BooleanVar()
        self.s_rental_auto_change_password = tk.BooleanVar()
        self.s_auto_replace = tk.BooleanVar()
        self.s_auto_replace_window = tk.StringVar()
        self.s_imap_host = tk.StringVar()
        self.s_imap_port = tk.StringVar()
        self.vault_status_var = tk.StringVar(value="")

        wrapper = ttk.Frame(self.tab_settings)
        wrapper.pack(fill=tk.BOTH, expand=True)
        self.settings_body = wrapper
        self.settings_resize_placeholder = ttk.Label(
            self.tab_settings, text="Изменение размера…", foreground=theme.MUTED)
        self._settings_body_fitted = False
        self._settings_last_size = None
        self._settings_resize_after = None
        self._settings_resizing = False
        self.tab_settings.bind("<Configure>", self._on_settings_frame_configure, add="+")
        sub = ttk.Notebook(wrapper)
        sub.pack(fill=tk.BOTH, expand=True)
        tab_main = ttk.Frame(sub, padding=10)
        tab_delivery = ttk.Frame(sub, padding=10)
        tab_rental = ttk.Frame(sub, padding=10)
        tab_reviews = ttk.Frame(sub, padding=10)
        tab_replies = ttk.Frame(sub, padding=10)
        tab_checks = ttk.Frame(sub, padding=10)
        tab_notify = ttk.Frame(sub, padding=10)
        tab_import = ttk.Frame(sub, padding=10)
        tab_security = ttk.Frame(sub, padding=10)
        sub.add(tab_main, text="Основные")
        sub.add(tab_delivery, text="Выдача и склад")
        sub.add(tab_rental, text="Аренда")
        sub.add(tab_reviews, text="Отзывы")
        sub.add(tab_replies, text="Автоответы")
        sub.add(tab_checks, text="Проверка аккаунтов")
        sub.add(tab_notify, text="Уведомления")
        sub.add(tab_import, text="Автозагрузка и трей")
        sub.add(tab_security, text="Безопасность")

        # --- Основные ---
        def add_entry(parent, row, label, var, show="", width=14):
            ttk.Label(parent, text=label).grid(row=row, column=0, sticky="w", pady=4)
            ttk.Entry(parent, textvariable=var, width=width, show=show).grid(
                row=row, column=1, sticky="w", padx=6, pady=4)

        add_entry(tab_main, 0, "Золотой ключ FunPay (хранится локально, шифруется):",
                  self.s_golden, show="*", width=60)
        ttk.Label(tab_main, textvariable=self.funpay_account_var,
                  foreground=theme.MUTED).grid(row=0, column=2, sticky="w", padx=(8, 0))
        add_entry(tab_main, 1, "Задержка опроса, секунд (1–120):", self.s_poll)
        add_entry(tab_main, 2, "Интервал автоподнятия лотов, минут:", self.s_interval)
        add_entry(tab_main, 3, "Разброс интервала поднятия, секунд (±):", self.s_jitter)
        add_entry(tab_main, 4, "Категории для поднятия (ID или названия через запятую; пусто = все):",
                  self.s_raise_categories, width=60)
        ttk.Checkbutton(tab_main, text="Автоподнятие лотов включено",
                        variable=self.s_auto_raise).grid(row=5, column=0, columnspan=2, sticky="w", pady=4)
        ttk.Checkbutton(tab_main, text="Скрывать лот при нуле остатка и возвращать после пополнения",
                        variable=self.s_auto_toggle).grid(row=6, column=0, columnspan=2, sticky="w", pady=4)
        add_entry(tab_main, 7, "Порог предупреждения об остатке (0 = выключить):", self.s_low_stock)
        theme_frame = ttk.Frame(tab_main)
        theme_frame.grid(row=8, column=0, columnspan=3, sticky="w", pady=(10, 2))
        ttk.Label(theme_frame, text="Тема оформления:").pack(side=tk.LEFT)
        self.cmb_theme = ttk.Combobox(theme_frame, textvariable=self.s_theme, state="readonly",
                                      width=26, values=theme.theme_names())
        self.cmb_theme.pack(side=tk.LEFT, padx=8)
        self.cmb_theme.bind("<<ComboboxSelected>>", self._on_theme_selected)
        check_frame = ttk.Frame(tab_main)
        check_frame.grid(row=9, column=0, columnspan=2, sticky="w", pady=(10, 2))
        ttk.Button(check_frame, text="Проверить подключение",
                   command=self.on_test_connection,
                   style="Accent.TButton").pack(side=tk.LEFT)
        ttk.Label(check_frame, text=f"Версия: {APP_TITLE}", foreground=theme.MUTED).pack(side=tk.LEFT, padx=12)
        ttk.Label(tab_main,
                  text="Пароли, Steam Guard секреты и золотой ключ шифруются Windows DPAPI "
                       "и не покидают этот компьютер.",
                  foreground=theme.MUTED).grid(row=10, column=0, columnspan=3, sticky="w", pady=4)

        # --- Выдача и склад ---
        ttk.Label(
            tab_delivery,
            text="Шаблон сообщения о выдаче ({login}, {password}, {steam_guard}, {email}, "
                 "{email_password}, {backup_codes}, {region}):",
        ).grid(row=0, column=0, sticky="w", pady=(0, 2))
        ttk.Button(tab_delivery, text="Предпросмотр",
                   command=lambda: self.on_preview_delivery(False)).grid(
            row=0, column=1, sticky="e", padx=(8, 0))
        self.t_delivery = tk.Text(tab_delivery, height=6, width=90)
        self.t_delivery.grid(row=1, column=0, sticky="we", pady=2)
        ttk.Label(tab_delivery, text="Сообщение, если товар закончился:").grid(
            row=2, column=0, sticky="w", pady=(8, 2))
        self.t_sold_out = tk.Text(tab_delivery, height=2, width=90)
        self.t_sold_out.grid(row=3, column=0, sticky="we", pady=2)
        ttk.Label(
            tab_delivery,
            text="Сообщение после выдачи (пусто = выключено; {login}, {buyer}, {order_id}, {lot_key}):",
        ).grid(row=4, column=0, sticky="w", pady=(8, 2))
        self.t_post_delivery = tk.Text(tab_delivery, height=3, width=90)
        self.t_post_delivery.grid(row=5, column=0, sticky="we", pady=2)
        delay_frame = ttk.Frame(tab_delivery)
        delay_frame.grid(row=6, column=0, sticky="w", pady=4)
        ttk.Label(delay_frame, text="Задержка сообщения после выдачи, минут:").pack(side=tk.LEFT)
        ttk.Entry(delay_frame, textvariable=self.s_post_delivery_delay, width=10).pack(
            side=tk.LEFT, padx=6)
        tab_delivery.columnconfigure(0, weight=1)

        # --- Аренда ---
        ttk.Label(
            tab_rental,
            text="Планы аренды, по строке: «ключ лота | срок | название» "
                 "(срок: 30 мин, 1 час, 24 часа, 7 дней, 1h, 24h, 7d):",
            wraplength=880, justify=tk.LEFT,
        ).grid(row=0, column=0, sticky="w", pady=(0, 2))
        self.t_rental_plans = tk.Text(tab_rental, height=4, width=95)
        self.t_rental_plans.grid(row=1, column=0, sticky="we", pady=2)
        ttk.Label(
            tab_rental,
            text="Шаблон выдачи аренды ({login}, {password}, {steam_guard}, {rent_until}, "
                 "{rent_duration}, {email}, {email_password}, {backup_codes}, {region}):",
        ).grid(row=2, column=0, sticky="w", pady=(6, 2))
        ttk.Button(tab_rental, text="Предпросмотр",
                   command=lambda: self.on_preview_delivery(True)).grid(
            row=2, column=1, sticky="e", padx=(8, 0))
        self.t_rental_delivery = tk.Text(tab_rental, height=5, width=95)
        self.t_rental_delivery.grid(row=3, column=0, sticky="we", pady=2)
        rental_opts = ttk.Frame(tab_rental)
        rental_opts.grid(row=4, column=0, sticky="w", pady=4)
        ttk.Label(rental_opts, text="Напоминание 1, минут до конца (0 = выкл):").pack(side=tk.LEFT)
        ttk.Entry(rental_opts, textvariable=self.s_reminder_1, width=6).pack(side=tk.LEFT, padx=4)
        ttk.Label(rental_opts, text="Напоминание 2, минут до конца (0 = выкл):").pack(side=tk.LEFT, padx=(10, 0))
        ttk.Entry(rental_opts, textvariable=self.s_reminder_2, width=6).pack(side=tk.LEFT, padx=4)
        ttk.Label(tab_rental, text="Текст напоминания ({rent_until}, {minutes_left}, {buyer}):").grid(
            row=5, column=0, sticky="w", pady=(4, 2))
        self.t_rental_reminder = tk.Text(tab_rental, height=2, width=95)
        self.t_rental_reminder.grid(row=6, column=0, sticky="we", pady=2)
        ttk.Label(tab_rental, text="Сообщение по окончании аренды ({rent_until}, {buyer}):").grid(
            row=7, column=0, sticky="w", pady=(4, 2))
        self.t_rental_expired = tk.Text(tab_rental, height=2, width=95)
        self.t_rental_expired.grid(row=8, column=0, sticky="we", pady=2)
        ttk.Label(tab_rental, text="Сообщение при продлении ({rent_until}, {rent_duration}):").grid(
            row=9, column=0, sticky="w", pady=(4, 2))
        self.t_rental_extended = tk.Text(tab_rental, height=2, width=95)
        self.t_rental_extended.grid(row=10, column=0, sticky="we", pady=2)
        ttk.Label(tab_rental, text="Сообщение, если все аккаунты для аренды заняты:").grid(
            row=11, column=0, sticky="w", pady=(4, 2))
        self.t_rental_busy = tk.Text(tab_rental, height=2, width=95)
        self.t_rental_busy.grid(row=12, column=0, sticky="we", pady=2)
        tab_rental.columnconfigure(0, weight=1)

        # --- Отзывы ---
        ttk.Checkbutton(tab_reviews, text="Автоответ на отзывы включён",
                        variable=self.s_review_reply_enabled).grid(row=0, column=0, sticky="w", pady=3)
        reply_mode_frame = ttk.Frame(tab_reviews)
        reply_mode_frame.grid(row=1, column=0, sticky="w", pady=2)
        ttk.Label(reply_mode_frame, text="Отвечать на отзывы:").pack(side=tk.LEFT)
        ttk.Combobox(reply_mode_frame, textvariable=self.s_review_reply_mode, state="readonly",
                     width=22, values=("только положительные", "все отзывы")).pack(side=tk.LEFT, padx=6)
        ttk.Label(reply_mode_frame, text="Положительный отзыв — от").pack(side=tk.LEFT, padx=(10, 0))
        ttk.Entry(reply_mode_frame, textvariable=self.s_review_min_stars, width=4).pack(side=tk.LEFT, padx=4)
        ttk.Label(reply_mode_frame, text="звёзд").pack(side=tk.LEFT)
        ttk.Label(
            tab_reviews,
            text="Текст автоответа на отзыв о покупке ({buyer}, {stars}, {order_id}, {review}, {lot_key}, "
                 "{thanks}, {order_kind}):",
        ).grid(row=2, column=0, sticky="w", pady=(6, 2))
        self.t_review_reply = tk.Text(tab_reviews, height=2, width=95)
        self.t_review_reply.grid(row=3, column=0, sticky="we", pady=2)
        ttk.Label(
            tab_reviews,
            text="Текст автоответа на отзыв об аренде ({buyer}, {stars}, {order_id}, {review}, {lot_key}, "
                 "{rent_label}, {rent_duration}, {rent_until}, {thanks}):",
        ).grid(row=4, column=0, sticky="w", pady=(6, 2))
        self.t_review_reply_rental = tk.Text(tab_reviews, height=2, width=95)
        self.t_review_reply_rental.grid(row=5, column=0, sticky="we", pady=2)
        ttk.Checkbutton(tab_reviews, text="Продлевать аренду за отзыв (бонус)",
                        variable=self.s_review_bonus_enabled).grid(row=6, column=0, sticky="w", pady=(8, 3))
        bonus_frame = ttk.Frame(tab_reviews)
        bonus_frame.grid(row=7, column=0, sticky="w", pady=2)
        ttk.Label(bonus_frame, text="Давать бонус за:").pack(side=tk.LEFT)
        ttk.Combobox(bonus_frame, textvariable=self.s_review_bonus_mode, state="readonly",
                     width=22, values=("только положительные", "все отзывы")).pack(side=tk.LEFT, padx=6)
        ttk.Label(bonus_frame, text="Бонус по умолчанию, минут:").pack(side=tk.LEFT, padx=(10, 0))
        ttk.Entry(bonus_frame, textvariable=self.s_review_bonus_minutes, width=7).pack(side=tk.LEFT, padx=4)

        rules_frame = ttk.LabelFrame(tab_reviews, text="Индивидуальный бонус за отзыв по лотам", padding=6)
        rules_frame.grid(row=8, column=0, sticky="we", pady=(6, 2))
        rules_top = ttk.Frame(rules_frame)
        rules_top.pack(fill=tk.X)
        ttk.Label(rules_top, text="Лот:").pack(side=tk.LEFT)
        self.v_bonus_lot = tk.StringVar()
        self._bonus_lot_choices = {}
        self.cmb_bonus_lot = ttk.Combobox(rules_top, textvariable=self.v_bonus_lot,
                                          state="readonly", width=34)
        self.cmb_bonus_lot.pack(side=tk.LEFT, padx=4)
        ttk.Button(rules_top, text="Обновить список",
                   command=self._refresh_bonus_lot_choices).pack(side=tk.LEFT, padx=2)
        ttk.Label(rules_top, text="Часов за отзыв:").pack(side=tk.LEFT, padx=(10, 0))
        self.v_bonus_lot_hours = tk.StringVar()
        ttk.Entry(rules_top, textvariable=self.v_bonus_lot_hours, width=7).pack(side=tk.LEFT, padx=4)
        ttk.Button(rules_top, text="Добавить / изменить",
                   command=self._add_bonus_rule).pack(side=tk.LEFT, padx=2)
        ttk.Button(rules_top, text="Удалить",
                   command=self._delete_bonus_rule).pack(side=tk.LEFT, padx=2)
        rules_tree_wrap = ttk.Frame(rules_frame)
        rules_tree_wrap.pack(fill=tk.X, pady=(4, 0))
        self.bonus_rules_tree = ttk.Treeview(
            rules_tree_wrap, columns=("lot", "hours"), show="headings", height=3)
        self.bonus_rules_tree.heading("lot", text="Лот")
        self.bonus_rules_tree.heading("hours", text="Часов за отзыв")
        self.bonus_rules_tree.column("lot", width=300, anchor="w")
        self.bonus_rules_tree.column("hours", width=140, anchor="w")
        self.bonus_rules_tree.pack(side=tk.LEFT, fill=tk.X, expand=True)
        rules_scroll = ttk.Scrollbar(rules_tree_wrap, orient="vertical",
                                     command=self.bonus_rules_tree.yview)
        self.bonus_rules_tree.configure(yscrollcommand=rules_scroll.set)
        rules_scroll.pack(side=tk.RIGHT, fill=tk.Y)
        ttk.Label(
            rules_frame, foreground=theme.MUTED,
            text="Выберите существующий лот из списка и укажите, сколько часов добавить к аренде за отзыв. "
                 "Если лота нет в таблице — используется бонус по умолчанию. Условие оценки берётся из «Давать бонус за».",
        ).pack(anchor="w", pady=(4, 0))

        ttk.Label(tab_reviews,
                  text="Текст сообщения о бонусе ({buyer}, {bonus_minutes}, {bonus_duration}, "
                       "{rent_until}, {order_id}, {lot_key}, {rent_duration}):").grid(
            row=9, column=0, sticky="w", pady=(6, 2))
        self.t_review_bonus_text = tk.Text(tab_reviews, height=3, width=95)
        self.t_review_bonus_text.grid(row=10, column=0, sticky="we", pady=2)
        ttk.Label(
            tab_reviews, foreground=theme.MUTED,
            text="Бот сам определяет покупку или аренду: для покупки используется верхний шаблон, "
                 "для аренды — шаблон аренды с названием/сроком. Автоответ и бонус срабатывают один раз "
                 "на заказ; бонус продлевает только активную аренду.",
        ).grid(row=11, column=0, sticky="w", pady=6)
        tab_reviews.columnconfigure(0, weight=1)

        # --- Проверка аккаунтов ---
        ttk.Checkbutton(tab_checks, text="Периодически проверять свободные аккаунты",
                        variable=self.s_account_check_enabled).grid(row=0, column=0, columnspan=2, sticky="w", pady=4)
        add_entry(tab_checks, 1, "Интервал проверки, часов:", self.s_check_interval_hours)
        ttk.Checkbutton(tab_checks,
                        text="При окончании аренды менять пароль (нужна почта и пароль почты в карточке аккаунта)",
                        variable=self.s_rental_auto_change_password).grid(
            row=2, column=0, columnspan=2, sticky="w", pady=4)
        add_entry(tab_checks, 3, "IMAP-сервер (пусто = автоопределение по домену почты):",
                  self.s_imap_host, width=40)
        add_entry(tab_checks, 4, "Порт IMAP:", self.s_imap_port, width=8)
        ttk.Label(
            tab_checks, foreground=theme.MUTED, wraplength=880, justify=tk.LEFT,
            text="Поддерживаются Mail.ru, Яндекс, Gmail, Outlook/Hotmail, Rambler и другие домены "
                 "(если IMAP-сервер не определился — укажите его вручную). Для Gmail/Яндекс может "
                 "потребоваться пароль приложения. При неудачной проверке аккаунт получает статус "
                 "«требует внимания», и плановые проверки по нему останавливаются до вашего вмешательства. "
                 "Проверка и смена пароля выполняются через веб-интерфейс Steam; если Steam запросит капчу "
                 "или подтверждение в приложении, автосмена не сработает и аккаунт останется на проверке.",
        ).grid(row=5, column=0, columnspan=2, sticky="w", pady=8)
        ttk.Label(
            tab_checks, foreground=theme.MUTED, wraplength=880, justify=tk.LEFT,
            text="Steam Guard в карточке показывается как «да», если в аккаунте указан shared_secret "
                 "(вручную или из maFile), и как «нет», если секрета нет.",
        ).grid(row=6, column=0, columnspan=2, sticky="w", pady=4)
        ttk.Checkbutton(
            tab_checks,
            text="Проверять аккаунт в Steam перед выдачей (медленнее, но не выдаст нерабочий)",
            variable=self.s_pre_delivery_check,
        ).grid(row=7, column=0, columnspan=2, sticky="w", pady=4)
        ttk.Checkbutton(
            tab_checks,
            text="Автоматически заменять проблемный аккаунт при жалобе покупателя",
            variable=self.s_auto_replace,
        ).grid(row=8, column=0, columnspan=2, sticky="w", pady=4)
        add_entry(tab_checks, 9, "Окно автозамены после покупки, часов (0 = без ограничения):",
                  self.s_auto_replace_window, width=8)

        # --- Автоответы ---
        ttk.Checkbutton(tab_replies, text="Автоответ на сообщения включён",
                        variable=self.s_auto_reply).grid(row=0, column=0, sticky="w", pady=3)
        ttk.Label(tab_replies, text="Текст автоответа по умолчанию:").grid(
            row=1, column=0, sticky="w", pady=(4, 2))
        self.t_auto_reply = tk.Text(tab_replies, height=3, width=90)
        self.t_auto_reply.grid(row=2, column=0, sticky="we", pady=2)
        ttk.Label(
            tab_replies,
            text="Правила по ключевым словам (каждая строка: «слово1, слово2 | текст ответа»):",
        ).grid(row=3, column=0, sticky="w", pady=(6, 2))
        self.t_auto_reply_rules = tk.Text(tab_replies, height=4, width=90)
        self.t_auto_reply_rules.grid(row=4, column=0, sticky="we", pady=2)
        reply_opts = ttk.Frame(tab_replies)
        reply_opts.grid(row=5, column=0, sticky="w", pady=6)
        ttk.Label(reply_opts, text="Задержка перед автоответом, секунд (0–300):").grid(
            row=0, column=0, sticky="w")
        ttk.Entry(reply_opts, textvariable=self.s_auto_reply_delay, width=8).grid(
            row=0, column=1, padx=6, sticky="w")
        ttk.Label(reply_opts, text="Кулдаун на чат, минут:").grid(row=0, column=2, sticky="w", padx=(12, 0))
        ttk.Entry(reply_opts, textvariable=self.s_auto_reply_cooldown, width=8).grid(
            row=0, column=3, padx=6, sticky="w")
        ttk.Checkbutton(tab_replies, text="Учитывать рабочие часы",
                        variable=self.s_work_hours).grid(row=6, column=0, sticky="w", pady=3)
        work_frame = ttk.Frame(tab_replies)
        work_frame.grid(row=7, column=0, sticky="w", pady=2)
        ttk.Label(work_frame, text="Рабочий день с (ЧЧ:ММ):").pack(side=tk.LEFT)
        ttk.Entry(work_frame, textvariable=self.s_work_start, width=8).pack(side=tk.LEFT, padx=6)
        ttk.Label(work_frame, text="до (ЧЧ:ММ):").pack(side=tk.LEFT, padx=(12, 0))
        ttk.Entry(work_frame, textvariable=self.s_work_end, width=8).pack(side=tk.LEFT, padx=6)
        ttk.Label(work_frame, text="(поддерживается ночной интервал, например 22:00–08:00)",
                  foreground=theme.MUTED).pack(side=tk.LEFT, padx=8)
        ttk.Label(tab_replies, text="Ответ вне рабочих часов (пусто = не отвечать):").grid(
            row=8, column=0, sticky="w", pady=(6, 2))
        self.t_night_reply = tk.Text(tab_replies, height=2, width=90)
        self.t_night_reply.grid(row=9, column=0, sticky="we", pady=2)
        ttk.Checkbutton(
            tab_replies,
            text="Встроенные сценарии для типовых вопросов (код не приходит, продление, возврат)",
            variable=self.s_auto_reply_scenarios,
        ).grid(row=10, column=0, sticky="w", pady=3)
        tab_replies.columnconfigure(0, weight=1)

        # --- Уведомления ---
        ttk.Checkbutton(tab_notify, text="Уведомления в Telegram включены",
                        variable=self.s_telegram_enabled).grid(row=0, column=0, columnspan=2, sticky="w", pady=4)
        ttk.Label(tab_notify, text="Токен бота Telegram:").grid(row=1, column=0, sticky="w", pady=4)
        ttk.Entry(tab_notify, textvariable=self.s_telegram_token, width=60, show="*").grid(
            row=1, column=1, sticky="w", padx=6, pady=4)
        ttk.Label(tab_notify, text="ID чата получателя:").grid(row=2, column=0, sticky="w", pady=4)
        ttk.Entry(tab_notify, textvariable=self.s_telegram_chat_id, width=30).grid(
            row=2, column=1, sticky="w", padx=6, pady=4)
        ttk.Label(
            tab_notify,
            text="Приходят уведомления о заказах, низком остатке, возвратах и сводка.\n"
                 "Команды владельца: /status, /stock, /sales, /rentals, /help (только из указанного чата).",
            foreground=theme.MUTED,
        ).grid(row=3, column=0, columnspan=2, sticky="w", pady=6)
        ttk.Checkbutton(tab_notify, text="Уведомления в Lolka включены (входящий вебхук)",
                        variable=self.s_lolka_enabled).grid(row=4, column=0, columnspan=2, sticky="w", pady=4)
        ttk.Label(tab_notify, text="URL вебхука Lolka:").grid(row=5, column=0, sticky="w", pady=4)
        ttk.Entry(tab_notify, textvariable=self.s_lolka_webhook_url, width=60, show="*").grid(
            row=5, column=1, sticky="w", padx=6, pady=4)
        lolka_test_row = ttk.Frame(tab_notify)
        lolka_test_row.grid(row=6, column=0, columnspan=2, sticky="w", pady=2)
        ttk.Button(lolka_test_row, text="Отправить тест в Lolka",
                   command=self.on_test_lolka).pack(side=tk.LEFT)
        ttk.Label(lolka_test_row,
                  text="Настройки канала в Lolka → Интеграция → Вебхуки → Новый вебхук → Копировать URL",
                  foreground=theme.MUTED).pack(side=tk.LEFT, padx=8)
        ttk.Label(
            tab_notify, foreground=theme.MUTED, wraplength=860, justify=tk.LEFT,
            text="Ссылка вебхука работает как пароль: хранится в config.json в зашифрованном виде "
                 "и не пишется в журнал. Через Lolka приходят только уведомления; команды "
                 "/status, /stock, /sales, /rentals, /help остаются в Telegram.",
        ).grid(row=7, column=0, columnspan=2, sticky="w", pady=4)
        ttk.Checkbutton(tab_notify, text="Ежедневная сводка включена",
                        variable=self.s_daily_summary).grid(row=8, column=0, columnspan=2, sticky="w", pady=4)
        ttk.Label(tab_notify, text="Час отправки сводки (0–23):").grid(row=9, column=0, sticky="w", pady=4)
        ttk.Entry(tab_notify, textvariable=self.s_daily_hour, width=8).grid(
            row=9, column=1, sticky="w", padx=6, pady=4)

        # --- Автозагрузка и трей ---
        ttk.Checkbutton(tab_import, text="Автоимпорт из папки включён",
                        variable=self.s_auto_import).grid(row=0, column=0, columnspan=2, sticky="w", pady=4)
        ttk.Label(tab_import, text="Папка автоимпорта (пусто = data/import):").grid(
            row=1, column=0, sticky="w", pady=4)
        ttk.Entry(tab_import, textvariable=self.s_import_dir, width=55).grid(
            row=1, column=1, sticky="w", padx=6, pady=4)
        ttk.Label(
            tab_import,
            text="Кидайте в папку файлы .txt (имя файла = ключ лота; строки логин;пароль;...), "
                 ".csv (заголовки login, password, steam_guard, email, email_password, "
                 "backup_codes, region, lot_key) или .xlsx.\n"
                 "Дубли по логину внутри лота пропускаются. Обработанные файлы переносятся "
                 "в processed, ошибочные — в error.",
            foreground=theme.MUTED, wraplength=820, justify=tk.LEFT,
        ).grid(row=2, column=0, columnspan=2, sticky="w", pady=6)
        ttk.Checkbutton(tab_import,
                        text="Добавлять значок в трей при сворачивании "
                             "(окно остаётся в панели задач и Alt-Tab)",
                        variable=self.s_minimize_tray).grid(row=3, column=0, columnspan=2, sticky="w", pady=4)
        ttk.Checkbutton(tab_import, text="Запускать вместе с Windows",
                        variable=self.s_autostart).grid(row=4, column=0, columnspan=2, sticky="w", pady=4)
        upd_frame = ttk.LabelFrame(tab_import, text="Обновление через GitHub", padding=8)
        upd_frame.grid(row=5, column=0, columnspan=2, sticky="we", pady=(8, 4))
        ttk.Label(upd_frame, text="Репозиторий GitHub (owner/repo):").grid(
            row=0, column=0, sticky="w", pady=4)
        ttk.Entry(upd_frame, textvariable=self.s_github_repo, width=46).grid(
            row=0, column=1, sticky="w", padx=6, pady=4)
        ttk.Checkbutton(upd_frame, text="Проверять обновления при запуске",
                        variable=self.s_update_on_startup).grid(
            row=1, column=0, columnspan=2, sticky="w", pady=(4, 2))
        upd_buttons = ttk.Frame(upd_frame)
        upd_buttons.grid(row=2, column=0, columnspan=2, sticky="w", pady=(2, 2))
        self.btn_update_settings = ttk.Button(upd_buttons, text="Проверить обновления",
                                              command=self.on_check_updates)
        self.btn_update_settings.pack(side=tk.LEFT)
        ttk.Button(upd_buttons, text="Открыть релизы GitHub",
                   command=self.on_open_releases).pack(side=tk.LEFT, padx=6)
        ttk.Label(
            upd_frame, foreground=theme.MUTED, wraplength=780, justify=tk.LEFT,
            text="Приложение проверит последний релиз на GitHub и при наличии новой версии "
                 "скачает FunPay.exe, сверит SHA-256 и перезапустится. "
                 "Обновление устанавливается только в собранной версии FunPay.exe.",
        ).grid(row=3, column=0, columnspan=2, sticky="w", pady=(2, 0))
        ttk.Label(tab_import, text=f"{APP_TITLE}: спасибо, что пользуетесь приложением.",
                  foreground=theme.MUTED).grid(row=6, column=0, sticky="w", pady=(10, 0))

        # --- Безопасность ---
        ttk.Label(tab_security, textvariable=self.vault_status_var,
                  wraplength=860, justify=tk.LEFT).pack(anchor="w", pady=(0, 10))
        sec_buttons = ttk.Frame(tab_security)
        sec_buttons.pack(anchor="w", pady=(0, 8))
        self.btn_setup_master = ttk.Button(
            sec_buttons, text="Задать мастер-пароль",
            command=self.on_setup_master_password, style="Accent.TButton")
        self.btn_setup_master.pack(side=tk.LEFT)
        self.btn_hosting_key = ttk.Button(
            sec_buttons, text="Ключ хостинга…",
            command=self.on_setup_hosting_key)
        self.btn_hosting_key.pack(side=tk.LEFT, padx=8)
        ttk.Label(
            tab_security, foreground=theme.MUTED, wraplength=860, justify=tk.LEFT,
            text=(
                "Мастер-пароль шифрует пароли, Steam Guard, identity_secret, коды восстановления, "
                "золотой ключ и токены через AES-256-GCM. На своём ПК после ввода пароля ключ "
                "привязывается к компьютеру и текущей загрузке Windows: при повторном открытии "
                "в той же загрузке пароль не спрашивается, а после перезагрузки, смены ПК или "
                "переустановки Windows — спрашивается снова и перепривязывается после верного пароля.\n\n"
                "Для круглосуточной работы на хостинге нажмите «Ключ хостинга…» и сохраните файл "
                "ключа вне папки data. На сервере задайте переменную окружения "
                "FUNPAY_VAULT_KEY_FILE=путь_к_файлу (или FUNPAY_VAULT_KEY=base64/hex) — тогда vault "
                "разблокируется автоматически без ввода мастер-пароля.\n\n"
                "Важно: мастер-пароль не хранится в программе и не восстанавливается. "
                "Сохраните его в надёжном месте. Резервные копии data/backups содержат только "
                "зашифрованные ключи."
            ),
        ).pack(anchor="w")

        save_row = ttk.Frame(wrapper, padding=(0, 8, 0, 0))
        save_row.pack(fill=tk.X)
        ttk.Button(save_row, text="Сохранить настройки", command=self.on_save_settings,
                   style="Accent.TButton").pack(side=tk.LEFT)
        ttk.Label(save_row, text="Настройки сохраняются в data/config.json и никуда не отправляются.",
                  foreground=theme.MUTED).pack(side=tk.LEFT, padx=10)

    def _offer_vault_setup(self):
        self._vault_prompt_after = None
        if getattr(self, "vault", None) is not None:
            return
        if bool(self.settings.get("vault_setup_offered")):
            return
        answer = messagebox.askyesno(
            "Защита данных",
            "Защитить пароли, Steam Guard и токены мастер-паролем?\n\n"
            "Мастер-пароль будет спрашиваться при первом запуске, после перезагрузки ПК, "
            "смены компьютера или Windows. Его нельзя восстановить — сохраните его.\n\n"
            "Нажмите «Нет», чтобы пока оставить защиту Windows DPAPI.")
        if answer:
            self.notebook.select(self.tab_settings)
            self.on_setup_master_password()
        if not answer or getattr(self, "vault", None) is not None:
            try:
                self.settings.set("vault_setup_offered", True)
            except Exception:  # noqa: BLE001
                pass

    def _refresh_vault_status(self):
        if not hasattr(self, "vault_status_var"):
            return
        vault = getattr(self, "vault", None)
        if vault is None or not vault.exists:
            self.vault_status_var.set(
                "Мастер-пароль: не настроен. Сейчас секреты защищаются Windows DPAPI "
                "(привязка к учётной записи Windows). Настройте мастер-пароль для AES-256-GCM.")
        else:
            try:
                status = vault.status()
            except Exception:  # noqa: BLE001
                status = {}
            parts = ["Мастер-пароль: активен (AES-256-GCM)"]
            parts.append("Привязка к ПК: да" if status.get("device_binding") else "Привязка к ПК: нет")
            parts.append("Ключ хостинга: добавлен" if status.get("hosting_key") else "Ключ хостинга: не добавлен")
            parts.append("Состояние: разблокирован" if status.get("unlocked") else "Состояние: заблокирован")
            self.vault_status_var.set("; ".join(parts))
        if hasattr(self, "btn_setup_master"):
            has_vault = vault is not None and vault.exists
            self.btn_setup_master.configure(
                text="Сменить мастер-пароль" if has_vault else "Задать мастер-пароль")
            self.btn_hosting_key.configure(
                state=tk.NORMAL if has_vault and vault.is_unlocked else tk.DISABLED)

    def _prompt_new_master_password(self, title="Мастер-пароль"):
        while True:
            pwd = simpledialog.askstring(
                title, "Новый мастер-пароль (минимальная длина — 8 символов):",
                show="*", parent=self)
            if pwd is None:
                return None
            if len(pwd) < 8:
                messagebox.showwarning(
                    "Защита данных", "Мастер-пароль должен быть не короче 8 символов.", parent=self)
                continue
            confirm = simpledialog.askstring(
                title, "Повторите мастер-пароль:", show="*", parent=self)
            if confirm is None:
                return None
            if pwd != confirm:
                messagebox.showwarning("Защита данных", "Пароли не совпадают. Повторите ввод.", parent=self)
                continue
            return pwd

    @staticmethod
    def _path_inside_data_dir(path: str) -> bool:
        try:
            data_abs = os.path.normcase(os.path.abspath(DATA_DIR))
            path_abs = os.path.normcase(os.path.abspath(path))
            return os.path.commonpath([data_abs, path_abs]) == data_abs
        except (ValueError, OSError):
            return False

    def on_setup_master_password(self):
        vault = getattr(self, "vault", None)
        if vault is not None and vault.exists:
            if not vault.is_unlocked:
                messagebox.showwarning(
                    "Защита данных", "Сначала разблокируйте хранилище мастер-паролем.", parent=self)
                return
            new_password = self._prompt_new_master_password("Смена мастер-пароля")
            if new_password is None:
                return
            try:
                vault.change_password(new_password)
            except Exception as exc:  # noqa: BLE001
                self.log.error(f"Смена мастер-пароля: {exc}")
                messagebox.showerror("Защита данных", f"Не удалось сменить мастер-пароль:\n{exc}")
                return
            self.log.info("Мастер-пароль изменён")
            self._refresh_vault_status()
            messagebox.showinfo("Защита данных", "Мастер-пароль изменён.")
            return

        new_password = self._prompt_new_master_password("Задать мастер-пароль")
        if new_password is None:
            return
        path = self._vault_file_path()
        try:
            vault = vault_mod.Vault.create(path, new_password)
        except Exception as exc:  # noqa: BLE001
            self.log.error(f"Создание vault: {exc}")
            messagebox.showerror("Защита данных", f"Не удалось создать vault:\n{exc}")
            return
        self.vault = vault
        secrets_mod.set_vault(vault)
        migrated = 0
        migration_errors = []
        try:
            migrated = self.storage.reencrypt_secrets()
            migration_errors = list(getattr(self.storage, "last_migration_errors", []) or [])
            self.settings.save()
            vault.save()
        except Exception as exc:  # noqa: BLE001
            self.log.error(f"Миграция секретов в vault: {exc}")
            append_error_log(f"Миграция секретов в vault: {exc}")
            self._refresh_vault_status()
            messagebox.showerror(
                "Защита данных",
                f"Vault создан, но не все данные удалось перешифровать:\n{exc}\n"
                "Проверьте журнал и резервные копии в data/backups.")
            return
        if migration_errors:
            message = (
                "Не все секреты аккаунтов удалось перешифровать в vault: "
                + "; ".join(migration_errors[:5]))
            append_error_log(message)
            self.log.warn(message)
        self._refresh_vault_status()
        self._refresh_funpay_account_label()
        self.log.info(f"Мастер-пароль задан; аккаунтов перешифровано: {migrated}")
        messagebox.showinfo(
            "Защита данных",
            "Мастер-пароль задан. Секреты перешифрованы в AES-256-GCM.\n"
            "Мастер-пароль не восстанавливается — сохраните его в надёжном месте.\n"
            f"Перешифровано аккаунтов: {migrated}."
            + (f"\nНе перешифровано полей: {len(migration_errors)} (подробности в журнале)."
               if migration_errors else ""))

    def on_setup_hosting_key(self):
        vault = getattr(self, "vault", None)
        if vault is None or not vault.exists:
            messagebox.showinfo(
                "Ключ хостинга", "Сначала задайте мастер-пароль в разделе «Безопасность».")
            return
        if not vault.is_unlocked:
            messagebox.showwarning("Ключ хостинга", "Хранилище заблокировано.")
            return
        if vault.has_hosting_wrap():
            if not messagebox.askyesno(
                    "Ключ хостинга", "Ключ хостинга уже настроен. Заменить его?"):
                return
        generate = messagebox.askyesno(
            "Ключ хостинга",
            "Сгенерировать новый ключ и сохранить в отдельный файл?\n\n"
            "Нажмите «Нет», чтобы выбрать существующий файл ключа (например, из KMS/Vault).")
        if generate:
            path = filedialog.asksaveasfilename(
                title="Сохранить ключ хостинга",
                initialfile="funpay_hosting.key", defaultextension=".key",
                filetypes=[("Ключ хостинга", "*.key"), ("Все файлы", "*.*")])
            if not path:
                return
            if self._path_inside_data_dir(path):
                messagebox.showwarning(
                    "Ключ хостинга",
                    "Не сохраняйте ключ хостинга в папке data: файл ключа должен находиться "
                    "отдельно (например, в защищённом каталоге или KMS).")
                return
            key = vault_mod.generate_hosting_key()
            try:
                vault_mod.save_hosting_key_file(path, key)
                vault.enable_hosting_key(key)
            except Exception as exc:  # noqa: BLE001
                self.log.error(f"Ключ хостинга: {exc}")
                messagebox.showerror("Ключ хостинга", f"Не удалось сохранить ключ:\n{exc}")
                return
            self.log.info("Ключ хостинга создан и привязан к vault")
            self._refresh_vault_status()
            messagebox.showinfo(
                "Ключ хостинга",
                f"Ключ сохранён:\n{path}\n\n"
                "На хостинге задайте переменную окружения FUNPAY_VAULT_KEY_FILE=путь_к_этому_файлу "
                "(или FUNPAY_VAULT_KEY=base64/hex). Тогда приложение будет запускаться без "
                "ввода мастер-пароля даже после перезагрузки сервера.")
            return
        path = filedialog.askopenfilename(
            title="Выбрать файл ключа хостинга",
            filetypes=[("Ключ хостинга", "*.key"), ("Все файлы", "*.*")])
        if not path:
            return
        try:
            key = vault_mod.load_hosting_key_file(path)
            vault.enable_hosting_key(key)
        except Exception as exc:  # noqa: BLE001
            self.log.error(f"Ключ хостинга: {exc}")
            messagebox.showerror("Ключ хостинга", f"Не удалось привязать ключ:\n{exc}")
            return
        self.log.info("Ключ хостинга привязан к vault")
        self._refresh_vault_status()
        messagebox.showinfo(
            "Ключ хостинга",
            "Ключ хостинга привязан. На сервере укажите путь к этому файлу в "
            "FUNPAY_VAULT_KEY_FILE или значение ключа в FUNPAY_VAULT_KEY.")

    def _set_text(self, widget, value):
        widget.delete("1.0", tk.END)
        widget.insert("1.0", str(value or ""))

    def _get_text(self, widget):
        return widget.get("1.0", tk.END)

    @staticmethod
    def _mode_label(value) -> str:
        return "все отзывы" if str(value or "").strip().lower() == "all" else "только положительные"

    @staticmethod
    def _label_mode(label) -> str:
        return "all" if str(label or "").strip().lower() in ("все отзывы", "all") else "positive"

    def _load_settings_to_form(self):
        s = self.settings
        self.s_golden.set(s.get("golden_key") or "")
        self.s_theme.set(theme.theme_label(theme.normalize_theme_id(s.get("theme"))))
        self.s_poll.set(str(s.get("poll_delay")))
        self.s_interval.set(str(s.get("raise_interval_minutes")))
        self.s_jitter.set(str(s.get("raise_jitter_seconds")))
        self.s_raise_categories.set(s.get("raise_categories") or "")
        self.s_auto_raise.set(bool(s.get("auto_raise")))
        self.s_auto_toggle.set(bool(s.get("auto_toggle_lots")))
        self.s_low_stock.set(str(s.get("low_stock_threshold")))
        self.s_reminder_1.set(str(s.get("rental_reminder_1_minutes")))
        self.s_reminder_2.set(str(s.get("rental_reminder_2_minutes")))
        self.s_review_reply_enabled.set(bool(s.get("review_reply_enabled")))
        self.s_review_reply_mode.set(self._mode_label(s.get("review_reply_rating_mode")))
        self.s_review_bonus_enabled.set(bool(s.get("review_bonus_enabled")))
        self.s_review_bonus_mode.set(self._mode_label(s.get("review_bonus_rating_mode")))
        self.s_review_bonus_minutes.set(str(s.get("review_bonus_minutes")))
        self.s_review_min_stars.set(str(s.get("review_positive_min_stars")))
        self.s_account_check_enabled.set(bool(s.get("account_check_enabled")))
        self.s_check_interval_hours.set(str(s.get("account_check_interval_hours")))
        self.s_pre_delivery_check.set(bool(s.get("pre_delivery_check")))
        self.s_rental_auto_change_password.set(bool(s.get("rental_auto_change_password")))
        self.s_auto_replace.set(bool(s.get("auto_replace_enabled")))
        self.s_auto_replace_window.set(str(s.get("auto_replace_window_hours")))
        self.s_imap_host.set(s.get("imap_host") or "")
        self.s_imap_port.set(str(s.get("imap_port") or 993))
        self.s_auto_reply.set(bool(s.get("auto_reply")))
        self.s_auto_reply_delay.set(str(s.get("auto_reply_delay")))
        self.s_auto_reply_cooldown.set(str(s.get("auto_reply_cooldown_minutes")))
        self.s_auto_reply_scenarios.set(bool(s.get("auto_reply_scenarios")))
        self.s_work_hours.set(bool(s.get("work_hours_enabled")))
        self.s_work_start.set(s.get("work_hours_start") or "09:00")
        self.s_work_end.set(s.get("work_hours_end") or "23:00")
        self.s_post_delivery_delay.set(str(s.get("post_delivery_delay_minutes")))
        self.s_telegram_enabled.set(bool(s.get("telegram_enabled")))
        self.s_telegram_token.set(s.get("telegram_token") or "")
        self.s_telegram_chat_id.set(s.get("telegram_chat_id") or "")
        self.s_lolka_enabled.set(bool(s.get("lolka_enabled")))
        self.s_lolka_webhook_url.set(s.get("lolka_webhook_url") or "")
        self.s_daily_summary.set(bool(s.get("daily_summary_enabled")))
        self.s_daily_hour.set(str(s.get("daily_summary_hour")))
        self.s_auto_import.set(bool(s.get("auto_import_enabled")))
        self.s_import_dir.set(s.get("auto_import_dir") or "")
        self.s_minimize_tray.set(bool(s.get("minimize_to_tray")))
        try:
            autostart_state = autostart_mod.is_autostart_enabled()
        except Exception:  # noqa: BLE001
            autostart_state = bool(s.get("autostart"))
        self.s_autostart.set(autostart_state)
        self.s_github_repo.set(s.get("github_repo") or updater_mod.DEFAULT_GITHUB_REPO)
        self.s_update_on_startup.set(bool(s.get("check_updates_on_startup")))
        for widget, key in ((self.t_delivery, "delivery_template"),
                            (self.t_auto_reply, "auto_reply_text"),
                            (self.t_sold_out, "sold_out_text"),
                            (self.t_post_delivery, "post_delivery_text"),
                            (self.t_auto_reply_rules, "auto_reply_rules"),
                            (self.t_night_reply, "night_reply_text"),
                            (self.t_rental_plans, "rental_plans"),
                            (self.t_rental_delivery, "rental_delivery_template"),
                            (self.t_rental_reminder, "rental_reminder_text"),
                            (self.t_rental_expired, "rental_expired_text"),
                            (self.t_rental_extended, "rental_extended_text"),
                            (self.t_rental_busy, "rental_busy_text"),
                            (self.t_review_reply, "review_reply_text"),
                            (self.t_review_reply_rental, "review_reply_rental_text"),
                            (self.t_review_bonus_text, "review_bonus_text")):
            self._set_text(widget, s.get(key))
        self._refresh_bonus_rules_tree()
        self._refresh_bonus_lot_choices()
        self._refresh_vault_status()

    @staticmethod
    def _format_bonus_hours(minutes) -> str:
        try:
            hours = float(minutes) / 60.0
        except (TypeError, ValueError):
            return ""
        if abs(hours - round(hours)) < 1e-9:
            return str(int(round(hours)))
        return f"{hours:.2f}".rstrip("0").rstrip(".")

    def _refresh_bonus_rules_tree(self, rules_text=None):
        if not hasattr(self, "bonus_rules_tree"):
            return
        for iid in self.bonus_rules_tree.get_children():
            self.bonus_rules_tree.delete(iid)
        if rules_text is None:
            rules_text = self.settings.get("review_bonus_rules") or ""
        rules = parse_review_bonus_rules(rules_text)
        for key_lower, rule in rules.items():
            lot_key = str(rule.get("lot_key") or "").strip()
            if not lot_key:
                continue
            iid = f"lot::{key_lower}"
            self.bonus_rules_tree.insert(
                "", tk.END, iid=iid,
                values=(lot_key, self._format_bonus_hours(rule.get("minutes"))),
            )

    def _refresh_bonus_lot_choices(self):
        if not hasattr(self, "cmb_bonus_lot"):
            return
        choices = []
        seen = set()
        plan_text = self._get_text(self.t_rental_plans) if hasattr(self, "t_rental_plans") else ""
        for plan in parse_rental_plans(plan_text).values():
            lot_key = str(plan.get("lot_key") or "").strip()
            if not lot_key or lot_key.lower() in seen:
                continue
            seen.add(lot_key.lower())
            label = f"{lot_key} — {plan.get('label') or plan.get('duration_text') or 'аренда'}"
            choices.append((label, lot_key))
        try:
            for item in self.storage.stock_counts():
                lot_key = str(item.get("lot_key") or "").strip()
                if not lot_key or lot_key.lower() in seen:
                    continue
                seen.add(lot_key.lower())
                choices.append((f"{lot_key} — аккаунтов: {item.get('total', 0)}", lot_key))
        except Exception:  # noqa: BLE001
            pass
        try:
            rules = parse_review_bonus_rules(self._collect_bonus_rules_text())
            for rule in rules.values():
                lot_key = str(rule.get("lot_key") or "").strip()
                if not lot_key or lot_key.lower() in seen:
                    continue
                seen.add(lot_key.lower())
                choices.append((f"{lot_key} — нет в аренде/складе", lot_key))
        except Exception:  # noqa: BLE001
            pass
        self._bonus_lot_choices = {label: lot_key for label, lot_key in choices}
        values = [label for label, _ in choices]
        self.cmb_bonus_lot["values"] = values
        if self.v_bonus_lot.get() not in values:
            self.v_bonus_lot.set(values[0] if values else "")

    def _selected_bonus_lot_key(self) -> str:
        label = self.v_bonus_lot.get().strip()
        if label in self._bonus_lot_choices:
            return self._bonus_lot_choices[label]
        for key in self._bonus_lot_choices.values():
            if key.lower() == label.lower():
                return key
        return ""

    def _add_bonus_rule(self) -> bool:
        lot_key = self._selected_bonus_lot_key()
        if not lot_key:
            messagebox.showwarning("Бонус за отзыв", "Выберите существующий лот из списка.")
            return False
        raw = self.v_bonus_lot_hours.get().strip().replace(",", ".")
        try:
            hours = float(raw)
            if hours <= 0:
                raise ValueError
            minutes = int(round(hours * 60))
            if minutes < 1:
                raise ValueError
        except (TypeError, ValueError):
            messagebox.showwarning(
                "Бонус за отзыв",
                "Укажите количество часов числом больше 0, например 1 или 1.5.",
            )
            return False
        iid = f"lot::{lot_key.strip().lower()}"
        values = (lot_key, self._format_bonus_hours(minutes))
        if self.bonus_rules_tree.exists(iid):
            self.bonus_rules_tree.item(iid, values=values)
        else:
            self.bonus_rules_tree.insert("", tk.END, iid=iid, values=values)
        return True

    def _delete_bonus_rule(self):
        selected = self.bonus_rules_tree.selection()
        if not selected:
            messagebox.showinfo("Бонус за отзыв", "Выберите строку с лотом в таблице.")
            return
        for iid in selected:
            self.bonus_rules_tree.delete(iid)

    def _collect_bonus_rules_text(self) -> str:
        lines = []
        if not hasattr(self, "bonus_rules_tree"):
            return ""
        for iid in self.bonus_rules_tree.get_children():
            values = self.bonus_rules_tree.item(iid, "values")
            if not values or len(values) < 2:
                continue
            lot_key = str(values[0]).strip()
            try:
                minutes = int(round(float(str(values[1]).strip().replace(",", ".")) * 60))
            except (TypeError, ValueError):
                continue
            if not lot_key or minutes < 1:
                continue
            if minutes % 60 == 0:
                lines.append(f"{lot_key} | {minutes // 60}h")
            else:
                lines.append(f"{lot_key} | {minutes} мин")
        return "\n".join(lines)

    def _parse_int_var(self, var, label: str) -> int:
        raw = var.get().strip().replace(",", ".")
        try:
            return int(float(raw))
        except Exception:  # noqa: BLE001
            raise ValueError(f"Поле «{label}» должно быть целым числом.") from None

    def on_save_settings(self):
        if self.v_bonus_lot_hours.get().strip():
            if not self._add_bonus_rule():
                return
            self.v_bonus_lot_hours.set("")
        try:
            poll = self._parse_int_var(self.s_poll, "Задержка опроса")
            interval = self._parse_int_var(self.s_interval, "Интервал автоподнятия")
            jitter = self._parse_int_var(self.s_jitter, "Разброс интервала поднятия")
            low_stock = self._parse_int_var(self.s_low_stock, "Порог предупреждения об остатке")
            reminder_1 = self._parse_int_var(self.s_reminder_1, "Напоминание 1")
            reminder_2 = self._parse_int_var(self.s_reminder_2, "Напоминание 2")
            review_bonus_minutes = self._parse_int_var(self.s_review_bonus_minutes, "Бонус за отзыв")
            review_min_stars = self._parse_int_var(self.s_review_min_stars, "Порог положительного отзыва")
            check_hours = self._parse_int_var(self.s_check_interval_hours, "Интервал проверки аккаунтов")
            auto_replace_window = self._parse_int_var(self.s_auto_replace_window, "Окно автозамены")
            imap_port = self._parse_int_var(self.s_imap_port, "Порт IMAP")
            post_delay = self._parse_int_var(self.s_post_delivery_delay,
                                             "Задержка сообщения после выдачи")
            reply_delay = self._parse_int_var(self.s_auto_reply_delay, "Задержка перед автоответом")
            cooldown = self._parse_int_var(self.s_auto_reply_cooldown, "Кулдаун на чат")
            daily_hour = self._parse_int_var(self.s_daily_hour, "Час отправки сводки")
            if not 1 <= poll <= 120:
                raise ValueError("Задержка опроса должна быть от 1 до 120 секунд.")
            if interval < 1:
                raise ValueError("Интервал автоподнятия должен быть больше 0 минут.")
            if jitter < 0 or jitter > interval * 60:
                raise ValueError("Разброс интервала поднятия должен быть от 0 до интервала в секундах.")
            if low_stock < 0:
                raise ValueError("Порог предупреждения об остатке не может быть отрицательным.")
            if reminder_1 < 0 or reminder_2 < 0:
                raise ValueError("Напоминания об окончании аренды не могут быть отрицательными.")
            if review_bonus_minutes < 1:
                raise ValueError("Бонус за отзыв должен быть не меньше 1 минуты.")
            if not 1 <= review_min_stars <= 5:
                raise ValueError("Порог положительного отзыва должен быть от 1 до 5 звёзд.")
            if not 1 <= check_hours <= 10000:
                raise ValueError("Интервал проверки аккаунтов должен быть от 1 часа.")
            if auto_replace_window < 0:
                raise ValueError("Окно автозамены не может быть отрицательным.")
            if not 1 <= imap_port <= 65535:
                raise ValueError("Порт IMAP должен быть от 1 до 65535.")
            if post_delay < 0:
                raise ValueError("Задержка сообщения после выдачи не может быть отрицательной.")
            if not 0 <= reply_delay <= 300:
                raise ValueError("Задержка перед автоответом должна быть от 0 до 300 секунд.")
            if cooldown < 0:
                raise ValueError("Кулдаун на чат не может быть отрицательным.")
            if not 0 <= daily_hour <= 23:
                raise ValueError("Час отправки сводки должен быть от 0 до 23.")
            work_start = self.s_work_start.get().strip()
            work_end = self.s_work_end.get().strip()
            if parse_time_hhmm(work_start) is None or parse_time_hhmm(work_end) is None:
                raise ValueError("Рабочие часы должны быть в формате ЧЧ:ММ, например 09:00.")
            lolka_enabled = bool(self.s_lolka_enabled.get())
            lolka_webhook_url = self.s_lolka_webhook_url.get().strip()
            if lolka_enabled or lolka_webhook_url:
                valid_lolka, lolka_error = validate_lolka_webhook_url(lolka_webhook_url)
                if not valid_lolka:
                    raise ValueError(lolka_error)
            try:
                github_repo = updater_mod.normalize_github_repo(
                    self.s_github_repo.get().strip() or updater_mod.DEFAULT_GITHUB_REPO)
            except ValueError as exc:
                raise ValueError(f"Репозиторий GitHub: {exc}") from exc
            if not github_repo:
                raise ValueError("Укажите репозиторий GitHub для обновлений.")
        except ValueError as exc:
            messagebox.showwarning("Неверные данные", str(exc))
            return

        autostart_value = bool(self.s_autostart.get())
        autostart_error = ""
        try:
            current_autostart = autostart_mod.is_autostart_enabled()
        except Exception:  # noqa: BLE001
            current_autostart = False
        if autostart_value != current_autostart:
            autostart_target = (sys.executable if getattr(sys, "frozen", False)
                                else os.path.join(BASE_DIR, "app.py"))
            ok, error = autostart_mod.set_autostart(autostart_value, autostart_target)
            if ok:
                self.log.info("Автозапуск с Windows включён" if autostart_value
                              else "Автозапуск с Windows отключён")
            else:
                autostart_error = error
                autostart_value = current_autostart
                self.log.warn(f"Автозапуск не изменён: {error}")

        golden_key = self.s_golden.get().strip()
        key_changed = golden_key != (self.settings.get("golden_key") or "")
        selected_theme = (theme.theme_id_for_label(self.s_theme.get())
                          or theme.current_theme_id())
        self.settings.update({
            "golden_key": golden_key,
            "theme": selected_theme,
            "poll_delay": poll,
            "raise_interval_minutes": interval,
            "raise_jitter_seconds": jitter,
            "raise_categories": self.s_raise_categories.get().strip(),
            "auto_raise": bool(self.s_auto_raise.get()),
            "auto_toggle_lots": bool(self.s_auto_toggle.get()),
            "low_stock_threshold": low_stock,
            "delivery_template": self._get_text(self.t_delivery).rstrip("\n"),
            "rental_plans": self._get_text(self.t_rental_plans).strip(),
            "rental_delivery_template": self._get_text(self.t_rental_delivery).rstrip("\n"),
            "rental_busy_text": self._get_text(self.t_rental_busy).strip(),
            "rental_reminder_1_minutes": reminder_1,
            "rental_reminder_2_minutes": reminder_2,
            "rental_reminder_text": self._get_text(self.t_rental_reminder).strip(),
            "rental_expired_text": self._get_text(self.t_rental_expired).strip(),
            "rental_extended_text": self._get_text(self.t_rental_extended).strip(),
            "review_reply_enabled": bool(self.s_review_reply_enabled.get()),
            "review_reply_text": self._get_text(self.t_review_reply).strip(),
            "review_reply_rental_text": self._get_text(self.t_review_reply_rental).strip(),
            "review_reply_rating_mode": self._label_mode(self.s_review_reply_mode.get()),
            "review_bonus_enabled": bool(self.s_review_bonus_enabled.get()),
            "review_bonus_minutes": review_bonus_minutes,
            "review_bonus_rating_mode": self._label_mode(self.s_review_bonus_mode.get()),
            "review_bonus_rules": self._collect_bonus_rules_text(),
            "review_positive_min_stars": review_min_stars,
            "review_bonus_text": self._get_text(self.t_review_bonus_text).strip(),
            "account_check_enabled": bool(self.s_account_check_enabled.get()),
            "account_check_interval_hours": check_hours,
            "pre_delivery_check": bool(self.s_pre_delivery_check.get()),
            "rental_auto_change_password": bool(self.s_rental_auto_change_password.get()),
            "auto_replace_enabled": bool(self.s_auto_replace.get()),
            "auto_replace_window_hours": auto_replace_window,
            "imap_host": self.s_imap_host.get().strip(),
            "imap_port": imap_port,
            "auto_reply": bool(self.s_auto_reply.get()),
            "auto_reply_text": self._get_text(self.t_auto_reply).strip(),
            "auto_reply_rules": self._get_text(self.t_auto_reply_rules).strip(),
            "auto_reply_delay": reply_delay,
            "auto_reply_cooldown_minutes": cooldown,
            "auto_reply_scenarios": bool(self.s_auto_reply_scenarios.get()),
            "work_hours_enabled": bool(self.s_work_hours.get()),
            "work_hours_start": work_start,
            "work_hours_end": work_end,
            "night_reply_text": self._get_text(self.t_night_reply).strip(),
            "post_delivery_text": self._get_text(self.t_post_delivery).strip(),
            "post_delivery_delay_minutes": post_delay,
            "sold_out_text": self._get_text(self.t_sold_out).strip(),
            "auto_import_enabled": bool(self.s_auto_import.get()),
            "auto_import_dir": self.s_import_dir.get().strip(),
            "telegram_enabled": bool(self.s_telegram_enabled.get()),
            "telegram_token": self.s_telegram_token.get().strip(),
            "telegram_chat_id": self.s_telegram_chat_id.get().strip(),
            "lolka_enabled": lolka_enabled,
            "lolka_webhook_url": lolka_webhook_url,
            "github_repo": github_repo,
            "check_updates_on_startup": bool(self.s_update_on_startup.get()),
            "daily_summary_enabled": bool(self.s_daily_summary.get()),
            "daily_summary_hour": daily_hour,
            "minimize_to_tray": bool(self.s_minimize_tray.get()),
            "autostart": autostart_value,
        })
        self._refresh_bonus_lot_choices()
        if key_changed:
            self.settings.set("funpay_account", "")
            self._refresh_funpay_account_label()
        self._apply_theme(selected_theme, persist=False)
        self.log.info("Настройки сохранены")
        message = "Настройки сохранены."
        if autostart_error:
            message += f"\nАвтозапуск не изменён: {autostart_error}"
        self._ensure_settings_visible()
        messagebox.showinfo("Настройки", message)
        self._ensure_settings_visible()

    def on_test_connection(self):
        token = self.s_golden.get().strip()
        if not token:
            messagebox.showwarning("Проверка подключения", "Вставьте золотой ключ FunPay.")
            return
        self.log.info("Проверка подключения к FunPay...")

        def worker():
            try:
                from FunPayAPI import Account
                account = Account(token).get()
                name = getattr(account, "username", "") or getattr(account, "nickname", "") or ""
                self._test_results.put(("ok", f"Подключение успешно. Аккаунт: {name or 'неизвестно'}", name))
            except Exception as exc:  # noqa: BLE001
                self._test_results.put(("err", f"Не удалось подключиться: {exc}"))

        threading.Thread(target=worker, name="CheckConnection", daemon=True).start()

    def on_test_lolka(self):
        url = self.s_lolka_webhook_url.get().strip()
        valid, error = validate_lolka_webhook_url(url)
        if not valid:
            messagebox.showwarning("Lolka", error)
            return
        self.log.info("Отправка тестового сообщения в Lolka...")
        test_message = f"FunPay {APP_VERSION}: тестовое уведомление Lolka успешно отправлено."

        def worker():
            ok, err = send_lolka_webhook(url, test_message)
            if ok:
                self._lolka_results.put(("ok", "Тестовое сообщение отправлено в Lolka."))
            else:
                self._lolka_results.put(("err", f"Lolka: не удалось отправить — {err}"))

        threading.Thread(target=worker, name="TestLolka", daemon=True).start()

    # ---------- Обновление через GitHub ----------
    def _set_update_busy(self, busy, text="Обновления"):
        self._update_busy = bool(busy)
        state = tk.DISABLED if busy else tk.NORMAL
        for button_name in ("btn_update", "btn_update_settings"):
            button = getattr(self, button_name, None)
            if button is not None:
                button.configure(state=state)
        if getattr(self, "btn_update", None) is not None:
            self.btn_update.configure(text=text if busy else "Обновления")

    def _update_block_reason(self) -> str:
        reasons = []
        if getattr(self, "engine", None) is not None and self.engine.running:
            reasons.append("движок запущен")
        try:
            active = self.storage.count_active_rentals()
        except Exception:  # noqa: BLE001
            active = 0
        if active > 0:
            reasons.append(f"активных аренд: {active}")
        return ", ".join(reasons)

    def on_open_releases(self):
        repo_raw = (self.s_github_repo.get().strip()
                    if hasattr(self, "s_github_repo") else "")
        try:
            repo = updater_mod.normalize_github_repo(repo_raw or updater_mod.DEFAULT_GITHUB_REPO)
        except ValueError as exc:
            messagebox.showwarning("Обновление", f"Репозиторий GitHub: {exc}")
            return
        if repo:
            webbrowser.open(f"https://github.com/{repo}/releases")

    def on_check_updates(self, silent=False):
        if getattr(self, "_update_busy", False):
            return
        block_reason = self._update_block_reason()
        if block_reason:
            self.log.warn(f"Обновление отложено: {block_reason}")
            if not silent:
                messagebox.showwarning(
                    "Обновление",
                    "Обновление можно проверять и устанавливать только когда движок "
                    f"остановлен и нет активных аренд ({block_reason}).")
            return
        repo_raw = (self.s_github_repo.get().strip()
                    if hasattr(self, "s_github_repo") else "")
        try:
            repo = updater_mod.normalize_github_repo(repo_raw or updater_mod.DEFAULT_GITHUB_REPO)
        except ValueError as exc:
            messagebox.showwarning("Обновление", f"Репозиторий GitHub: {exc}")
            return
        self._update_silent = bool(silent)
        self._set_update_busy(True, "Проверка…")
        self.log.info(f"Проверка обновлений GitHub: {repo}")

        def worker():
            try:
                info = updater_mod.check_for_update(repo, APP_VERSION)
                self._update_results.put(("check", info, ""))
            except Exception as exc:  # noqa: BLE001
                self._update_results.put(("error", None, str(exc)))

        threading.Thread(target=worker, name="CheckUpdates", daemon=True).start()

    def _handle_update_result(self, kind, payload, message):
        if kind == "progress":
            done, total = payload
            percent = int(done * 100 / total) if total else 0
            if getattr(self, "_update_busy", False):
                self.btn_update.configure(text=f"Скачивание {percent}%")
            return
        if kind == "error":
            self._set_update_busy(False)
            self.log.error(f"Обновление: {message}")
            if not getattr(self, "_update_silent", False):
                messagebox.showerror("Обновление", message)
            return
        if kind == "check":
            info = payload
            if info is None:
                self._set_update_busy(False)
                self.log.info(f"Обновление: установлена последняя версия {APP_VERSION}")
                if not getattr(self, "_update_silent", False):
                    messagebox.showinfo("Обновление",
                                        f"Установлена последняя версия: FunPay {APP_VERSION}.")
                return
            self._handle_update_available(info)
            return
        if kind == "downloaded":
            staged_exe, info = payload
            self._set_update_busy(False)
            self.log.info(f"Обновление {info.version}: архив скачан и проверен")
            self._install_update(staged_exe, info)

    def _handle_update_available(self, info):
        notes = (info.notes or "").strip()
        if len(notes) > 1200:
            notes = notes[:1200].rstrip() + "…"
        details = f"Доступна новая версия: {info.version} (сейчас {APP_VERSION})."
        if info.release_url:
            details += f"\nСтраница релиза: {info.release_url}"
        if notes:
            details += f"\n\n{notes}"
        if not getattr(sys, "frozen", False):
            self._set_update_busy(False)
            self.log.info(f"Доступно обновление {info.version}: {info.release_url}")
            if info.release_url and messagebox.askyesno(
                    "Обновление",
                    details + "\n\nАвтоматическая установка работает только в FunPay.exe. "
                             "Открыть страницу релиза в браузере?"):
                try:
                    webbrowser.open(info.release_url)
                except Exception:  # noqa: BLE001
                    pass
            return
        if not messagebox.askyesno(
                "Обновление",
                details + "\n\nСкачать и установить обновление сейчас? "
                         "Приложение будет перезапущено."):
            self._set_update_busy(False)
            self.log.info(f"Обновление {info.version}: установка отменена пользователем")
            return
        self._set_update_busy(True, "Скачивание…")
        updates_dir = os.path.join(DATA_DIR, "updates")

        def worker():
            try:
                def progress(done, total):
                    self._update_results.put(("progress", (done, total), ""))
                staged = updater_mod.prepare_update(info, updates_dir, progress=progress)
                self._update_results.put(("downloaded", (staged, info), ""))
            except Exception as exc:  # noqa: BLE001
                self._update_results.put(("error", None, str(exc)))

        threading.Thread(target=worker, name="DownloadUpdate", daemon=True).start()

    def _install_update(self, staged_exe, info):
        if not getattr(sys, "frozen", False):
            self._set_update_busy(False)
            return
        block_reason = self._update_block_reason()
        if block_reason:
            self._set_update_busy(False)
            messagebox.showwarning(
                "Обновление",
                "Установка отложена: остановите движок и дождитесь завершения аренд "
                f"({block_reason}).")
            return
        try:
            updater_mod.launch_update_helper(staged_exe, sys.executable, os.getpid())
            self.log.info(f"Обновление {info.version}: запущена установка и перезапуск")
        except Exception as exc:  # noqa: BLE001
            self._set_update_busy(False)
            self.log.error(f"Обновление: не удалось запустить установку: {exc}")
            messagebox.showerror("Обновление", str(exc))
            return
        self._force_exit = True
        self.on_close()

    # ---------- Вкладка «Журнал» ----------
    def _build_log_tab(self):
        self.txt_log = tk.Text(self.tab_log, state=tk.DISABLED, wrap=tk.WORD)
        self.txt_log.pack(fill=tk.BOTH, expand=True)
        scroll = ttk.Scrollbar(self.txt_log, orient="vertical", command=self.txt_log.yview)
        self.txt_log.configure(yscrollcommand=scroll.set)
        scroll.pack(side=tk.RIGHT, fill=tk.Y)
        ttk.Button(self.tab_log, text="Очистить окно журнала", command=self._clear_log_window).pack(anchor="w", pady=4)
        self._log_line_count = 0

    def _append_log_lines(self, lines):
        if not lines:
            return
        self.txt_log.configure(state=tk.NORMAL)
        for line in lines:
            self.txt_log.insert(tk.END, line + "\n")
        self._log_line_count = getattr(self, "_log_line_count", 0) + len(lines)
        limit = 500
        if self._log_line_count > limit:
            excess = self._log_line_count - limit
            self.txt_log.delete("1.0", f"{excess + 1}.0")
            self._log_line_count = limit
        self.txt_log.see(tk.END)
        self.txt_log.configure(state=tk.DISABLED)

    def _clear_log_window(self):
        self.txt_log.configure(state=tk.NORMAL)
        self.txt_log.delete("1.0", tk.END)
        self._log_line_count = 0
        self.txt_log.configure(state=tk.DISABLED)

    def _poll_log(self):
        try:
            self._append_log_lines(self.log.drain())
            while True:
                try:
                    action = self._ui_queue.get_nowait()
                except queue.Empty:
                    break
                try:
                    action()
                except Exception:  # noqa: BLE001
                    pass
            while True:
                try:
                    result = self._test_results.get_nowait()
                except queue.Empty:
                    break
                status, message = result[0], result[1]
                account_name = result[2] if len(result) > 2 else ""
                if status == "ok":
                    if account_name:
                        self._set_funpay_account(account_name)
                    self.log.info(message)
                    messagebox.showinfo("Проверка подключения", message)
                else:
                    self.log.error(message)
                    messagebox.showerror("Проверка подключения", message)
            while True:
                try:
                    status, message = self._lolka_results.get_nowait()
                except queue.Empty:
                    break
                if status == "ok":
                    self.log.info(message)
                    messagebox.showinfo("Lolka", message)
                else:
                    self.log.error(message)
                    messagebox.showerror("Lolka", message)
            while True:
                try:
                    kind, payload, message = self._update_results.get_nowait()
                except queue.Empty:
                    break
                self._handle_update_result(kind, payload, message)
            self._refresh_funpay_account_label()
            running = self.engine.running
            self.status_var.set("Движок работает" if running else "Движок остановлен")
            self.btn_start.configure(state=tk.DISABLED if running else tk.NORMAL)
            self.btn_stop.configure(state=tk.NORMAL if running else tk.DISABLED)
            self._poll_count += 1
            if self._poll_count % 20 == 0 and not getattr(self, "_window_resizing", False):
                selected = self.notebook.select()
                if selected == str(self.tab_accounts):
                    self._refresh_accounts()
                elif selected == str(self.tab_rentals):
                    self._refresh_rentals()
                elif selected == str(self.tab_orders):
                    self._refresh_orders()
        except Exception:  # noqa: BLE001
            pass
        try:
            if self.winfo_exists():
                self._poll_after = self.after(300, self._poll_log)
        except Exception:  # noqa: BLE001
            pass

    # ---------- Трей ----------
    def _setup_tray(self) -> bool:
        if self._tray_icon is not None:
            return True
        try:
            import pystray
            from PIL import Image, ImageDraw
        except Exception as exc:  # noqa: BLE001
            self.log.warn(f"Трей недоступен (установите pystray и Pillow): {exc}")
            return False
        try:
            image = Image.new("RGB", (64, 64), theme.SURFACE)
            draw = ImageDraw.Draw(image)
            draw.rectangle((14, 14, 50, 50), outline="white", width=4)
            draw.text((24, 23), "F", fill="white")

            def post(action):
                return lambda icon, item: self._ui_queue.put(action)

            menu = pystray.Menu(
                pystray.MenuItem("Открыть", post(self.show_window), default=True),
                pystray.MenuItem("Старт", post(self.on_start)),
                pystray.MenuItem("Стоп", post(self.on_stop)),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("Выход", post(self.on_close)),
            )
            icon = pystray.Icon("funpaybot", image, APP_TITLE, menu)
            threading.Thread(target=icon.run, name="FunPayTray", daemon=True).start()
            self._tray_icon = icon
            return True
        except Exception as exc:  # noqa: BLE001
            self.log.warn(f"Не удалось создать значок трея: {exc}")
            return False

    def show_window(self):
        self._handling_unmap = False
        try:
            self.deiconify()
            try:
                if self.state() == "iconic":
                    self.state("normal")
            except Exception:  # noqa: BLE001
                pass
            self.lift()
            self.focus_force()
        except Exception:  # noqa: BLE001
            pass

    def _minimize_to_tray(self) -> bool:
        """Создаёт значок в трее при сворачивании, но не убирает окно с панели задач."""
        if not bool(self.settings.get("minimize_to_tray")):
            return False
        return self._setup_tray()

    def report_callback_exception(self, exc_type, exc_value, exc_tb):
        append_error_log("".join(traceback.format_exception(exc_type, exc_value, exc_tb)))
        try:
            messagebox.showerror("Ошибка", f"Произошла ошибка: {exc_value}")
        except Exception:  # noqa: BLE001
            pass

    def _on_window_close(self):
        # Закрытие окна (крестик) всегда полностью завершает приложение.
        # При сворачивании окно остаётся в панели задач и Alt-Tab.
        if not self._force_exit:
            active_rentals = 0
            try:
                active_rentals = self.storage.count_active_rentals()
            except Exception:  # noqa: BLE001
                pass
            if self.engine.running or active_rentals > 0:
                reasons = []
                if self.engine.running:
                    reasons.append("движок запущен")
                if active_rentals > 0:
                    reasons.append(f"активных аренд: {active_rentals}")
                if not messagebox.askyesno(
                        "Закрытие FunPay",
                        f"Закрыть приложение? ({'; '.join(reasons)}). "
                        "Активные аренды и обработка заказов могут прерваться."):
                    return
        self.on_close()

    def _on_window_unmap(self, event):
        if event.widget is not self or self._force_exit or self._handling_unmap:
            return
        try:
            if self.state() != "iconic":
                return
        except Exception:  # noqa: BLE001
            return
        self._handling_unmap = True
        try:
            # Не вызываем withdraw(): свёрнутое окно должно оставаться
            # в панели задач и Alt-Tab. Трей-значок лишь дополнительный способ вернуть окно.
            self._minimize_to_tray()
        finally:
            try:
                self.after(200, self._reset_unmap_flag)
            except Exception:  # noqa: BLE001
                pass

    def _reset_unmap_flag(self):
        self._handling_unmap = False

    # ---------- Старт/стоп ----------
    def on_start(self):
        self.settings.load()
        self._load_settings_to_form()
        self.engine.start()
        self.status_var.set("Движок работает" if self.engine.running else "Движок остановлен")

    def on_stop(self):
        self.engine.stop()

    def on_close(self):
        self._force_exit = True
        for attr in ("_poll_after", "_accounts_resize_after", "_settings_resize_after",
                     "_search_after", "_vault_prompt_after"):
            after_id = getattr(self, attr, None)
            if after_id is not None:
                try:
                    self.after_cancel(after_id)
                except Exception:  # noqa: BLE001
                    pass
                setattr(self, attr, None)
        try:
            self.settings.save()
        except Exception:  # noqa: BLE001
            pass
        try:
            self.engine.stop()
            self.engine.join(0.5)
        except Exception:  # noqa: BLE001
            pass
        try:
            self.storage.close()
        except Exception:  # noqa: BLE001
            pass
        try:
            self.log.close()
        except Exception:  # noqa: BLE001
            pass
        if getattr(self, "vault", None) is not None:
            try:
                self.vault.lock()
            except Exception:  # noqa: BLE001
                pass
        try:
            secrets_mod.set_vault(None)
        except Exception:  # noqa: BLE001
            pass
        if self._tray_icon is not None:
            try:
                self._tray_icon.stop()
            except Exception:  # noqa: BLE001
                pass
            self._tray_icon = None
        try:
            self.destroy()
        except Exception:  # noqa: BLE001
            pass


def main():
    try:
        apply_args = updater_mod.parse_apply_update_args(sys.argv[1:])
    except Exception as exc:  # noqa: BLE001
        updater_mod.write_update_log(sys.executable,
                                     f"Ошибка аргументов установки обновления: {exc}")
        apply_args = None
    if apply_args is not None:
        old_pid, target_exe = apply_args
        try:
            updater_mod.apply_update(sys.executable, target_exe, old_pid=old_pid)
        except Exception as exc:  # noqa: BLE001
            updater_mod.write_update_log(target_exe,
                                         f"Не удалось установить обновление: {exc}")
            try:
                import ctypes
                ctypes.windll.user32.MessageBoxW(
                    0, f"Не удалось установить обновление:\n{exc}", APP_TITLE, 0x10)
            except Exception:  # noqa: BLE001
                pass
        return
    if not autostart_mod.acquire_single_instance():
        if autostart_mod.bring_existing_window_to_front(
                f"{APP_TITLE} — автоматизация продаж"):
            return
        try:
            root = tk.Tk()
            root.withdraw()
            messagebox.showwarning(APP_TITLE, "FunPay уже запущен. Проверьте значок в трее или панель задач.")
            root.destroy()
        except Exception:  # noqa: BLE001
            print("FunPay уже запущен.")
        return
    install_error_handlers()
    app = FunPayBotApp()
    app.mainloop()
    # Гарантированно завершаем процесс даже при проблемах в фоновых потоках
    # сторонних библиотек (pystray, FunPayAPI и т.п.).
    os._exit(0)


if __name__ == "__main__":
    main()
