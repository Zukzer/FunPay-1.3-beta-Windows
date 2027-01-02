# -*- coding: utf-8 -*-
"""Настройки приложения: локальный файл data/config.json.

Секретные значения (золотой ключ, токен Telegram) шифруются Windows DPAPI.
"""
import json
import os
import threading

from . import secrets as secrets_mod

SENSITIVE_KEYS = ("golden_key", "telegram_token", "lolka_webhook_url")

DEFAULT_SETTINGS = {
    "golden_key": "",              # золотой ключ FunPay (хранится только локально)
    "funpay_account": "",          # имя аккаунта, к которому привязан бот (не секрет)
    "theme": "light",              # тема оформления: light / dark / кастомные
    "vault_setup_offered": False,  # предложение настроить мастер-пароль уже показано
    "poll_delay": 4,               # задержка опроса, секунд
    "raise_interval_minutes": 60,  # интервал автоподнятия лотов, минут
    "raise_jitter_seconds": 120,   # случайный разброс интервала поднятия, секунд
    "raise_categories": "",        # ID или названия категорий через запятую; пусто = все
    "auto_raise": False,           # автоподнятие вкл/выкл
    "auto_toggle_lots": False,     # скрывать лот при нуле остатка и возвращать после пополнения
    "low_stock_threshold": 3,      # предупреждать, когда свободных аккаунтов <= порога
    "delivery_template": (
        "Спасибо за покупку! Ваши данные для входа:\n"
        "Логин: {login}\n"
        "Пароль: {password}\n"
        "Код Steam Guard: {steam_guard}\n"
        "Код действует 30 секунд."
    ),
    "auto_reply": False,           # автоответ вкл/выкл
    "auto_reply_text": "Здравствуйте! Я на связи, отвечу в ближайшее время.",
    "auto_reply_rules": "",        # строки вида «слово1, слово2 | текст ответа»
    "auto_reply_delay": 0,         # задержка перед автоответом, секунд
    "auto_reply_cooldown_minutes": 60,  # не отвечать повторно в тот же чат раньше времени
    "auto_reply_scenarios": True,   # встроенные сценарии для типовых вопросов
    "auto_replace_enabled": True,   # автозамена аккаунта по жалобе покупателя
    "auto_replace_window_hours": 48,  # окно автозамены после покупки, часов (0 = без ограничения)
    "work_hours_enabled": False,   # учитывать рабочие часы
    "work_hours_start": "09:00",
    "work_hours_end": "23:00",
    "night_reply_text": "",        # автоответ вне рабочих часов (пусто = не отвечать)
    "post_delivery_text": "",      # сообщение после выдачи (пусто = выключено)
    "post_delivery_delay_minutes": 0,
    "sold_out_text": "Товар закончился, ожидайте пополнения.",
    "auto_import_enabled": False,  # автоимпорт из папки
    "auto_import_dir": "",         # пусто = data/import рядом с config.json
    "telegram_enabled": False,
    "telegram_token": "",
    "telegram_chat_id": "",
    "lolka_enabled": False,
    "lolka_webhook_url": "",        # URL входящего вебхука Lolka (хранится зашифрованным)
    "github_repo": "Zukzer/FunPay-1.2-beta-Windows",  # репозиторий для проверки обновлений
    "check_updates_on_startup": False,
    "daily_summary_enabled": False,
    "daily_summary_hour": 10,
    "last_summary_date": "",
    "minimize_to_tray": True,
    "autostart": False,
    "hidden_lots": [],             # лоты, скрытые ботом при нуле остатка (служебное)

    # ---------- Аренда ----------
    "rental_plans": "",            # строки «ключ лота | срок | название»
    "rental_delivery_template": (
        "Спасибо за аренду! Данные для входа:\n"
        "Логин: {login}\n"
        "Пароль: {password}\n"
        "Код Steam Guard: {steam_guard}\n"
        "Аренда до: {rent_until}\n"
        "Срок аренды: {rent_duration}"
    ),
    "rental_busy_text": "Все аккаунты для аренды сейчас заняты, попробуйте позже.",
    "rental_reminder_1_minutes": 60,
    "rental_reminder_2_minutes": 10,
    "rental_reminder_text": (
        "Напоминание: срок аренды истекает в {rent_until} "
        "(осталось {minutes_left} мин.)."
    ),
    "rental_expired_text": "Срок аренды истёк в {rent_until}. Спасибо за аренду!",
    "rental_extended_text": "Аренда продлена до {rent_until}. Спасибо!",

    # ---------- Отзывы ----------
    "review_reply_enabled": False,
    # Шаблон для покупки (историческое имя review_reply_text сохранено для совместимости)
    "review_reply_text": "Спасибо за покупку! Будем рады видеть вас снова.",
    # Шаблон для аренды: подставляются {rent_label}, {rent_duration}, {thanks} и др.
    "review_reply_rental_text": (
        "Спасибо за аренду! Срок аренды: {rent_duration} Будем рады видеть вас снова."
    ),
    "review_reply_rating_mode": "positive",   # all / positive
    "review_bonus_enabled": True,
    "review_bonus_minutes": 60,
    "review_bonus_rating_mode": "positive",   # all / positive
    "review_bonus_rules": "",                  # строки «ключ лота | бонус | условие»
    "review_positive_min_stars": 4,
    "review_bonus_text": "Спасибо за отзыв! Аренда продлена на {bonus_minutes} мин. до {rent_until}.",

    # ---------- Проверка аккаунтов ----------
    "account_check_enabled": True,
    "pre_delivery_check": False,   # проверять аккаунт в Steam перед выдачей
    "account_check_interval_hours": 3,
    "rental_auto_change_password": True,
    "imap_host": "",               # пусто = автоопределение по домену почты
    "imap_port": 993,
}


class Settings:
    """Хранит настройки и сохраняет их в JSON. Потокобезопасен."""

    def __init__(self, path: str):
        self.path = path
        self._lock = threading.RLock()
        self.data = dict(DEFAULT_SETTINGS)
        self._undecrypted = {}
        self.decrypt_failures = []
        self.load()

    def load(self):
        with self._lock:
            self._undecrypted = {}
            self.decrypt_failures = []
            try:
                if os.path.isfile(self.path):
                    with open(self.path, "r", encoding="utf-8") as f:
                        loaded = json.load(f)
                    if isinstance(loaded, dict):
                        loaded = dict(loaded)
                        # Миграция 1.6 beta: старое общее поле становится шаблоном покупки,
                        # для аренды добавляется отдельный шаблон. Старый дефолт заменяем
                        # новыми осмысленными шаблонами, пользовательский текст сохраняем.
                        if "review_reply_rental_text" not in loaded:
                            old_reply = loaded.get("review_reply_text")
                            if old_reply is None or str(old_reply).strip() == "Спасибо за отзыв!":
                                loaded["review_reply_text"] = DEFAULT_SETTINGS["review_reply_text"]
                            loaded["review_reply_rental_text"] = DEFAULT_SETTINGS["review_reply_rental_text"]
                        merged = dict(DEFAULT_SETTINGS)
                        for key in DEFAULT_SETTINGS:
                            if key in loaded:
                                value = loaded[key]
                                if key in SENSITIVE_KEYS and isinstance(value, str) and value:
                                    try:
                                        value = secrets_mod.unprotect(value)
                                    except Exception:  # noqa: BLE001
                                        # Оставляем исходный шифротекст, чтобы не потерять его
                                        # при следующем сохранении, если расшифровать не удалось.
                                        self._undecrypted[key] = value
                                        self.decrypt_failures.append(key)
                                        value = ""
                                merged[key] = value
                        self.data = merged
                        return
            except Exception:  # noqa: BLE001
                pass
            # Повреждённый файл настроек не должен ронять приложение
            self.data = dict(DEFAULT_SETTINGS)

    def save(self):
        with self._lock:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            payload = dict(self.data)
            for key in SENSITIVE_KEYS:
                value = payload.get(key)
                if key in self._undecrypted and not (isinstance(value, str) and value):
                    # Поле не удалось расшифровать при загрузке — сохраняем прежний
                    # шифротекст, пока пользователь не введёт новое значение.
                    payload[key] = self._undecrypted[key]
                    continue
                if isinstance(value, str) and value:
                    # Fail closed: если шифрование недоступно, не сохраняем секрет открытым.
                    payload[key] = secrets_mod.protect(value)
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
            os.replace(tmp, self.path)
            for key in list(self._undecrypted):
                if isinstance(self.data.get(key), str) and self.data.get(key):
                    self._undecrypted.pop(key, None)
            if self.decrypt_failures:
                self.decrypt_failures = [
                    key for key in self.decrypt_failures if key in self._undecrypted]

    def get(self, key: str):
        with self._lock:
            return self.data.get(key, DEFAULT_SETTINGS.get(key))

    def set(self, key: str, value):
        with self._lock:
            self.data[key] = value
            self.save()

    def update(self, values: dict):
        with self._lock:
            self.data.update(values)
            self.save()
