# -*- coding: utf-8 -*-
"""Движок автоматизации: события FunPay, продажи, аренда, отзывы, проверки аккаунтов,
автоимпорт, автоподнятие лотов, Telegram и ежедневная сводка."""
import os
import queue
import random
import re
import threading
import time
from datetime import datetime

from .storage import (
    AccountStorage, STATUS_FREE, STATUS_RESERVED, STATUS_SOLD, STATUS_REFUNDED,
    STATUS_RENTED, STATUS_CHECK, STATUS_PROBLEM,
    ORDER_DELIVERED, ORDER_SOLD_OUT, ORDER_ERROR, ORDER_REFUNDED, PROCESSED_ORDER_STATUSES,
    RENTAL_ACTIVE, RENTAL_EXPIRED, RENTAL_RETURNED, RENTAL_REFUNDED,
)
from .settings import Settings
from .steamguard import generate_steam_guard_code
from .notifications import TelegramNotifier, LolkaNotifier
from .importer import (
    parse_text_records, parse_csv_records_with_lot, parse_csv_records_with_lot_cost,
    parse_xlsx_records, read_text_file,
)
from .version import APP_VERSION
from .account_checker import AccountChecker

PROBLEM_KEYWORDS = (
    "не заходит", "не работает", "не могу войти", "не могу зайти",
    "неверный пароль", "пароль не подходит", "не принимает пароль",
    "ошибка входа", "не пускает", "аккаунт не работает",
)
REFUND_KEYWORDS = (
    "возврат", "вернуть деньги", "верните деньги", "вернуть средства",
    "оформить возврат",
)


# ---------- Вспомогательные функции ----------
def _get(obj, *names, default=None):
    """Безопасно достаёт первое существующее поле из объекта (или словаря)."""
    for name in names:
        if isinstance(obj, dict):
            if name in obj and obj[name] is not None:
                return obj[name]
        elif hasattr(obj, name):
            value = getattr(obj, name)
            if value is not None:
                return value
    return default


def _enum_name(value) -> str:
    if value is None:
        return ""
    name = getattr(value, "name", None)
    if name:
        return str(name)
    return str(value)


def format_delivery(template: str, login: str, password: str, steam_guard: str,
                    email: str = "", email_password: str = "",
                    backup_codes: str = "", region: str = "", **extra) -> str:
    """Подставляет данные в шаблон выдачи (без падения на фигурных скобках)."""
    text = template or ""
    replacements = {
        "login": login, "password": password, "steam_guard": steam_guard,
        "email": email, "email_password": email_password,
        "backup_codes": backup_codes, "region": region,
    }
    replacements.update(extra)
    for key, value in replacements.items():
        text = text.replace("{" + key + "}", "" if value is None else str(value))
    return text


def render_delivery_preview(template: str, rental: bool = False) -> str:
    """Готовит пример сообщения покупателю по текущему шаблону."""
    sample = {
        "login": "demo_login", "password": "DemoPass123",
        "steam_guard": "ABC12", "email": "demo@example.com",
        "email_password": "DemoMailPass", "backup_codes": "11111\n22222",
        "region": "RU", "buyer": "Покупатель", "order_id": "DEMO-1",
        "lot_key": "500",
    }
    if rental:
        sample.update({"rent_until": "01.01.2027 12:00", "rent_duration": "1 ч."})
    return format_delivery(template or "", **sample)


def parse_time_hhmm(value: str) -> tuple[int, int] | None:
    match = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*", str(value or ""))
    if not match:
        return None
    hours, minutes = int(match.group(1)), int(match.group(2))
    if not (0 <= hours <= 23 and 0 <= minutes <= 59):
        return None
    return hours, minutes


def is_working_time(moment: datetime, start: str, end: str) -> bool:
    """Попадает ли момент в рабочие часы [start, end). Поддерживает ночной интервал."""
    start_parsed = parse_time_hhmm(start)
    end_parsed = parse_time_hhmm(end)
    if start_parsed is None or end_parsed is None:
        return True
    start_minutes = start_parsed[0] * 60 + start_parsed[1]
    end_minutes = end_parsed[0] * 60 + end_parsed[1]
    current = moment.hour * 60 + moment.minute
    if start_minutes == end_minutes:
        return True
    if start_minutes < end_minutes:
        return start_minutes <= current < end_minutes
    return current >= start_minutes or current < end_minutes


def compute_raise_delay(interval_minutes: float, jitter_seconds: float, rng=None) -> float:
    """Интервал следующего поднятия в секундах со случайным разбросом ± jitter."""
    try:
        interval = max(1.0, float(interval_minutes or 60))
    except (TypeError, ValueError):
        interval = 60.0
    try:
        jitter = max(0.0, float(jitter_seconds or 0))
    except (TypeError, ValueError):
        jitter = 0.0
    base = interval * 60.0
    delta = 0.0
    if jitter > 0:
        uniform = rng.uniform if rng is not None else random.uniform
        delta = uniform(-jitter, jitter)
    return max(1.0, base + delta)


def parse_auto_reply_rules(text: str) -> list[tuple[tuple[str, ...], str]]:
    """Разбирает правила автоответа: строки «слово1, слово2 | текст ответа»."""
    rules = []
    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "|" not in line:
            continue
        keywords_part, reply_part = line.split("|", 1)
        keywords = tuple(
            part.strip().lower()
            for part in re.split(r"[,;]", keywords_part)
            if part.strip()
        )
        reply = reply_part.strip()
        if keywords and reply:
            rules.append((keywords, reply))
    return rules


_DURATION_UNITS = (
    (r"месяц(?:а|ев)?|мес\.?|month(?:s)?", 30 * 24 * 60),
    (r"недел(?:я|и|ь|ю)?|week(?:s)?", 7 * 24 * 60),
    (r"дн(?:я|ей)?|день|сут(?:ок|ки)?|day(?:s)?|д", 24 * 60),
    (r"час(?:а|ов)?|hours?|hrs?|ч", 60),
    (r"мин(?:ут[аы]?)?|minutes?|mins?|m", 1),
)


def parse_duration_minutes(value) -> int | None:
    """Разбирает срок вида «30 мин», «1 час», «24 часа», «7 дней», «1h», «24h», «7d»."""
    text = str(value or "").strip().lower().replace(",", ".")
    if not text:
        return None
    match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([mhdw])", text)
    if match:
        mult = {"m": 1, "h": 60, "d": 1440, "w": 10080}[match.group(2)]
        minutes = int(round(float(match.group(1)) * mult))
        return minutes if minutes > 0 else None
    for pattern, mult in _DURATION_UNITS:
        match = re.search(r"(\d+(?:\.\d+)?)\s*(?:" + pattern + r")(?![а-яёa-z])", text)
        if match:
            minutes = int(round(float(match.group(1)) * mult))
            if minutes > 0:
                return minutes
    if text.isdigit() and int(text) > 0:
        return int(text)
    return None


def parse_rental_plans(text: str) -> dict[str, dict]:
    """Разбирает планы аренды: строки «ключ лота | срок | название» (название необязательно)."""
    plans: dict[str, dict] = {}
    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if "|" in line:
            parts = [p.strip() for p in line.split("|")]
        elif "=" in line:
            parts = [p.strip() for p in line.split("=")]
        else:
            parts = [p.strip() for p in line.split(None, 1)]
        if len(parts) < 2:
            continue
        lot_key = parts[0].strip()
        duration_text = parts[1].strip()
        minutes = parse_duration_minutes(duration_text)
        if not lot_key or not minutes:
            continue
        label = parts[2] if len(parts) >= 3 and parts[2] else duration_text
        plans[lot_key.lower()] = {
            "lot_key": lot_key, "minutes": minutes, "label": label,
            "duration_text": duration_text,
        }
    return plans


def parse_review_bonus_rules(text: str) -> dict[str, dict]:
    """Разбирает правила бонуса за отзыв по лотам.

    Строка: «ключ лота | бонус | условие»; бонус — срок вида 1h, 2h, 60 мин;
    условие необязательно: positive (только положительные) или all (все отзывы).
    Если условие не указано — используется общий режим из настроек.
    """
    rules: dict[str, dict] = {}
    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if "|" in line:
            parts = [p.strip() for p in line.split("|")]
        elif "=" in line:
            parts = [p.strip() for p in line.split("=")]
        else:
            parts = [p.strip() for p in line.split(None, 1)]
        if len(parts) < 2:
            continue
        lot_key = parts[0].strip()
        minutes = parse_duration_minutes(parts[1].strip())
        if not lot_key or not minutes:
            continue
        mode = ""
        if len(parts) >= 3 and parts[2].strip():
            raw_mode = parts[2].strip().lower()
            if raw_mode in ("positive", "положительные", "позитив", "positive_only"):
                mode = "positive"
            elif raw_mode in ("all", "все", "любые", "any"):
                mode = "all"
            else:
                continue
        rules[lot_key.lower()] = {"lot_key": lot_key, "minutes": minutes, "mode": mode}
    return rules


def format_ts(timestamp) -> str:
    try:
        return datetime.fromtimestamp(float(timestamp)).strftime("%d.%m.%Y %H:%M")
    except (TypeError, ValueError, OSError, OverflowError):
        return ""


def format_duration_minutes(minutes) -> str:
    try:
        total = int(round(float(minutes)))
    except (TypeError, ValueError):
        return ""
    if total <= 0:
        return ""
    if total % 1440 == 0:
        days = total // 1440
        return f"{days} дн."
    if total % 60 == 0:
        hours = total // 60
        return f"{hours} ч."
    if total > 60:
        return f"{total // 60} ч. {total % 60} мин."
    return f"{total} мин."


class FunPayEngine:
    """Потоковый движок. FunPayAPI импортируется лениво, чтобы GUI работал без библиотеки."""

    def __init__(self, settings: Settings, storage: AccountStorage, log,
                 api_factory=None, notifier=None, account_checker=None,
                 check_async: bool = True, lolka_notifier=None):
        self.settings = settings
        self.storage = storage
        self.log = log
        self._api_factory = api_factory
        self.notifier = notifier if notifier is not None else TelegramNotifier(settings, log)
        self.lolka_notifier = lolka_notifier if lolka_notifier is not None else LolkaNotifier(settings, log)
        self._account_checker = account_checker
        self._check_async = check_async
        self._stop_event = threading.Event()
        self._thread = None
        self._listener_thread = None
        self._event_queue = None
        self._replied_chats = set()
        self._pending_replies: list[dict] = []
        self._stock_alerts: dict[str, int] = {}
        self._followup_retry_at: dict[str, float] = {}
        self._last_raise = 0.0
        self._next_raise_at = 0.0
        self._raise_retry_count = 0
        self._last_import_check = 0.0
        self._last_lot_sync = 0.0
        self._last_daily_check = 0.0
        self._last_telegram_poll = 0.0
        self._checks_lock = threading.Lock()
        self._checks_in_progress: set[int] = set()
        self._check_semaphore = threading.Semaphore(2)
        self._last_account_check_scan = 0.0
        self._account_check_started_at = 0.0
        self._acc = None
        self._running = False

    @property
    def account_checker(self):
        if self._account_checker is None:
            self._account_checker = AccountChecker(self.settings, self.log)
        return self._account_checker

    # ---------- Управление потоком ----------
    @property
    def running(self) -> bool:
        return self._running

    def start(self):
        if self._running:
            self.log.warn("Движок уже запущен")
            return
        token = (self.settings.get("golden_key") or "").strip()
        if not token:
            self.log.error("Не указан золотой ключ FunPay. Откройте вкладку «Настройки».")
            return
        self._stop_event.clear()
        self._running = True
        self._replied_chats = set()
        self._pending_replies = []
        self._last_raise = 0.0
        self._next_raise_at = 0.0
        self._raise_retry_count = 0
        self._last_import_check = 0.0
        self._last_lot_sync = 0.0
        self._last_daily_check = 0.0
        self._last_telegram_poll = 0.0
        self._last_account_check_scan = 0.0
        self._account_check_started_at = time.time()
        self._thread = threading.Thread(target=self._run, name="FunPayEngine", daemon=True)
        self._thread.start()
        self.log.info("Движок запущен")

    def stop(self):
        if not self._running and (self._thread is None or not self._thread.is_alive()):
            self.log.info("Движок уже остановлен")
            return
        self._stop_event.set()
        self.log.info("Остановка движка...")

    def join(self, timeout: float = 5.0):
        if self._thread is not None:
            self._thread.join(timeout)

    # ---------- Создание подключения ----------
    def _create_runner(self, token: str):
        if self._api_factory is not None:
            acc = self._api_factory(token)
            runner = getattr(acc, "runner", None)
            if runner is None:
                from FunPayAPI import Runner
                runner = Runner(acc)
            return acc, runner
        from FunPayAPI import Account, Runner
        acc = Account(token).get()
        return acc, Runner(acc)

    @staticmethod
    def _open_events(runner, delay):
        try:
            return runner.listen(requests_delay=delay, ignore_exceptions=False)
        except TypeError:
            return runner.listen(requests_delay=delay)

    def _remember_account_name(self, username) -> None:
        """Сохраняет имя привязанного аккаунта FunPay для отображения в окне."""
        name = str(username or "").strip()
        if not name:
            return
        try:
            if self.settings.get("funpay_account") != name:
                self.settings.set("funpay_account", name)
        except Exception:  # noqa: BLE001
            pass

    # ---------- Основной цикл ----------
    def _run(self):
        token = (self.settings.get("golden_key") or "").strip()
        try:
            try:
                acc, runner = self._create_runner(token)
                self._acc = acc
                username = _get(acc, "username", "nickname", default="")
                self._remember_account_name(username)
                self.log.info(f"Подключение к FunPay выполнено (аккаунт: {username or 'неизвестно'})")
            except Exception as exc:  # noqa: BLE001
                self.log.error(f"Не удалось подключиться к FunPay (проверьте интернет и золотой ключ): {exc}")
                return

            event_queue: queue.Queue = queue.Queue()
            self._event_queue = event_queue
            listener = threading.Thread(target=self._listen_loop, args=(runner, token, event_queue),
                                        name="FunPayListener", daemon=True)
            self._listener_thread = listener
            listener.start()
            self._try_raise(self._acc)

            while True:
                try:
                    event = event_queue.get_nowait()
                except queue.Empty:
                    event = None
                if event is not None:
                    self._process_event_safe(event)
                    continue
                self._run_timers()
                if self._stop_event.is_set():
                    break
                try:
                    event = event_queue.get(timeout=0.2)
                except queue.Empty:
                    continue
                self._process_event_safe(event)
        finally:
            self._acc = None
            self._event_queue = None
            self._listener_thread = None
            self._running = False
            self._thread = None
            self.log.info("Движок остановлен")

    def _listen_loop(self, runner, token: str, event_queue: queue.Queue):
        failures = 0
        while not self._stop_event.is_set():
            delay = self._safe_number("poll_delay", 4, 1, 120)
            try:
                events = self._open_events(runner, delay)
                for event in events:
                    if self._stop_event.is_set():
                        break
                    event_queue.put(event)
                    failures = 0
                if self._stop_event.is_set():
                    break
                self.log.warn("Поток событий FunPay завершился, переподключаюсь...")
            except Exception as exc:  # noqa: BLE001
                if self._stop_event.is_set():
                    break
                failures += 1
                self.log.error(f"Ошибка получения событий FunPay: {exc}")
            backoff = min(60.0, 5.0 * (2 ** min(failures - 1, 4))) if failures > 0 else 1.0
            reconnected = False
            while not self._stop_event.is_set():
                if self._stop_event.wait(backoff):
                    return
                try:
                    acc, runner = self._create_runner(token)
                    self._acc = acc
                    failures = 0
                    username = _get(acc, "username", "nickname", default="")
                    self._remember_account_name(username)
                    self.log.info(f"Переподключение к FunPay выполнено (аккаунт: {username or 'неизвестно'})")
                    reconnected = True
                    break
                except Exception as exc:  # noqa: BLE001
                    self.log.error(f"Не удалось переподключиться к FunPay: {exc}")
                    backoff = min(60.0, max(10.0, backoff * 2))
            if not reconnected:
                return

    def _process_event_safe(self, event):
        try:
            self._handle_event(self._acc, event)
        except Exception as exc:  # noqa: BLE001
            self.log.error(f"Ошибка обработки события: {exc}")

    def _run_timers(self):
        now = time.time()
        acc = self._acc
        self._safe_call("Автоответы", self._process_pending_replies, acc, now)
        self._safe_call("Сообщения после выдачи", self._process_followups, acc, now)
        self._safe_call("Аренды", self._process_rental_timers, acc, now)
        self._safe_call("Проверка аккаунтов", self._process_account_checks, now)
        self._safe_call("Автоимпорт", self._auto_import_step, now)
        self._safe_call("Автоподнятие", self._try_raise, acc)
        self._safe_call("Автопереключатель лотов", self._sync_lots, acc, now)
        self._safe_call("Telegram", self._poll_telegram, acc, now)
        self._safe_call("Сводка дня", self._maybe_daily_summary, now)

    def _safe_call(self, label: str, func, *args):
        try:
            func(*args)
        except Exception as exc:  # noqa: BLE001
            self.log.error(f"{label}: {exc}")

    def _safe_float(self, key, default, minimum, maximum) -> float:
        try:
            value = float(self.settings.get(key))
            if value < minimum or value > maximum:
                raise ValueError
            return value
        except Exception:  # noqa: BLE001
            self.log.warn(f"Некорректное значение настройки {key}, используется {default}")
            return float(default)

    def _safe_number(self, key, default, minimum, maximum):
        value = self._safe_float(key, default, minimum, maximum)
        return int(value) if float(value).is_integer() else value

    # ---------- Обработка событий ----------
    def _handle_event(self, acc, event):
        etype = _get(event, "type")
        type_name = _enum_name(etype).upper()
        if type_name == "NEW_ORDER":
            self._handle_new_order(acc, _get(event, "order"))
        elif type_name == "NEW_MESSAGE":
            self._handle_new_message(acc, _get(event, "message"))
        elif type_name == "ORDER_STATUS_CHANGED":
            self._handle_order_status_changed(acc, _get(event, "order"))
        elif type_name == "INITIAL_ORDER":
            order = _get(event, "order")
            if order is not None:
                order_id = _get(order, "id", default="?")
                self.log.info(f"Обнаружен существующий заказ №{order_id} — автоматически не обрабатывается")
        else:
            return

    def _chat_id_for_order(self, acc, order, buyer):
        raw = _get(order, "chat_id", "chat")
        if raw not in (None, ""):
            if isinstance(raw, (int, str)):
                return raw
            nested = _get(raw, "id", "chat_id")
            if nested is not None:
                return nested
        if buyer and acc is not None:
            try:
                chat = acc.get_chat_by_name(str(buyer), True)
                chat_id = _get(chat, "id", "chat_id")
                if chat_id is not None:
                    return chat_id
            except Exception:  # noqa: BLE001
                pass
        return None

    def _find_rental_plan(self, order_text: str, lot_id):
        plans = parse_rental_plans(self.settings.get("rental_plans") or "")
        if not plans:
            return None
        if lot_id not in (None, ""):
            plan = plans.get(str(lot_id).strip().lower())
            if plan:
                return plan
        text = (order_text or "").lower()
        for key, plan in plans.items():
            if key and key in text:
                return plan
        return None

    def _handle_new_order(self, acc, order):
        if order is None:
            return
        order_id = str(_get(order, "id", default="?")).strip().lstrip("#")
        description = str(_get(order, "description", "title", default="") or "")
        subcategory = str(_get(order, "subcategory_name", default="") or "")
        lot_id = _get(order, "lot_id")
        if lot_id is None:
            match = re.search(r"(?:лот[а-я\s]*№?\s*|#)(\d{5,})", description, re.IGNORECASE)
            if match:
                lot_id = match.group(1)
        buyer = _get(order, "buyer_username", "buyer", default="")
        try:
            price = float(_get(order, "price", "sum", default=0) or 0)
        except (TypeError, ValueError):
            price = 0.0
        order_text = f"{description} {subcategory}"

        existing = self.storage.get_order(order_id) if order_id != "?" else None
        if existing and existing.get("status") in PROCESSED_ORDER_STATUSES:
            self.log.info(
                f"Заказ №{order_id} уже обработан (статус: {existing.get('status')}) — "
                "повторное событие пропущено"
            )
            return

        self.log.info(f"Новый заказ №{order_id}: {description[:120]}")
        chat_id = self._chat_id_for_order(acc, order, buyer)

        plan = self._find_rental_plan(order_text, lot_id)
        if plan is not None:
            self._handle_rental_order(acc, order, order_id, description, buyer, price,
                                      chat_id, plan, order_text)
            return

        account = self._reserve_account_for_delivery(order_text, lot_id, order_id)
        if account is None:
            self.log.warn(f"Заказ №{order_id}: свободный аккаунт не найден — сообщаем покупателю")
            self._send(acc, order, buyer, self.settings.get("sold_out_text"))
            self.storage.upsert_order(
                order_id, chat_id=str(chat_id or ""), buyer=str(buyer or ""),
                lot_key=str(lot_id or ""), description=description, price=price,
                status=ORDER_SOLD_OUT,
            )
            self._notify(f"Заказ №{order_id}: нет свободного аккаунта (лот {lot_id or 'не определён'}). "
                         f"Покупатель: {buyer or 'неизвестен'}")
            return

        steam_guard = ""
        secret = (account.get("steam_guard") or "").strip()
        if secret:
            try:
                steam_guard = generate_steam_guard_code(secret)
            except Exception as exc:  # noqa: BLE001
                self.log.error(f"Заказ №{order_id}: ошибка генерации Steam Guard: {exc}")
                steam_guard = ""
        text = format_delivery(
            self.settings.get("delivery_template"),
            account["login"], account["password"], steam_guard,
            email=account.get("email") or "", email_password=account.get("email_password") or "",
            backup_codes=account.get("backup_codes") or "", region=account.get("region") or "",
        )
        ok = self._send(acc, order, buyer, text)
        if ok:
            self.storage.set_status(account["id"], STATUS_SOLD)
            followup_text = (self.settings.get("post_delivery_text") or "").strip()
            delay_minutes = self._safe_float("post_delivery_delay_minutes", 0, 0, 100000)
            followup_due = None
            if followup_text and chat_id is not None:
                followup_due = time.time() + delay_minutes * 60
            self.storage.upsert_order(
                order_id, chat_id=str(chat_id or ""), buyer=str(buyer or ""),
                lot_key=account["lot_key"], description=description, price=price,
                account_id=account["id"], account_login=account["login"],
                status=ORDER_DELIVERED, followup_due=followup_due, followup_sent=0,
                order_kind="sale",
            )
            self.log.info(
                f"Заказ №{order_id}: выдан аккаунт «{account['login']}» (ключ {account['lot_key']}), "
                f"статус — {STATUS_SOLD}"
            )
            self._notify_buttons(
                f"Новый заказ №{order_id} выдан: лот {account['lot_key']}, аккаунт {account['login']}, "
                f"сумма {price:g}. Покупатель: {buyer or 'неизвестен'}{self._buyer_note(buyer)}",
                [[("Заменить аккаунт", f"/replace {order_id}")]],
            )
            self._check_stock_after_sale(account["lot_key"])
        else:
            self.storage.set_status(account["id"], STATUS_FREE)
            self.storage.upsert_order(
                order_id, chat_id=str(chat_id or ""), buyer=str(buyer or ""),
                lot_key=account["lot_key"], description=description, price=price,
                account_id=account["id"], account_login=account["login"], status=ORDER_ERROR,
                order_kind="sale",
            )
            self.log.error(f"Заказ №{order_id}: не удалось отправить данные покупателю, аккаунт остался свободен")

    def _handle_rental_order(self, acc, order, order_id, description, buyer, price,
                             chat_id, plan, order_text):
        plan_key = plan["lot_key"]
        duration = int(plan["minutes"])
        now = time.time()

        # Продление существующей аренды этого же покупателя на этот же лот
        if buyer:
            rental = self.storage.active_rental_for_buyer_lot(str(buyer), plan_key)
            if rental:
                new_ends = max(float(rental["ends_at"]), now) + duration * 60
                updated = self.storage.extend_rental(rental["id"], new_ends)
                account = (self.storage.get_account(rental["account_id"])
                           if rental.get("account_id") else None)
                login = (account or {}).get("login") or rental.get("account_login") or ""
                text = format_delivery(
                    self.settings.get("rental_extended_text"), str(login), "", "",
                    buyer=str(buyer), rent_until=format_ts(new_ends),
                    rent_duration=format_duration_minutes(duration),
                    order_id=order_id, lot_key=plan_key,
                )
                ok = self._send(acc, order, buyer, text)
                if not ok:
                    self.log.error(f"Заказ №{order_id}: аренда продлена, но сообщение покупателю не отправлено")
                self.storage.upsert_order(
                    order_id, chat_id=str(chat_id or rental.get("chat_id") or ""),
                    buyer=str(buyer), lot_key=plan_key, description=description,
                    price=price, account_id=rental.get("account_id"), account_login=login,
                    status=ORDER_DELIVERED, order_kind="rent", rental_id=rental["id"],
                )
                self.log.info(
                    f"Заказ №{order_id}: аренда аккаунта «{login}» продлена на "
                    f"{format_duration_minutes(duration)} до {format_ts(new_ends)}"
                )
                self._notify(
                    f"Заказ №{order_id}: аренда продлена. Аккаунт {login}, лот {plan_key}, "
                    f"до {format_ts(new_ends)}, сумма {price:g}. Покупатель: {buyer}"
                )
                return

        account = self._reserve_account_for_delivery(order_text, plan_key, order_id)
        if account is None:
            self.log.warn(f"Заказ №{order_id} (аренда): свободный аккаунт для лота {plan_key} не найден")
            busy_text = self.settings.get("rental_busy_text") or self.settings.get("sold_out_text")
            self._send(acc, order, buyer, busy_text)
            self.storage.upsert_order(
                order_id, chat_id=str(chat_id or ""), buyer=str(buyer or ""),
                lot_key=plan_key, description=description, price=price,
                status=ORDER_SOLD_OUT, order_kind="rent",
            )
            self._notify(f"Заказ №{order_id} (аренда): нет свободного аккаунта (лот {plan_key}). "
                         f"Покупатель: {buyer or 'неизвестен'}")
            return

        steam_guard = ""
        secret = (account.get("steam_guard") or "").strip()
        if secret:
            try:
                steam_guard = generate_steam_guard_code(secret)
            except Exception as exc:  # noqa: BLE001
                self.log.error(f"Заказ №{order_id}: ошибка генерации Steam Guard: {exc}")
                steam_guard = ""
        ends_at = now + duration * 60
        text = format_delivery(
            self.settings.get("rental_delivery_template"),
            account["login"], account["password"], steam_guard,
            email=account.get("email") or "", email_password=account.get("email_password") or "",
            backup_codes=account.get("backup_codes") or "", region=account.get("region") or "",
            rent_until=format_ts(ends_at), rent_duration=format_duration_minutes(duration),
            rent_minutes=duration, order_id=order_id, lot_key=plan_key, buyer=str(buyer or ""),
        )
        ok = self._send(acc, order, buyer, text)
        if ok:
            self.storage.set_status(account["id"], STATUS_RENTED)
            rental = self.storage.create_rental(
                order_id, account["id"], plan_key, str(buyer or ""), chat_id or "",
                duration, now, ends_at,
            )
            self.storage.upsert_order(
                order_id, chat_id=str(chat_id or ""), buyer=str(buyer or ""),
                lot_key=plan_key, description=description, price=price,
                account_id=account["id"], account_login=account["login"],
                status=ORDER_DELIVERED, order_kind="rent", rental_id=rental.get("id"),
            )
            self.log.info(
                f"Заказ №{order_id}: выдан аккаунт «{account['login']}» в аренду на "
                f"{format_duration_minutes(duration)} до {format_ts(ends_at)}"
            )
            self._notify_buttons(
                f"Новый заказ №{order_id} (аренда): лот {plan_key}, аккаунт {account['login']}, "
                f"до {format_ts(ends_at)}, сумма {price:g}. Покупатель: {buyer or 'неизвестен'}"
                f"{self._buyer_note(buyer)}",
                [[("Продлить +1ч", f"/extend {rental['id']} 60"),
                  ("Завершить", f"/finish {rental['id']}")]],
            )
            self._check_stock_after_sale(account["lot_key"])
        else:
            self.storage.set_status(account["id"], STATUS_FREE)
            self.storage.upsert_order(
                order_id, chat_id=str(chat_id or ""), buyer=str(buyer or ""),
                lot_key=plan_key, description=description, price=price,
                account_id=account["id"], account_login=account["login"],
                status=ORDER_ERROR, order_kind="rent",
            )
            self.log.error(f"Заказ №{order_id}: не удалось отправить данные покупателю, аккаунт остался свободен")

    def _check_stock_after_sale(self, lot_key: str):
        try:
            threshold = int(float(self.settings.get("low_stock_threshold")))
        except (TypeError, ValueError):
            threshold = 3
        if threshold <= 0:
            return
        free = self.storage.count_free(lot_key)
        if free <= threshold:
            if self._stock_alerts.get(lot_key) == free:
                return
            self._stock_alerts[lot_key] = free
            if free <= 0:
                message = f"Товар закончился: лот {lot_key} — свободных аккаунтов 0"
            else:
                message = f"Мало товара: лот {lot_key} — осталось свободных {free} (порог {threshold})"
            self.log.warn(message)
            self._notify(message)
        else:
            self._stock_alerts.pop(lot_key, None)

    def _notify(self, text: str):
        for channel, notifier in (("Telegram", self.notifier), ("Lolka", self.lolka_notifier)):
            if notifier is None:
                continue
            try:
                notifier.send(str(text))
            except Exception as exc:  # noqa: BLE001
                self.log.error(f"Ошибка уведомления {channel}: {type(exc).__name__}: {exc}")

    def _notify_buttons(self, text: str, buttons):
        """Уведомление с inline-кнопками (для Telegram; Lolka получает текст)."""
        sent = False
        for channel, notifier in (("Telegram", self.notifier), ("Lolka", self.lolka_notifier)):
            if notifier is None:
                continue
            try:
                if channel == "Telegram" and hasattr(notifier, "send_buttons"):
                    ok = notifier.send_buttons(str(text), buttons)
                else:
                    ok = notifier.send(str(text))
                sent = bool(ok) or sent
            except Exception as exc:  # noqa: BLE001
                self.log.error(f"Ошибка уведомления {channel}: {type(exc).__name__}: {exc}")
        return sent

    def _send_message_to_chat(self, acc, chat_id, text) -> bool:
        if acc is None or not text or chat_id in (None, ""):
            return False
        try:
            target = chat_id
            if isinstance(chat_id, str) and chat_id.strip().lstrip("-").isdigit():
                target = int(chat_id.strip())
            acc.send_message(target, str(text))
            return True
        except Exception as exc:  # noqa: BLE001
            self.log.error(f"Ошибка отправки сообщения в чат {chat_id}: {exc}")
            return False

    def _send(self, acc, order, buyer, text) -> bool:
        if not text:
            return False
        try:
            chat_id = self._chat_id_for_order(acc, order, buyer)
            if isinstance(chat_id, (int, str)) and chat_id not in ("", None):
                acc.send_message(chat_id, str(text))
                return True
            if buyer:
                acc.send_message(0, str(text), chat_name=str(buyer))
                return True
            self.log.error("Не удалось определить чат для отправки сообщения")
            return False
        except Exception as exc:  # noqa: BLE001
            self.log.error(f"Ошибка отправки сообщения: {exc}")
            return False

    def _buyer_note(self, buyer: str) -> str:
        if not buyer:
            return ""
        try:
            history = self.storage.buyer_history(buyer)
        except Exception:  # noqa: BLE001
            return ""
        total = int(history.get("total") or 0)
        refunds = int(history.get("refunds") or 0)
        if total <= 1 and refunds <= 0:
            return ""
        note = f" История покупателя: заказов {total}, возвратов {refunds}"
        if refunds > 0:
            note += " ⚠"
        return note

    def _reserve_account_for_delivery(self, order_text: str, lot_key, order_id: str = ""):
        """Берёт свободный аккаунт; при включённой проверке отбраковывает нерабочие."""
        check_enabled = bool(self.settings.get("pre_delivery_check"))
        while True:
            account = self.storage.reserve_free_for_order(order_text, lot_key)
            if account is None:
                return None
            if not check_enabled:
                return account
            try:
                result = self.account_checker.check_account(account, change_password=False)
            except Exception as exc:  # noqa: BLE001
                self.log.warn(f"Заказ №{order_id}: проверка перед выдачей не выполнена: {exc}")
                return account
            if not isinstance(result, dict):
                return account
            ok = bool(result.get("ok"))
            message = str(result.get("message") or "")
            try:
                self.storage.set_check_result(account["id"], ok, message, time.time())
            except Exception:  # noqa: BLE001
                pass
            if ok:
                self.log.info(f"Заказ №{order_id}: аккаунт «{account['login']}» прошёл проверку перед выдачей")
                return account
            if bool(result.get("retryable")):
                self.log.warn(
                    f"Заказ №{order_id}: проверка аккаунта «{account['login']}» временно не удалась "
                    f"({message}) — выдаю без блокировки"
                )
                return account
            self.storage.set_status(account["id"], STATUS_PROBLEM)
            self.log.warn(
                f"Заказ №{order_id}: аккаунт «{account['login']}» не прошёл проверку ({message}) — "
                "помечен «требует внимания», пробую следующий"
            )
            self._notify(
                f"Проверка перед выдачей: аккаунт {account['login']} (лот {account['lot_key']}) "
                f"помечен «требует внимания»: {message}"
            )

    def _replace_order_account(self, acc, order):
        """Заменяет аккаунт в выданном заказе на свободный из того же лота."""
        if not order:
            return False, "Заказ не найден."
        order_id = str(order.get("order_id") or "").strip().lstrip("#")
        if str(order.get("order_kind") or "sale") == "rent":
            return False, "Для аренды замена не поддерживается — используйте продление или завершение."
        count = int(order.get("replacement_count") or 0)
        if count >= 3:
            return False, "Достигнут лимит автозамен (3) по этому заказу."
        lot_key = str(order.get("lot_key") or "").strip()
        old_account_id = order.get("account_id")
        old_account = self.storage.get_account(int(old_account_id)) if old_account_id else None
        if not lot_key and old_account:
            lot_key = str(old_account.get("lot_key") or "")
        description = str(order.get("description") or "")
        new_account = self._reserve_account_for_delivery(description, lot_key, order_id)
        if new_account is None:
            return False, f"Нет свободного аккаунта для замены по лоту {lot_key or 'не указан'}."
        old_status = (old_account or {}).get("status")
        if old_account_id:
            try:
                self.storage.set_status(int(old_account_id), STATUS_PROBLEM)
            except Exception:  # noqa: BLE001
                pass
        secret = (new_account.get("steam_guard") or "").strip()
        try:
            guard = generate_steam_guard_code(secret) if secret else ""
        except Exception:  # noqa: BLE001
            guard = ""
        text = format_delivery(
            self.settings.get("delivery_template"),
            new_account["login"], new_account["password"], guard,
            email=new_account.get("email") or "",
            email_password=new_account.get("email_password") or "",
            backup_codes=new_account.get("backup_codes") or "",
            region=new_account.get("region") or "",
            order_id=order_id, lot_key=lot_key,
            buyer=str(order.get("buyer") or ""),
        )
        ok = self._send_message_to_chat(acc, order.get("chat_id"), text)
        if not ok:
            self.storage.set_status(new_account["id"], STATUS_FREE)
            if old_account_id and old_status:
                try:
                    self.storage.set_status(int(old_account_id), old_status)
                except Exception:  # noqa: BLE001
                    pass
            return False, "Не удалось отправить данные замены покупателю."
        self.storage.set_status(new_account["id"], STATUS_SOLD)
        self.storage.upsert_order(
            order_id, account_id=new_account["id"], account_login=new_account["login"],
            status=ORDER_DELIVERED, replacement_count=count + 1,
        )
        message = f"Заказ №{order_id}: аккаунт заменён на «{new_account['login']}» (лот {lot_key})"
        self.log.info(message)
        self._notify(message + f". Покупатель: {order.get('buyer') or 'неизвестен'}")
        return True, message

    def _handle_buyer_issue(self, acc, msg, chat_id, author, text, now) -> bool:
        """Реакция на жалобу покупателя: автозамена или заявка на возврат."""
        low = str(text or "").lower()
        is_problem = any(keyword in low for keyword in PROBLEM_KEYWORDS)
        is_refund = any(keyword in low for keyword in REFUND_KEYWORDS)
        if not (is_problem or is_refund):
            return False
        try:
            order = self.storage.latest_order_for_chat(chat_id, author, sale_only=False)
        except Exception:  # noqa: BLE001
            order = None
        if not order:
            return False
        order_id = str(order.get("order_id") or "")
        if is_refund:
            self.log.warn(f"Заявка на возврат: заказ №{order_id}, покупатель {author or '—'}")
            self._send_message_to_chat(
                acc, chat_id, "Передал запрос на возврат продавцу — ожидайте ответа.")
            self._notify(
                f"Заявка на возврат: заказ №{order_id}, покупатель {author or 'неизвестен'}. "
                f"{str(text or '')[:160]}"
            )
            return True
        if not bool(self.settings.get("auto_replace_enabled")):
            self._send_message_to_chat(acc, chat_id, "Передал продавцу — он проверит аккаунт и ответит.")
            self._notify(
                f"Жалоба на аккаунт: заказ №{order_id}, покупатель {author or 'неизвестен'}. "
                f"{str(text or '')[:160]}"
            )
            return True
        if str(order.get("order_kind") or "sale") == "rent":
            self.log.warn(f"Жалоба на аренду по заказу №{order_id}: требуется решение продавца")
            self._notify(
                f"Жалоба на аренду: заказ №{order_id}, покупатель {author or 'неизвестен'}. "
                f"{str(text or '')[:160]}"
            )
            self._send_message_to_chat(acc, chat_id, "Передал продавцу — он проверит аренду и ответит.")
            return True
        try:
            window_hours = float(str(self.settings.get("auto_replace_window_hours") or 48).replace(",", "."))
        except (TypeError, ValueError):
            window_hours = 48.0
        try:
            created_at = float(order.get("created_at") or 0)
        except (TypeError, ValueError):
            created_at = 0.0
        if window_hours > 0 and created_at and (now - created_at) > window_hours * 3600:
            self.log.warn(
                f"Жалоба по заказу №{order_id}: заказ старше {window_hours:g} ч — "
                "автозамена не выполняется"
            )
            self._send_message_to_chat(
                acc, chat_id, "Заказ оформлен давно — передал продавцу, он свяжется с вами.")
            self._notify(
                f"Жалоба на аккаунт по заказу №{order_id} (старше {window_hours:g} ч): "
                f"автозамена не выполнена. Покупатель: {author or 'неизвестен'}. "
                f"{str(text or '')[:160]}"
            )
            return True
        ok, message = self._replace_order_account(acc, order)
        if ok:
            return True
        self.log.warn(f"Автозамена по заказу №{order_id} не выполнена: {message}")
        self._send_message_to_chat(
            acc, chat_id, "Свободной замены сейчас нет — передал продавцу, он свяжется с вами.")
        self._notify(
            f"Не удалось автозаменить аккаунт по заказу №{order_id}: {message}. "
            f"Покупатель: {author or 'неизвестен'}"
        )
        return True

    # ---------- Возвраты ----------
    def _handle_order_status_changed(self, acc, order):
        if order is None:
            return
        status = _get(order, "status")
        status_name = _enum_name(status).upper()
        if "REFUND" in status_name:
            order_id = str(_get(order, "id", default="")).strip().lstrip("#")
            if order_id:
                self._handle_refund(order_id)

    def _handle_refund(self, order_id: str):
        order_id = str(order_id or "").strip().lstrip("#")
        if not order_id:
            return
        existing = self.storage.get_order(order_id)
        if existing and existing.get("status") == ORDER_REFUNDED:
            rental = self.storage.get_rental_by_order(order_id)
            if not rental or rental.get("status") != RENTAL_ACTIVE:
                return
        updated = self.storage.mark_refund(order_id)
        if updated is None:
            message = f"Возврат по заказу №{order_id}: заказ не найден в истории (аккаунт не изменён)"
            self.log.warn(message)
            self._notify(message)
            return
        login = updated.get("account_login") or "неизвестно"
        if updated.get("order_kind") == "rent":
            message = (f"Возврат по заказу №{order_id}: аренда прекращена, аккаунт «{login}» "
                       f"помечен как «{STATUS_REFUNDED}»")
        else:
            message = (f"Возврат по заказу №{order_id}: аккаунт «{login}» помечен как «{STATUS_REFUNDED}» "
                       "и больше не выдаётся")
        self.log.warn(message)
        self._notify(message)

    # ---------- Аренда: таймеры, продление, завершение ----------
    def _process_rental_timers(self, acc, now=None):
        now = time.time() if now is None else now
        for rental in self.storage.active_rentals():
            try:
                ends_at = float(rental["ends_at"])
            except (TypeError, ValueError):
                continue
            if ends_at <= now:
                self._expire_rental(rental, acc, now)
            else:
                self._send_due_rental_reminders(acc, rental, now)

    def _send_due_rental_reminders(self, acc, rental, now):
        if acc is None:
            return
        try:
            lead1 = int(float(self.settings.get("rental_reminder_1_minutes") or 0))
            lead2 = int(float(self.settings.get("rental_reminder_2_minutes") or 0))
        except (TypeError, ValueError):
            return
        leads = sorted({x for x in (lead1, lead2) if x > 0})
        if not leads:
            return
        ends_at = float(rental["ends_at"])
        sent = {x.strip() for x in str(rental.get("reminders_sent") or "").split(",") if x.strip()}
        due = [lead for lead in leads
               if str(lead) not in sent and now >= ends_at - lead * 60]
        if not due:
            return
        for lead in due:
            self.storage.mark_rental_reminder(rental["id"], lead)
        minutes_left = max(0, int((ends_at - now) // 60))
        text = format_delivery(
            self.settings.get("rental_reminder_text"), rental.get("account_login") or "", "", "",
            buyer=rental.get("buyer") or "", rent_until=format_ts(ends_at),
            minutes_left=minutes_left, minutes=minutes_left,
            order_id=rental.get("order_id") or "", lot_key=rental.get("lot_key") or "",
        )
        if text and self._send_message_to_chat(acc, rental.get("chat_id"), text):
            self.log.info(f"Аренда по заказу №{rental.get('order_id')}: отправлено напоминание "
                          f"(осталось ~{minutes_left} мин.)")
        elif text:
            self.log.error(f"Аренда по заказу №{rental.get('order_id')}: не удалось отправить напоминание")

    def _expire_rental(self, rental, acc, now):
        rental_id = rental["id"]
        order_id = rental.get("order_id") or ""
        account_id = rental.get("account_id")
        updated = self.storage.set_rental_status(rental_id, RENTAL_EXPIRED, ended_at=float(now))
        account = self.storage.get_account(account_id) if account_id else None
        if account and account.get("status") in (STATUS_RENTED, STATUS_RESERVED):
            self.storage.set_status(account_id, STATUS_CHECK)
        login = (account or {}).get("login") or rental.get("account_login") or "неизвестно"
        text_tpl = self.settings.get("rental_expired_text") or ""
        if text_tpl and acc is not None and rental.get("chat_id"):
            text = format_delivery(
                text_tpl, str(login), "", "", buyer=rental.get("buyer") or "",
                rent_until=format_ts(rental.get("ends_at") or now),
                order_id=order_id, lot_key=rental.get("lot_key") or "",
            )
            if text:
                self._send_message_to_chat(acc, rental.get("chat_id"), text)
        self.log.info(f"Аренда по заказу №{order_id} истекла: аккаунт «{login}» переведён в «{STATUS_CHECK}»")
        self._notify(f"Аренда по заказу №{order_id} истекла. Аккаунт «{login}» переведён в «{STATUS_CHECK}».")
        if account_id:
            change_password = bool(self.settings.get("rental_auto_change_password"))
            self._start_account_check(account_id, change_password=change_password, reason="rental_end")

    def extend_rental(self, rental_id, minutes, acc=None, notify_buyer=True):
        rental = self.storage.get_rental(rental_id)
        if not rental or rental.get("status") != RENTAL_ACTIVE:
            return None
        try:
            minutes = int(minutes)
        except (TypeError, ValueError):
            return None
        if minutes <= 0:
            return None
        now = time.time()
        new_ends = max(float(rental["ends_at"]), now) + minutes * 60
        updated = self.storage.extend_rental(rental_id, new_ends)
        login = rental.get("account_login") or ""
        self.log.info(f"Аренда по заказу №{rental.get('order_id')} продлена на {minutes} мин. "
                      f"до {format_ts(new_ends)}")
        self._notify(f"Аренда по заказу №{rental.get('order_id')} продлена до {format_ts(new_ends)} "
                     f"(аккаунт {login}).")
        current_acc = acc if acc is not None else self._acc
        if notify_buyer and current_acc is not None and rental.get("chat_id"):
            text = format_delivery(
                self.settings.get("rental_extended_text"), str(login), "", "",
                buyer=rental.get("buyer") or "", rent_until=format_ts(new_ends),
                rent_duration=format_duration_minutes(minutes),
                order_id=rental.get("order_id") or "", lot_key=rental.get("lot_key") or "",
            )
            if text:
                self._send_message_to_chat(current_acc, rental.get("chat_id"), text)
        return updated

    def finish_rental(self, rental_id, status=RENTAL_RETURNED, start_check=True, acc=None):
        rental = self.storage.get_rental(rental_id)
        if not rental:
            return None
        if rental.get("status") != RENTAL_ACTIVE:
            return rental
        now = time.time()
        updated = self.storage.set_rental_status(rental_id, status, ended_at=now)
        account_id = rental.get("account_id")
        if account_id:
            account = self.storage.get_account(account_id)
            if account and account.get("status") in (STATUS_RENTED, STATUS_RESERVED):
                if status == RENTAL_REFUNDED:
                    self.storage.set_status(account_id, STATUS_REFUNDED)
                else:
                    self.storage.set_status(account_id, STATUS_CHECK)
            if start_check and status == RENTAL_RETURNED:
                self._start_account_check(
                    account_id,
                    change_password=bool(self.settings.get("rental_auto_change_password")),
                    reason="rental_end",
                )
        self.log.info(f"Аренда по заказу №{rental.get('order_id')} завершена ({status})")
        self._notify(f"Аренда по заказу №{rental.get('order_id')} завершена ({status}).")
        return updated

    # ---------- Автоответы и отзывы ----------
    def _scenario_reply_for_message(self, low_text: str) -> str:
        if any(k in low_text for k in ("не приходит код", "нет кода", "код не приходит",
                                       "не приходит steam", "не приходит guard")):
            return ("Проверьте, что запрашиваете новый код Steam Guard и вводите его до истечения "
                    "30 секунд. Если код не приходит, напишите продавцу — поможем.")
        if any(k in low_text for k in ("продлить", "продление", "продлевается")):
            return ("Чтобы продлить аренду, оплатите продление на нужный срок. Если оплата уже "
                    "прошла — напишите нам, проверим.")
        if any(k in low_text for k in REFUND_KEYWORDS):
            return "Запрос на возврат передан продавцу — ожидайте ответа."
        if any(k in low_text for k in PROBLEM_KEYWORDS):
            return ("Если аккаунт не работает, напишите «не заходит» — продавец проверит аккаунт "
                    "и по возможности заменит его.")
        return ""

    def _reply_text_for_message(self, text: str) -> str:
        low_text = (text or "").lower()
        for keywords, reply in parse_auto_reply_rules(self.settings.get("auto_reply_rules") or ""):
            if any(keyword in low_text for keyword in keywords):
                return reply
        if bool(self.settings.get("auto_reply_scenarios")):
            scenario = self._scenario_reply_for_message(low_text)
            if scenario:
                return scenario
        return (self.settings.get("auto_reply_text") or "").strip()

    def _review_rating_matches(self, stars, mode) -> bool:
        normalized = str(mode or "all").strip().lower()
        if normalized in ("all", "все", "любые", "any"):
            return True
        threshold = int(self._safe_float("review_positive_min_stars", 4, 1, 5))
        if normalized in ("positive", "положительные"):
            return stars is not None and int(stars) >= threshold
        return True

    def _review_bonus_rule_for_rental(self, rental) -> dict:
        """Возвращает правило бонуса для лота аренды: минуты, режим оценки и источник."""
        lot_key = str(rental.get("lot_key") or "").strip()
        global_mode = str(self.settings.get("review_bonus_rating_mode") or "positive")
        rules = parse_review_bonus_rules(self.settings.get("review_bonus_rules") or "")
        rule = rules.get(lot_key.lower())
        if rule:
            return {
                "minutes": max(1, int(rule["minutes"])),
                "mode": rule.get("mode") or global_mode,
                "source": "lot",
                "lot_key": lot_key,
            }
        minutes = int(self._safe_float("review_bonus_minutes", 60, 1, 100000))
        return {
            "minutes": max(1, minutes),
            "mode": global_mode,
            "source": "global",
            "lot_key": lot_key,
        }

    def _handle_review_message(self, acc, msg):
        text = str(_get(msg, "text", default="") or "")
        chat_id = _get(msg, "chat_id", "chat")
        order_id = ""
        match = re.search(r"#\s*([A-Za-z0-9_-]+)", text)
        if match:
            order_id = match.group(1)
        if not order_id and chat_id is not None:
            rental = self.storage.latest_rental_by_chat(chat_id)
            if rental:
                order_id = rental.get("order_id") or ""
        if not order_id:
            self.log.warn(f"Отзыв: не удалось определить номер заказа из сообщения: {text[:120]}")
            return
        order_id = str(order_id).strip().lstrip("#")
        stars = None
        review_text = text
        review_reply = None
        try:
            if acc is not None and hasattr(acc, "get_order"):
                order_obj = acc.get_order(order_id)
                review = _get(order_obj, "review") if order_obj is not None else None
                if review is not None:
                    stars_value = _get(review, "stars")
                    try:
                        stars = int(stars_value) if stars_value is not None else None
                    except (TypeError, ValueError):
                        stars = None
                    review_text = str(_get(review, "text", default="") or "")
                    review_reply = _get(review, "reply")
        except Exception as exc:  # noqa: BLE001
            self.log.warn(f"Отзыв по заказу №{order_id}: не удалось получить данные заказа: {exc}")
        if stars is None:
            match = re.search(r"(\d)\s*(?:из\s*5|звезд|★)", text, re.IGNORECASE)
            if match:
                try:
                    stars = int(match.group(1))
                except ValueError:
                    stars = None
        now = time.time()
        review_log = self.storage.get_review_log(order_id) or {}
        order_record = self.storage.get_order(order_id)
        rental = self.storage.get_rental_by_order(order_id)
        order_kind = str((order_record or {}).get("order_kind") or "").strip().lower()
        is_rental = bool(rental) or order_kind == "rent"
        order_description = str((order_record or {}).get("description") or "").strip()
        buyer_name = ""
        if order_record:
            buyer_name = str(order_record.get("buyer") or "")
        if not buyer_name and rental:
            buyer_name = str(rental.get("buyer") or "")
        if not buyer_name:
            author = str(_get(msg, "author", default="") or "")
            if author.lower() not in ("funpay", "поддержка", "support"):
                buyer_name = author
        lot_key = ""
        if rental:
            lot_key = str(rental.get("lot_key") or "")
        elif order_record:
            lot_key = str(order_record.get("lot_key") or "")
        try:
            rent_duration_minutes = int(rental.get("duration_minutes") or 0) if rental else 0
        except (TypeError, ValueError):
            rent_duration_minutes = 0
        plan = None
        if is_rental:
            if order_description:
                plan = self._find_rental_plan(order_description, lot_key)
            if plan is None and lot_key:
                plan = parse_rental_plans(
                    self.settings.get("rental_plans") or "").get(lot_key.strip().lower())
            if rent_duration_minutes <= 0 and plan:
                rent_duration_minutes = int(plan.get("minutes") or 0)
        rent_duration_text = (format_duration_minutes(rent_duration_minutes)
                              if rent_duration_minutes else "")
        rent_label = ""
        if is_rental and plan:
            raw_label = str(plan.get("label") or "").strip()
            raw_duration = str(plan.get("duration_text") or "").strip()
            if raw_label and raw_label.casefold() != raw_duration.casefold():
                rent_label = raw_label
        if is_rental and not rent_label:
            rent_label = rent_duration_text or (str(plan.get("duration_text") or "") if plan else "")
        order_kind_text = "аренда" if is_rental else "покупка"
        thanks_text = "Спасибо за аренду" if is_rental else "Спасибо за покупку"
        self.log.info(f"Отзыв по заказу №{order_id}"
                      f" (оценка: {stars if stars is not None else 'неизвестно'}"
                      f"{', лот ' + lot_key if lot_key else ''}"
                      f", тип: {order_kind_text})")

        placeholders = {
            "buyer": buyer_name,
            "stars": stars if stars is not None else "",
            "order_id": order_id,
            "review": review_text,
            "review_text": review_text,
            "lot_key": lot_key,
            "order_kind": order_kind_text,
            "purchase_type": order_kind_text,
            "thanks": thanks_text,
            "rent_label": rent_label,
            "rental_label": rent_label,
            "rent_duration": rent_duration_text,
            "rent_duration_text": rent_duration_text,
            "rent_until": format_ts(rental.get("ends_at")) if rental else "",
            "order_description": order_description,
            "lot_title": order_description,
            "bonus_minutes": "",
            "bonus_duration": "",
            "bonus_until": "",
        }

        bonus_enabled = bool(self.settings.get("review_bonus_enabled"))
        bonus_rule = None
        bonus_eligible = False
        bonus_new_ends = None
        bonus_minutes = 0
        bonus_already_given = bool(review_log.get("bonus_given_at"))
        if bonus_enabled and rental and rental.get("status") == RENTAL_ACTIVE:
            bonus_rule = self._review_bonus_rule_for_rental(rental)
            bonus_minutes = int(bonus_rule["minutes"])
            if self._review_rating_matches(stars, bonus_rule["mode"]) and not bonus_already_given:
                bonus_eligible = True
                bonus_new_ends = max(float(rental["ends_at"]), now) + bonus_minutes * 60
                placeholders.update({
                    "bonus_minutes": bonus_minutes,
                    "bonus_duration": format_duration_minutes(bonus_minutes),
                    "rent_until": format_ts(bonus_new_ends),
                    "bonus_until": format_ts(bonus_new_ends),
                })

        # Автоответ на отзыв (в ответе можно указать лот и срок продления)
        if bool(self.settings.get("review_reply_enabled")):
            mode = self.settings.get("review_reply_rating_mode")
            if self._review_rating_matches(stars, mode):
                if review_reply:
                    self.log.info(f"Отзыв по заказу №{order_id}: ответ продавца уже есть — пропускаю")
                elif review_log.get("replied_at"):
                    pass
                else:
                    if is_rental:
                        template = (self.settings.get("review_reply_rental_text")
                                    or self.settings.get("review_reply_text") or "")
                    else:
                        template = self.settings.get("review_reply_text") or ""
                    reply_text = format_delivery(template, "", "", "", **placeholders).strip()
                    if reply_text and bonus_eligible:
                        if not any(token in template for token in
                                   ("{bonus_minutes}", "{bonus_duration}", "{bonus_until}", "{rent_until}")):
                            reply_text += (f" Аренда продлена на {format_duration_minutes(bonus_minutes)} "
                                           f"до {format_ts(bonus_new_ends)}.")
                    if reply_text:
                        try:
                            if acc is None or not hasattr(acc, "send_review"):
                                raise AttributeError("FunPayAPI не поддерживает ответ на отзыв")
                            acc.send_review(order_id, reply_text)
                            self.storage.record_review_reply(order_id, stars, review_text, now)
                            self.log.info(f"Отзыв по заказу №{order_id}: автоответ отправлен")
                            self._notify(f"Отзыв по заказу №{order_id}"
                                         f" ({stars if stars is not None else 'без оценки'}): "
                                         "отправлен автоответ.")
                        except Exception as exc:  # noqa: BLE001
                            self.log.error(f"Не удалось ответить на отзыв по заказу №{order_id}: {exc}")

        # Бонус к аренде за отзыв: по лоту или общий
        if bonus_enabled:
            if not rental:
                pass
            elif rental.get("status") != RENTAL_ACTIVE:
                self.log.info(f"Отзыв по заказу №{order_id}: аренда уже завершена — бонус не начислен")
            elif bonus_already_given:
                pass
            else:
                if bonus_rule is None:
                    bonus_rule = self._review_bonus_rule_for_rental(rental)
                if not self._review_rating_matches(stars, bonus_rule["mode"]):
                    self.log.info(
                        f"Отзыв по заказу №{order_id}: оценка не подходит под условие бонуса "
                        f"для лота {bonus_rule['lot_key']} ({bonus_rule['mode']})"
                    )
                else:
                    bonus_minutes = int(bonus_rule["minutes"])
                    new_ends = max(float(rental["ends_at"]), now) + bonus_minutes * 60
                    self.storage.extend_rental(rental["id"], new_ends)
                    self.storage.record_review_bonus(order_id, stars, review_text, now)
                    login = rental.get("account_login") or ""
                    duration_text = format_duration_minutes(bonus_minutes)
                    source_text = "по лоту" if bonus_rule.get("source") == "lot" else "общий"
                    self.log.info(
                        f"Отзыв по заказу №{order_id} (лот {rental.get('lot_key')}): аренда продлена "
                        f"на {duration_text} до {format_ts(new_ends)} (бонус {source_text})"
                    )
                    self._notify(
                        f"Отзыв по заказу №{order_id}: аренда аккаунта {login} (лот {rental.get('lot_key')}) "
                        f"продлена на {duration_text} до {format_ts(new_ends)}."
                    )
                    bonus_placeholders = dict(placeholders)
                    bonus_placeholders.update({
                        "buyer": rental.get("buyer") or buyer_name,
                        "bonus_minutes": bonus_minutes,
                        "bonus_duration": duration_text,
                        "rent_until": format_ts(new_ends),
                        "bonus_until": format_ts(new_ends),
                        "lot_key": rental.get("lot_key") or lot_key,
                        "rent_duration": (format_duration_minutes(rental.get("duration_minutes"))
                                          if rental.get("duration_minutes") else ""),
                    })
                    bonus_template = self.settings.get("review_bonus_text") or ""
                    bonus_text = format_delivery(
                        bonus_template, str(login), "", "", **bonus_placeholders,
                    )
                    if bonus_text:
                        target_chat = rental.get("chat_id") or chat_id
                        self._send_message_to_chat(acc, target_chat, bonus_text)

    def _handle_new_message(self, acc, msg, now=None):
        if msg is None:
            return
        now = time.time() if now is None else now
        if bool(_get(msg, "by_bot", default=False)):
            return
        author = _get(msg, "author", default="")
        own_name = _get(acc, "username", "nickname", default="")
        chat_id = _get(msg, "chat_id", "chat")
        if chat_id is None:
            chat_id = _get(msg, "id")
        chat_key = str(chat_id)

        is_own = bool(author and own_name and str(author).lower() == str(own_name).lower())
        if is_own:
            self._cancel_pending_reply(chat_key)
            try:
                self.storage.mark_auto_reply(chat_key, now)
            except Exception:  # noqa: BLE001
                pass
            return

        msg_type = _get(msg, "type")
        type_name = _enum_name(msg_type).upper() if msg_type is not None else "NON_SYSTEM"
        if msg_type is not None and type_name != "NON_SYSTEM":
            if type_name in ("NEW_FEEDBACK", "FEEDBACK_CHANGED"):
                self._handle_review_message(acc, msg)
            elif "REFUND" in type_name:
                text = str(_get(msg, "text", default="") or "")
                match = re.search(r"#\s*([A-Za-z0-9_-]+)", text)
                if match:
                    self._handle_refund(match.group(1))
            return

        text = str(_get(msg, "text", default="") or "")
        if self._handle_buyer_issue(acc, msg, chat_id, author, text, now):
            return
        if not bool(self.settings.get("auto_reply")):
            return
        if chat_key in self._replied_chats:
            return

        cooldown = self._safe_float("auto_reply_cooldown_minutes", 60, 0, 100000)
        last_reply = 0.0
        try:
            last_reply = self.storage.last_auto_reply_at(chat_key)
        except Exception:  # noqa: BLE001
            last_reply = 0.0
        if cooldown > 0 and last_reply and (now - last_reply) < cooldown * 60:
            return

        reply = self._reply_text_for_message(str(_get(msg, "text", default="") or ""))
        if not reply:
            return

        if bool(self.settings.get("work_hours_enabled")):
            moment = datetime.fromtimestamp(now)
            if not is_working_time(
                moment,
                str(self.settings.get("work_hours_start") or "09:00"),
                str(self.settings.get("work_hours_end") or "23:00"),
            ):
                night_reply = (self.settings.get("night_reply_text") or "").strip()
                if not night_reply:
                    return
                reply = night_reply

        delay = self._safe_float("auto_reply_delay", 0, 0, 300)
        if delay > 0:
            if not any(p["chat_key"] == chat_key for p in self._pending_replies):
                self._pending_replies.append({
                    "chat_key": chat_key, "chat_id": chat_id, "due": now + delay,
                    "text": reply, "author": author,
                })
                self.log.info(f"Автоответ запланирован через {int(delay)} с (чат {chat_id})")
            return

        self._send_auto_reply(acc, chat_id, chat_key, reply, author, now)

    def _send_auto_reply(self, acc, chat_id, chat_key, text, author, now) -> bool:
        try:
            acc.send_message(chat_id, text)
            self._replied_chats.add(chat_key)
            self.storage.mark_auto_reply(chat_key, now)
            self.log.info(f"Автоответ отправлен в чат {chat_id} (автор: {author or 'неизвестен'})")
            return True
        except Exception as exc:  # noqa: BLE001
            self.log.error(f"Ошибка отправки автоответа: {exc}")
            return False

    def _cancel_pending_reply(self, chat_key: str):
        if self._pending_replies:
            self._pending_replies = [p for p in self._pending_replies if p["chat_key"] != chat_key]

    def _process_pending_replies(self, acc, now=None):
        if not self._pending_replies or acc is None:
            return
        now = time.time() if now is None else now
        ready = [p for p in self._pending_replies if p["due"] <= now]
        if not ready:
            return
        self._pending_replies = [p for p in self._pending_replies if p["due"] > now]
        for item in ready:
            self._send_auto_reply(acc, item["chat_id"], item["chat_key"], item["text"],
                                  item.get("author", ""), now)

    # ---------- Сообщение после выдачи ----------
    def _process_followups(self, acc, now=None):
        if acc is None:
            return
        now = time.time() if now is None else now
        due = self.storage.pending_followups(now)
        if not due:
            return
        template = (self.settings.get("post_delivery_text") or "").strip()
        for order in due:
            order_id = order["order_id"]
            if not template:
                self.storage.mark_followup_sent(order_id)
                continue
            if now < self._followup_retry_at.get(order_id, 0.0):
                continue
            chat_id = order.get("chat_id")
            if not chat_id:
                self.storage.mark_followup_sent(order_id)
                continue
            text = (template
                    .replace("{login}", order.get("account_login") or "")
                    .replace("{password}", "")
                    .replace("{steam_guard}", "")
                    .replace("{buyer}", order.get("buyer") or "")
                    .replace("{order_id}", str(order_id))
                    .replace("{lot_key}", order.get("lot_key") or ""))
            if self._send_message_to_chat(acc, chat_id, text):
                self.storage.mark_followup_sent(order_id)
                self.log.info(f"Сообщение после выдачи отправлено по заказу №{order_id} (чат {chat_id})")
            else:
                self._followup_retry_at[order_id] = now + 300

    # ---------- Проверка аккаунтов ----------
    def _process_account_checks(self, now=None, force_scan: bool = False):
        now = time.time() if now is None else now
        if not bool(self.settings.get("account_check_enabled")):
            return
        interval_hours = self._safe_float("account_check_interval_hours", 3, 0.01, 10000)
        interval_sec = interval_hours * 3600
        if not force_scan:
            if self._last_account_check_scan and (now - self._last_account_check_scan) < 30.0:
                return
            self._last_account_check_scan = now
            if self._account_check_started_at and (now - self._account_check_started_at) < interval_sec:
                return
        else:
            self._last_account_check_scan = now
        started = 0
        for account in self.storage.list_accounts_summary():
            if account.get("status") != STATUS_FREE:
                continue
            account_id = account["id"]
            last = account.get("last_check_at")
            if last is not None and (now - float(last)) < interval_sec:
                continue
            with self._checks_lock:
                if account_id in self._checks_in_progress:
                    continue
            self._start_account_check(account_id, change_password=False, reason="periodic")
            started += 1
            if not force_scan and started >= 3:
                break

    def _start_account_check(self, account_id, change_password=False, reason="manual", on_done=None):
        with self._checks_lock:
            if account_id in self._checks_in_progress:
                return False
            self._checks_in_progress.add(account_id)

        def finish(result):
            with self._checks_lock:
                self._checks_in_progress.discard(account_id)
            if on_done is not None:
                try:
                    on_done(result)
                except Exception as exc:  # noqa: BLE001
                    self.log.error(f"Обработчик проверки аккаунта №{account_id}: {exc}")

        if not self._check_async:
            try:
                with self._check_semaphore:
                    result = self.verify_account(account_id, change_password=change_password, reason=reason)
            except Exception as exc:  # noqa: BLE001
                self.log.error(f"Проверка аккаунта №{account_id}: {exc}")
                result = {"ok": False, "message": f"Ошибка проверки: {exc}", "retryable": True}
            finally:
                finish(result if "result" in locals() else {"ok": False, "message": "Ошибка проверки"})
            return True

        def worker():
            try:
                with self._check_semaphore:
                    result = self.verify_account(account_id, change_password=change_password, reason=reason)
            except Exception as exc:  # noqa: BLE001
                self.log.error(f"Проверка аккаунта №{account_id}: {exc}")
                result = {"ok": False, "message": f"Ошибка проверки: {exc}", "retryable": True}
            finish(result)

        threading.Thread(target=worker, name=f"AccountCheck{account_id}", daemon=True).start()
        return True

    def request_account_check(self, account_id, change_password=False, reason="manual", on_done=None):
        return self._start_account_check(account_id, change_password=change_password,
                                         reason=reason, on_done=on_done)

    def verify_account(self, account_id, change_password=False, reason="manual"):
        account = self.storage.get_account(account_id)
        if not account:
            return {"ok": False, "message": "Аккаунт не найден", "retryable": False,
                    "steam_guard": False, "new_password": None, "password_changed": False}
        active_rental = self.storage.active_rental_for_account(account_id)
        if active_rental:
            message = f"Аккаунт «{account.get('login') or account_id}» в аренде — проверка отложена"
            self.log.warn(message)
            return {"ok": False, "message": message, "retryable": True,
                    "steam_guard": bool(account.get("steam_guard")),
                    "new_password": None, "password_changed": False}
        try:
            result = self.account_checker.check_account(account, change_password=bool(change_password))
        except Exception as exc:  # noqa: BLE001
            result = {"ok": False, "message": f"Ошибка проверки: {exc}", "retryable": True,
                      "steam_guard": bool(account.get("steam_guard")),
                      "new_password": None, "password_changed": False}
        if not isinstance(result, dict):
            result = {"ok": bool(result), "message": "Проверка выполнена", "retryable": False,
                      "steam_guard": bool(account.get("steam_guard")),
                      "new_password": None, "password_changed": False}
        new_password = result.get("new_password")
        if new_password:
            self.storage.update_account(account_id, password=str(new_password))
        now = time.time()
        ok = bool(result.get("ok"))
        message = str(result.get("message") or ("Проверка пройдена" if ok else "Ошибка проверки"))
        self.storage.set_check_result(account_id, ok, message, now)
        fresh = self.storage.get_account(account_id) or account
        status = fresh.get("status")
        login = fresh.get("login") or account.get("login") or ""

        if ok:
            password_changed = bool(result.get("password_changed"))
            new_status = status
            if status in (STATUS_CHECK, STATUS_PROBLEM):
                if change_password and not password_changed:
                    new_status = STATUS_CHECK
                    self.storage.set_status(account_id, new_status)
                elif status == STATUS_CHECK and not password_changed:
                    new_status = STATUS_CHECK
                else:
                    new_status = STATUS_FREE
                    self.storage.set_status(account_id, new_status)
            if reason == "periodic" and new_status == status and not password_changed:
                self.log.info(f"Проверка аккаунта «{login}»: {message}")
            else:
                self.log.info(f"Проверка аккаунта «{login}» ({reason}): {message}")
            if password_changed:
                self.log.warn(f"Аккаунт «{login}»: пароль изменён, новый пароль сохранён в карточке аккаунта")
                self._notify(f"Аккаунт «{login}»: пароль изменён и сохранён в карточке. {message}")
            if reason == "rental_end":
                final_account = self.storage.get_account(account_id) or fresh
                final_status = final_account.get("status")
                self._notify(f"Аренда завершена: аккаунт «{login}» — {message}. "
                             f"Статус: {final_status}.")
            result["message"] = message
            result["status"] = (self.storage.get_account(account_id) or fresh).get("status")
            return result

        retryable = bool(result.get("retryable"))
        if retryable:
            self.log.warn(f"Проверка аккаунта «{login}» ({reason}): временная ошибка — {message}")
            if reason == "rental_end":
                self._notify(f"Аккаунт «{login}» после аренды не проверен (временная ошибка): {message}. "
                             "Нажмите «Проверить сейчас» в карточке аккаунта.")
            result["message"] = message
            result["status"] = status
            return result
        if status not in (STATUS_SOLD, STATUS_REFUNDED, STATUS_RENTED):
            self.storage.set_status(account_id, STATUS_PROBLEM)
        self.log.error(f"Проверка аккаунта «{login}» ({reason}): ошибка — {message}. "
                       "Автопроверка аккаунта остановлена до вашего вмешательства.")
        self._notify(f"Проверка аккаунта «{login}»: ошибка — {message}. Аккаунт переведён в "
                     f"«{STATUS_PROBLEM}», автопроверка остановлена до вашего вмешательства.")
        result["message"] = message
        result["status"] = (self.storage.get_account(account_id) or fresh).get("status")
        return result

    # ---------- Автоимпорт из папки ----------
    def _resolve_import_dir(self) -> str:
        folder = (self.settings.get("auto_import_dir") or "").strip()
        base = os.path.dirname(os.path.abspath(self.settings.path))
        if not folder:
            return os.path.join(base, "import")
        if os.path.isabs(folder):
            return folder
        return os.path.join(base, folder)

    @staticmethod
    def _move_import_file(path: str, dest_dir: str, name: str):
        os.makedirs(dest_dir, exist_ok=True)
        dest = os.path.join(dest_dir, name)
        if os.path.exists(dest):
            stem, ext = os.path.splitext(name)
            dest = os.path.join(dest_dir, f"{stem}_{time.strftime('%Y%m%d-%H%M%S')}{ext}")
        os.replace(path, dest)

    def _auto_import_step(self, now=None, force: bool = False):
        now = time.time() if now is None else now
        if not force and self._last_import_check and (now - self._last_import_check) < 5.0:
            return
        self._last_import_check = now
        if not bool(self.settings.get("auto_import_enabled")):
            return
        folder = self._resolve_import_dir()
        try:
            os.makedirs(folder, exist_ok=True)
            names = sorted(os.listdir(folder))
        except Exception as exc:  # noqa: BLE001
            self.log.error(f"Автоимпорт: не удалось открыть папку {folder}: {exc}")
            return
        processed_dir = os.path.join(folder, "processed")
        error_dir = os.path.join(folder, "error")
        for name in names:
            path = os.path.join(folder, name)
            if not os.path.isfile(path) or name.startswith(".") or name.startswith("~$"):
                continue
            ext = os.path.splitext(name)[1].lower()
            if ext not in (".txt", ".csv", ".xlsx"):
                continue
            try:
                lot_key = ""
                if ext == ".txt":
                    text = read_text_file(path)
                    records = parse_text_records(text)
                    lot_key = os.path.splitext(name)[0].strip()
                elif ext == ".csv":
                    text = read_text_file(path)
                    records, lot_key = parse_csv_records_with_lot_cost(text)
                    lot_key = (lot_key or os.path.splitext(name)[0]).strip()
                else:
                    records, lot_key = parse_xlsx_records(path, include_cost=True)
                    lot_key = (lot_key or os.path.splitext(name)[0]).strip()
                if not lot_key:
                    raise ValueError("не указан ключ лота (имя файла или столбец lot_key)")
                if not records:
                    raise ValueError("не найдено ни одной корректной строки")
                added, skipped = self.storage.add_many_unique(lot_key, records)
                self.log.info(
                    f"Автоимпорт: {name} — добавлено {added}, пропущено дублей {skipped} (лот {lot_key})"
                )
                self._notify(f"Автоимпорт: {name} — добавлено {added}, пропущено дублей {skipped} (лот {lot_key})")
                self._move_import_file(path, processed_dir, name)
                self._stock_alerts.pop(lot_key, None)
            except Exception as exc:  # noqa: BLE001
                self.log.error(f"Автоимпорт: ошибка в файле {name}: {exc}")
                try:
                    self._move_import_file(path, error_dir, name)
                except Exception as move_exc:  # noqa: BLE001
                    self.log.error(f"Автоимпорт: не удалось переместить {name}: {move_exc}")

    # ---------- Автоподнятие лотов ----------
    def _try_raise(self, acc):
        if not bool(self.settings.get("auto_raise")) or acc is None:
            return
        now = time.time()
        if self._next_raise_at and now < self._next_raise_at:
            return
        delay_seconds = compute_raise_delay(
            self.settings.get("raise_interval_minutes") or 60,
            self.settings.get("raise_jitter_seconds") or 0,
        )
        self._last_raise = now
        ok = self.raise_all_lots(acc)
        if ok:
            self._next_raise_at = now + delay_seconds
            self._raise_retry_count = 0
        else:
            self._raise_retry_count += 1
            if self._raise_retry_count <= 3:
                self._next_raise_at = now + min(60.0, max(5.0, delay_seconds))
            else:
                self._next_raise_at = now + delay_seconds
                self._raise_retry_count = 0

    def raise_all_lots(self, acc) -> bool:
        if acc is None:
            return False
        try:
            categories = getattr(acc, "categories", None) or {}
            items = []
            if isinstance(categories, dict):
                for key, cat in categories.items():
                    items.append((key, cat))
            elif isinstance(categories, (list, tuple)):
                for cat in categories:
                    items.append((None, cat))
            filter_tokens = [
                token.strip().lower()
                for token in str(self.settings.get("raise_categories") or "").split(",")
                if token.strip()
            ]
            category_ids = []
            for key, cat in items:
                cat_id = _get(cat, "id", default=key)
                try:
                    cat_id_int = int(cat_id)
                except (TypeError, ValueError):
                    continue
                if filter_tokens:
                    name = str(_get(cat, "name", "title", default="") or "").lower()
                    matched = False
                    for token in filter_tokens:
                        if token == str(cat_id_int).lower() or token == str(cat_id).lower():
                            matched = True
                            break
                        if name and (token in name or name in token):
                            matched = True
                            break
                    if not matched:
                        continue
                category_ids.append(cat_id_int)
            if not category_ids:
                if filter_tokens:
                    self.log.warn("Автоподнятие: категории из настройки не найдены")
                    return False
                if hasattr(acc, "raise_lot"):
                    acc.raise_lot()
                    self.log.info("Лоты подняты (raise_lot)")
                    return True
                self.log.warn("Автоподнятие: не найдено категорий лотов для поднятия")
                return False
            raised = 0
            for cat_id in category_ids:
                try:
                    acc.raise_lots(cat_id)
                    raised += 1
                except Exception as exc:  # noqa: BLE001
                    self.log.error(f"Автоподнятие: ошибка для категории {cat_id}: {exc}")
                    wait_time = getattr(exc, "wait_time", None)
                    if wait_time:
                        try:
                            self._next_raise_at = max(
                                self._next_raise_at or 0.0, time.time() + float(wait_time) + 5.0)
                        except (TypeError, ValueError):
                            pass
            if raised:
                self.log.info(f"Лоты подняты (категорий: {raised})")
            return raised > 0
        except Exception as exc:  # noqa: BLE001
            self.log.error(f"Автоподнятие: ошибка: {exc}")
            return False

    # ---------- Автопереключение лотов ----------
    def _sync_lots(self, acc, now=None, force: bool = False):
        now = time.time() if now is None else now
        if not force and self._last_lot_sync and (now - self._last_lot_sync) < 30.0:
            return
        self._last_lot_sync = now
        if not bool(self.settings.get("auto_toggle_lots")) or acc is None:
            return
        if not (hasattr(acc, "get_lot_fields") and hasattr(acc, "save_lot")):
            return
        hidden = [str(x) for x in (self.settings.get("hidden_lots") or [])]
        hidden_changed = False
        for lot in self.storage.stock_counts():
            lot_key = str(lot["lot_key"]).strip()
            if not lot_key.isdigit():
                continue
            lot_id = int(lot_key)
            free = lot["free"]
            try:
                fields = acc.get_lot_fields(lot_id)
                active = bool(getattr(fields, "active", False))
                if free <= 0 and active:
                    fields.active = False
                    acc.save_lot(fields)
                    if lot_key not in hidden:
                        hidden.append(lot_key)
                        hidden_changed = True
                    message = f"Автопереключатель лотов: лот {lot_id} скрыт (свободных аккаунтов 0)"
                    self.log.info(message)
                    self._notify(message)
                elif free > 0 and not active and lot_key in hidden:
                    fields.active = True
                    acc.save_lot(fields)
                    hidden.remove(lot_key)
                    hidden_changed = True
                    message = f"Автопереключатель лотов: лот {lot_id} включён (свободных аккаунтов {free})"
                    self.log.info(message)
                    self._notify(message)
            except Exception as exc:  # noqa: BLE001
                self.log.error(f"Автопереключатель лотов: ошибка для лота {lot_key}: {exc}")
        if hidden_changed:
            try:
                self.settings.set("hidden_lots", hidden)
            except Exception:  # noqa: BLE001
                pass

    # ---------- Telegram и сводка ----------
    def _handle_telegram_command(self, text: str) -> str:
        stripped = (text or "").strip()
        cmd = stripped.split()[0].lower() if stripped else ""
        if cmd in ("/start", "/help"):
            return ("Команды: /menu — кнопки пульта, /status — состояние движка, /stock — остатки склада, "
                    "/sales — продажи и аренда, /orders — последние заказы, /profit — прибыль, "
                    "/rentals — активные аренды, /calendar — календарь аренд на 24 часа, "
                    "/extend <ID аренды> <минуты> — продлить, /finish <ID аренды> — завершить, "
                    "/replace <номер заказа> — заменить аккаунт, /buyer <имя> — история покупателя, "
                    "/pause — остановить движок, /resume — запустить.")
        if cmd == "/status":
            counts = self.storage.stock_counts()
            total_free = sum(c["free"] for c in counts)
            active_rents = len(self.storage.active_rentals())
            state = "работает" if self.running else "остановлен"
            return (f"FunPay {APP_VERSION}: движок {state}. "
                    f"Лотов: {len(counts)}, свободных аккаунтов: {total_free}. "
                    f"Активных аренд: {active_rents}.")
        if cmd == "/stock":
            counts = self.storage.stock_counts()
            if not counts:
                return "Склад пуст."
            lines = [f"Остатки (лотов: {len(counts)}):"]
            for c in counts:
                line = (f"{c['lot_key']}: свободно {c['free']}, резерв {c['reserved']}, "
                        f"продано {c['sold']}, возврат {c['refunded']}")
                extras = []
                if c.get("rented"):
                    extras.append(f"арендовано {c['rented']}")
                if c.get("check"):
                    extras.append(f"ожидают проверки {c['check']}")
                if c.get("problem"):
                    extras.append(f"требуют внимания {c['problem']}")
                if extras:
                    line += ", " + ", ".join(extras)
                lines.append(line)
            return "\n".join(lines)
        if cmd == "/sales":
            st = self.storage.stats()
            lines = [
                f"Сегодня: продаж {st['today_sales_count']}, сумма {st['today_sales_revenue']:g}; "
                f"аренд {st['today_rent_count']}, сумма {st['today_rent_revenue']:g}.",
                f"Всего: продаж {st['total_sales_count']}, сумма {st['total_sales_revenue']:g}; "
                f"аренд {st['total_rent_count']}, сумма {st['total_rent_revenue']:g}.",
            ]
            if st["by_lot"]:
                top = st["by_lot"][:5]
                lines.append("По лотам: " + "; ".join(
                    f"{x['lot_key']} — {x['count']} ({x['revenue']:g})" for x in top))
            return "\n".join(lines)
        if cmd == "/rentals":
            rentals = self.storage.active_rentals()
            if not rentals:
                return "Активных аренд нет."
            now = time.time()
            lines = [f"Активные аренды ({len(rentals)}):"]
            for r in rentals:
                try:
                    left_min = max(0, int((float(r["ends_at"]) - now) // 60))
                except (TypeError, ValueError):
                    left_min = 0
                lines.append(
                    f"ID {r['id']} · №{r['order_id']}: {r.get('account_login') or '—'}, лот {r.get('lot_key')}, "
                    f"покупатель {r.get('buyer') or '—'}, до {format_ts(r.get('ends_at'))} "
                    f"(осталось ~{left_min} мин.)"
                )
            return "\n".join(lines)
        if cmd in ("/menu", "/buttons"):
            return {
                "text": "Пульт управления FunPay:",
                "buttons": [
                    [("Статус", "/status"), ("Остатки", "/stock")],
                    [("Заказы", "/orders"), ("Прибыль", "/profit")],
                    [("Аренды", "/rentals"), ("Календарь", "/calendar")],
                    [("Справка", "/help")],
                ],
            }
        if cmd == "/orders":
            orders = self.storage.list_orders(10)
            if not orders:
                return "Заказов пока нет."
            lines = ["Последние заказы:"]
            for o in orders:
                kind = "аренда" if o.get("order_kind") == "rent" else "продажа"
                lines.append(
                    f"№{o.get('order_id')} · {kind} · покупатель {o.get('buyer') or '—'} · "
                    f"лот {o.get('lot_key') or '—'} · {float(o.get('price') or 0):g} · {o.get('status') or ''}"
                )
            return "\n".join(lines)
        if cmd == "/profit":
            st = self.storage.stats()
            return (
                f"Сегодня: выручка {st['today_revenue']:.2f}, закупка {st['today_cost']:.2f}, "
                f"прибыль {st['today_profit']:.2f}.\n"
                f"Всего: выручка {st['total_revenue']:.2f}, закупка {st['total_cost']:.2f}, "
                f"прибыль {st['total_profit']:.2f}."
            )
        if cmd == "/calendar":
            rentals = self.storage.active_rentals()
            if not rentals:
                return "Активных аренд нет."
            now = time.time()
            lines = ["Календарь аренд (ближайшие 24 часа):"]
            soon = [r for r in rentals if float(r.get("ends_at") or 0) <= now + 86400]
            if not soon:
                lines.append("В ближайшие 24 часа аренды не заканчиваются.")
            for r in soon:
                try:
                    left_min = max(0, int((float(r["ends_at"]) - now) // 60))
                except (TypeError, ValueError):
                    left_min = 0
                lines.append(
                    f"ID {r['id']} · №{r['order_id']}: {r.get('account_login') or '—'}, "
                    f"лот {r.get('lot_key')}, до {format_ts(r.get('ends_at'))} (~{left_min} мин.)"
                )
            lines.append(f"Всего активных аренд: {len(rentals)}")
            return "\n".join(lines)
        if cmd == "/buyer":
            parts = stripped.split(maxsplit=1)
            if len(parts) < 2:
                return "Использование: /buyer <имя покупателя>"
            name = parts[1].strip()
            h = self.storage.buyer_history(name)
            return (f"Покупатель {name}: заказов {h['total']}, выдано {h['delivered']}, "
                    f"возвратов {h['refunds']}, ошибок {h['errors']}.")
        if cmd == "/replace":
            parts = stripped.split(maxsplit=1)
            if len(parts) < 2:
                return "Использование: /replace <номер заказа>"
            order = self.storage.get_order(parts[1].strip())
            if not order:
                return "Заказ не найден."
            if str(order.get("order_kind") or "sale") == "rent":
                return "Для аренды замена не поддерживается — используйте /extend или /finish."
            acc = getattr(self, "_acc", None)
            if acc is None:
                return "Нет активного подключения к FunPay."
            _ok, message = self._replace_order_account(acc, order)
            return message
        if cmd == "/extend":
            parts = stripped.split()
            if len(parts) < 3:
                return "Использование: /extend <ID аренды> <минуты>"
            try:
                rental_id = int(parts[1])
                minutes = int(parts[2])
            except ValueError:
                return "ID аренды и минуты должны быть числами."
            if minutes <= 0:
                return "Минуты должны быть больше 0."
            updated = self.extend_rental(rental_id, minutes, acc=getattr(self, "_acc", None))
            if not updated:
                return "Активная аренда не найдена."
            return (f"Аренда ID {rental_id} продлена на {format_duration_minutes(minutes)} "
                    f"до {format_ts(updated.get('ends_at'))}.")
        if cmd == "/finish":
            parts = stripped.split()
            if len(parts) < 2:
                return "Использование: /finish <ID аренды>"
            try:
                rental_id = int(parts[1])
            except ValueError:
                return "ID аренды должен быть числом."
            rental = self.storage.get_rental(rental_id)
            if not rental:
                return "Аренда не найдена."
            if rental.get("status") != RENTAL_ACTIVE:
                return "Аренда уже не активна."
            self.finish_rental(rental_id, acc=getattr(self, "_acc", None))
            return f"Аренда ID {rental_id} завершена досрочно."
        if cmd in ("/pause", "/stop"):
            if not self.running:
                return "Движок уже остановлен."
            self.stop()
            return "Движок останавливается."
        if cmd == "/resume":
            if self.running:
                return "Движок уже работает."
            self.start()
            return "Движок запускается."
        return ("Неизвестная команда. Доступны: /menu, /status, /stock, /sales, /orders, "
                "/profit, /rentals, /calendar, /extend, /finish, /replace, /buyer, "
                "/pause, /resume, /help")

    def _poll_telegram(self, acc, now=None):
        now = time.time() if now is None else now
        if self._last_telegram_poll and (now - self._last_telegram_poll) < 3.0:
            return
        self._last_telegram_poll = now
        if self.notifier is None or not hasattr(self.notifier, "poll_commands"):
            return
        enabled = getattr(self.notifier, "enabled", None)
        if callable(enabled) and enabled():
            self.notifier.poll_commands(self._handle_telegram_command)

    def _maybe_daily_summary(self, now=None, force: bool = False):
        now = time.time() if now is None else now
        if not force and self._last_daily_check and (now - self._last_daily_check) < 60.0:
            return
        self._last_daily_check = now
        if not bool(self.settings.get("daily_summary_enabled")):
            return
        moment = datetime.fromtimestamp(now)
        try:
            hour = int(float(self.settings.get("daily_summary_hour")))
        except (TypeError, ValueError):
            hour = 10
        hour = max(0, min(23, hour))
        if moment.hour < hour:
            return
        today = moment.strftime("%Y-%m-%d")
        if str(self.settings.get("last_summary_date") or "") == today:
            return
        stats = self.storage.stats(now)
        counts = self.storage.stock_counts()
        free_total = sum(c["free"] for c in counts)
        active_rents = len(self.storage.active_rentals())
        message = (f"Сводка за {today}: продаж сегодня {stats['today_sales_count']} на "
                   f"{stats['today_sales_revenue']:g}; аренд {stats['today_rent_count']} на "
                   f"{stats['today_rent_revenue']:g}; всего продаж {stats['total_sales_count']} на "
                   f"{stats['total_sales_revenue']:g}, аренд {stats['total_rent_count']} на "
                   f"{stats['total_rent_revenue']:g}. Свободных аккаунтов: {free_total}. "
                   f"Активных аренд: {active_rents}.")
        self.log.info(message)
        self._notify(message)
        try:
            self.settings.set("last_summary_date", today)
        except Exception:  # noqa: BLE001
            pass
