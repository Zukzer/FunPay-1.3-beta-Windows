# -*- coding: utf-8 -*-
"""Уведомления: Telegram (сообщения и команды) и Lolka (входящий вебхук)."""
import json
import queue
import threading
import time
import urllib.parse
import urllib.request

from .version import APP_VERSION

DEFAULT_API_BASE = "https://api.telegram.org"
LOLKA_MAX_TEXT = 2000


class TelegramNotifier:
    """Отправляет сообщения в Telegram и опрашивает команды владельца.

    transport можно передать в тестах: функция(chat_id, text).
    """

    def __init__(self, settings, log, transport=None, api_base: str = DEFAULT_API_BASE):
        self.settings = settings
        self.log = log
        self.transport = transport
        self.api_base = api_base.rstrip("/")
        self._offset = 0
        self._poll_lock = threading.Lock()
        self._send_queue = queue.Queue()
        self._worker_lock = threading.Lock()
        self._worker_started = False
        self._rate_lock = threading.Lock()
        self._last_send_ts = 0.0
        self._rate_interval = 0.5

    def enabled(self) -> bool:
        return bool(
            self.settings.get("telegram_enabled")
            and (self.settings.get("telegram_token") or "").strip()
            and str(self.settings.get("telegram_chat_id") or "").strip()
        )

    def send(self, text: str, sync: bool = False, reply_markup=None) -> bool:
        if not self.enabled() or not text:
            return False
        if self.transport is not None:
            try:
                self.transport(str(self.settings.get("telegram_chat_id")).strip(), str(text))
                return True
            except Exception as exc:  # noqa: BLE001
                self.log.error(f"Telegram: ошибка отправки: {exc}")
                return False
        if sync:
            return self._send_sync(str(text), reply_markup=reply_markup)
        self._ensure_worker()
        self._send_queue.put((str(text), reply_markup))
        return True

    @staticmethod
    def build_inline_keyboard(buttons):
        """Строит inline-клавиатуру из строк кнопок [(текст, callback_data), ...]."""
        rows = []
        for row in buttons or []:
            if isinstance(row, tuple) and len(row) == 2 and isinstance(row[0], str):
                row = [row]
            row_buttons = []
            for item in row or []:
                if isinstance(item, dict):
                    label = item.get("text") or item.get("label") or ""
                    data = item.get("callback_data") or item.get("data") or ""
                else:
                    try:
                        label, data = item
                    except Exception:  # noqa: BLE001
                        continue
                if str(label).strip() and str(data).strip():
                    row_buttons.append({
                        "text": str(label),
                        "callback_data": str(data)[:64],
                    })
            if row_buttons:
                rows.append(row_buttons)
        return {"inline_keyboard": rows} if rows else None

    def send_buttons(self, text: str, buttons, sync: bool = False) -> bool:
        keyboard = self.build_inline_keyboard(buttons)
        if not keyboard:
            return self.send(text, sync=sync)
        return self.send(text, sync=sync, reply_markup=keyboard)

    def _ensure_worker(self):
        with self._worker_lock:
            if self._worker_started:
                return
            self._worker_started = True
            threading.Thread(target=self._send_worker, name="TelegramQueue", daemon=True).start()

    def _send_worker(self):
        while True:
            item = self._send_queue.get()
            if isinstance(item, tuple):
                text, reply_markup = item
            else:
                text, reply_markup = item, None
            for attempt in range(4):
                if attempt:
                    time.sleep(min(20, 2 ** attempt))
                with self._rate_lock:
                    wait = self._rate_interval - (time.time() - self._last_send_ts)
                    if wait > 0:
                        time.sleep(wait)
                    self._last_send_ts = time.time()
                if self._send_sync(text, reply_markup=reply_markup):
                    break
                self.log.warn(f"Telegram: повтор отправки {attempt + 1}/4")

    def _request(self, method: str, payload: dict) -> dict:
        token = (self.settings.get("telegram_token") or "").strip()
        url = f"{self.api_base}/bot{token}/{method}"
        data = urllib.parse.urlencode(payload).encode("utf-8")
        request = urllib.request.Request(url, data=data, method="POST")
        with urllib.request.urlopen(request, timeout=8) as response:
            raw = response.read().decode("utf-8", errors="replace")
        return json.loads(raw)

    def _send_sync(self, text: str, reply_markup=None) -> bool:
        try:
            payload = {
                "chat_id": str(self.settings.get("telegram_chat_id")).strip(),
                "text": text[:4000],
            }
            if reply_markup:
                payload["reply_markup"] = json.dumps(reply_markup, ensure_ascii=False)
            response = self._request("sendMessage", payload)
            if not response.get("ok"):
                self.log.error(f"Telegram: {response.get('description', 'ошибка отправки')}")
                return False
            return True
        except Exception as exc:  # noqa: BLE001
            self.log.error(f"Telegram: не удалось отправить сообщение: {exc}")
            return False

    def poll_commands(self, handler):
        """Забирает команды и нажатия кнопок владельца, отвечает через handler(text)."""
        if not self.enabled() or self.transport is not None:
            return
        with self._poll_lock:
            try:
                response = self._request("getUpdates", {
                    "offset": str(self._offset),
                    "timeout": "0",
                    "allowed_updates": json.dumps(["message", "callback_query"]),
                })
            except Exception as exc:  # noqa: BLE001
                self.log.error(f"Telegram: ошибка получения команд: {exc}")
                return
            if not response.get("ok"):
                return
            owner_chat = str(self.settings.get("telegram_chat_id")).strip()
            for update in response.get("result", []):
                try:
                    self._offset = max(self._offset, int(update.get("update_id", 0)) + 1)
                except Exception:  # noqa: BLE001
                    pass
                message = update.get("message")
                callback = update.get("callback_query")
                if message:
                    chat = message.get("chat") or {}
                    if str(chat.get("id", "")) != owner_chat:
                        continue
                    text = (message.get("text") or "").strip()
                    if not text.startswith("/"):
                        continue
                elif callback:
                    cb_message = callback.get("message") or {}
                    chat = cb_message.get("chat") or {}
                    if str(chat.get("id", "")) != owner_chat:
                        continue
                    text = (callback.get("data") or "").strip()
                    if not text:
                        continue
                    try:
                        self._request("answerCallbackQuery", {
                            "callback_query_id": str(callback.get("id") or "")})
                    except Exception:  # noqa: BLE001
                        pass
                else:
                    continue
                try:
                    reply = handler(text)
                except Exception as exc:  # noqa: BLE001
                    reply = f"Ошибка выполнения команды: {exc}"
                if isinstance(reply, dict):
                    reply_text = str(reply.get("text") or "")
                    if reply.get("buttons"):
                        self.send_buttons(reply_text, reply.get("buttons"), sync=True)
                    elif reply_text:
                        self.send(reply_text, sync=True)
                elif reply:
                    self.send(reply, sync=True)


def validate_lolka_webhook_url(url: str) -> tuple[bool, str]:
    """Проверяет, что URL похож на HTTPS-адрес вебхука."""
    value = str(url or "").strip()
    if not value:
        return False, "Укажите URL вебхука Lolka."
    if any(ch.isspace() for ch in value):
        return False, "URL вебхука не должен содержать пробелы."
    parsed = urllib.parse.urlparse(value)
    if parsed.scheme.lower() != "https" or not parsed.netloc:
        return False, "URL вебхука должен начинаться с https://"
    return True, ""


def send_lolka_webhook(url: str, text: str, opener=None,
                       timeout: float = 8.0) -> tuple[bool, str]:
    """Отправляет сообщение во входящий вебхук Lolka. Возвращает (успех, текст ошибки)."""
    valid, error = validate_lolka_webhook_url(url)
    if not valid:
        return False, error
    url = str(url).strip()
    content = str(text or "")[:LOLKA_MAX_TEXT]
    if not content:
        return False, "пустое сообщение"
    payload = json.dumps({"content": content}, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        url, data=payload, method="POST",
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": f"FunPayBot/{APP_VERSION}",
        },
    )
    open_func = opener or urllib.request.urlopen
    try:
        with open_func(request, timeout=timeout) as response:
            status = getattr(response, "status", None)
            if status is None and hasattr(response, "getcode"):
                status = response.getcode()
            try:
                response.read()
            except Exception:  # noqa: BLE001
                pass
        if status is not None and int(status) >= 400:
            return False, f"HTTP {status}"
        return True, ""
    except Exception as exc:  # noqa: BLE001
        code = getattr(exc, "code", None)
        if code:
            return False, f"HTTP {code}"
        reason = getattr(exc, "reason", None)
        if reason:
            return False, f"ошибка сети: {str(reason)[:120]}"
        return False, f"ошибка отправки ({type(exc).__name__})"


class LolkaNotifier:
    """Отправляет уведомления в канал Lolka через входящий вебхук.

    transport можно передать в тестах: функция(url, text).
    """

    def __init__(self, settings, log, transport=None, opener=None, timeout: float = 8.0):
        self.settings = settings
        self.log = log
        self.transport = transport
        self.opener = opener
        self.timeout = timeout
        self._send_queue = queue.Queue()
        self._worker_lock = threading.Lock()
        self._worker_started = False
        self._rate_lock = threading.Lock()
        self._last_send_ts = 0.0
        self._rate_interval = 0.5

    def enabled(self) -> bool:
        url = str(self.settings.get("lolka_webhook_url") or "").strip()
        valid, _ = validate_lolka_webhook_url(url)
        return bool(self.settings.get("lolka_enabled") and valid)

    def send(self, text: str, sync: bool = False) -> bool:
        if not self.enabled() or not text:
            return False
        url = str(self.settings.get("lolka_webhook_url") or "").strip()
        if self.transport is not None:
            try:
                self.transport(url, str(text))
                return True
            except Exception as exc:  # noqa: BLE001
                self.log.error(f"Lolka: ошибка отправки ({type(exc).__name__})")
                return False
        if sync:
            return self._send_sync(url, str(text))
        self._ensure_worker()
        self._send_queue.put(str(text))
        return True

    def _ensure_worker(self):
        with self._worker_lock:
            if self._worker_started:
                return
            self._worker_started = True
            threading.Thread(target=self._send_worker, name="LolkaQueue", daemon=True).start()

    def _send_worker(self):
        while True:
            text = self._send_queue.get()
            for attempt in range(4):
                if attempt:
                    time.sleep(min(20, 2 ** attempt))
                if not self.enabled():
                    self.log.warn("Lolka: отправка из очереди отменена — канал отключён")
                    break
                url = str(self.settings.get("lolka_webhook_url") or "").strip()
                with self._rate_lock:
                    wait = self._rate_interval - (time.time() - self._last_send_ts)
                    if wait > 0:
                        time.sleep(wait)
                    self._last_send_ts = time.time()
                if self._send_sync(url, text):
                    break
                self.log.warn(f"Lolka: повтор отправки {attempt + 1}/4")

    def _send_sync(self, url: str, text: str) -> bool:
        ok, error = send_lolka_webhook(url, text, opener=self.opener, timeout=self.timeout)
        if not ok:
            self.log.error(f"Lolka: не удалось отправить сообщение — {error}")
            return False
        return True


class MultiNotifier:
    """Отправляет сообщение во все включённые каналы уведомлений."""

    def __init__(self, *notifiers):
        self.notifiers = [n for n in notifiers if n is not None]

    def send(self, text: str, sync: bool = False) -> bool:
        sent = False
        for notifier in self.notifiers:
            try:
                if notifier.send(text, sync=sync):
                    sent = True
            except Exception:  # noqa: BLE001
                continue
        return sent

    def send_buttons(self, text: str, buttons, sync: bool = False) -> bool:
        sent = False
        for notifier in self.notifiers:
            try:
                method = getattr(notifier, "send_buttons", None)
                ok = method(text, buttons, sync=sync) if callable(method) else notifier.send(text, sync=sync)
                sent = sent or bool(ok)
            except Exception:  # noqa: BLE001
                continue
        return sent
