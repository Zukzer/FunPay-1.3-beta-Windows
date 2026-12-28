# -*- coding: utf-8 -*-
"""Проверка аккаунтов Steam: Steam Guard, вход, смена пароля при окончании аренды."""
import secrets as random_secrets
import string
import time

from .mailer import fetch_code
from .steam_client import SteamWebClient
from .steamguard import generate_steam_guard_code


def generate_strong_password(length: int = 14) -> str:
    """Генерирует случайный пароль из букв и цифр (без похожих символов)."""
    length = max(10, int(length))
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789"
    while True:
        password = "".join(random_secrets.choice(alphabet) for _ in range(length))
        if (any(c.islower() for c in password) and any(c.isupper() for c in password)
                and any(c.isdigit() for c in password)):
            return password


class AccountChecker:
    """Проверяет аккаунт: логин/пароль, Steam Guard, при необходимости меняет пароль."""

    def __init__(self, settings, log, steam_client=None, mail_fetcher=None, clock=None):
        self.settings = settings
        self.log = log
        self._steam_client = steam_client
        self.mail_fetcher = mail_fetcher or fetch_code
        self.clock = clock or time.time

    def _client(self):
        if self._steam_client is None:
            self._steam_client = SteamWebClient(self.log)
        return self._steam_client

    def _imap_override(self):
        host = (self.settings.get("imap_host") or "").strip()
        port = self.settings.get("imap_port") or 993
        return host, port

    def _code_provider(self, account, since_ts):
        email_address = (account.get("email") or "").strip()
        email_password = account.get("email_password") or ""
        if not email_address or not email_password:
            return None
        host, port = self._imap_override()

        def provider():
            return self.mail_fetcher(
                email_address, email_password, since_ts=since_ts, timeout=60.0,
                host=host, port=port, log=self.log,
            )

        return provider

    @staticmethod
    def _guard(secret: str):
        secret = (secret or "").strip()
        if not secret:
            return False, ""
        try:
            return True, generate_steam_guard_code(secret)
        except Exception:  # noqa: BLE001
            return False, ""

    def check_account(self, account: dict, change_password: bool = False) -> dict:
        """Возвращает словарь: ok, message, steam_guard, new_password,
        password_changed, retryable."""
        login = (account.get("login") or "").strip()
        password = account.get("password") or ""
        secret = account.get("steam_guard") or ""
        self.clock()
        guard_ok, _code = self._guard(secret)
        result = {
            "ok": False, "message": "", "steam_guard": guard_ok,
            "new_password": None, "password_changed": False, "retryable": False,
        }
        if not login or not password:
            result["message"] = "Не указан логин или пароль"
            return result
        client = self._client()
        since_ts = self.clock()
        code_provider = self._code_provider(account, since_ts)
        try:
            login_res = client.login(login, password, shared_secret=secret,
                                     email_code_provider=code_provider)
        except Exception as exc:  # noqa: BLE001
            result["message"] = f"Ошибка проверки: {exc}"
            result["retryable"] = True
            return result
        if not login_res.get("ok"):
            result["message"] = login_res.get("message") or "Не удалось войти в Steam"
            result["retryable"] = bool(login_res.get("retryable", False))
            return result
        if not change_password:
            result["ok"] = True
            result["message"] = "Вход выполнен, аккаунт работает"
            return result
        if not (account.get("email") or "").strip() or not account.get("email_password"):
            result["message"] = "Вход выполнен, но для смены пароля не указана почта или пароль почты"
            return result
        new_password = generate_strong_password()
        change_since = self.clock()
        change_code_provider = self._code_provider(account, change_since)
        try:
            change_res = client.change_password(
                login, password, new_password, shared_secret=secret,
                session=login_res.get("session"), email_code_provider=change_code_provider,
            )
        except Exception as exc:  # noqa: BLE001
            result["message"] = f"Смена пароля не удалась: {exc}"
            result["retryable"] = True
            return result
        if not change_res.get("ok"):
            result["message"] = change_res.get("message") or "Steam не подтвердил смену пароля"
            result["retryable"] = bool(change_res.get("retryable", False))
            if change_res.get("password_changed"):
                result["new_password"] = new_password
                result["password_changed"] = True
            return result
        # Проверяем вход с новым паролем
        verify_since = self.clock()
        verify_provider = self._code_provider(account, verify_since)
        try:
            verify_res = client.login(login, new_password, shared_secret=secret,
                                      email_code_provider=verify_provider)
        except Exception as exc:  # noqa: BLE001
            result["new_password"] = new_password
            result["password_changed"] = True
            result["message"] = f"Пароль изменён, но проверить вход не удалось: {exc}"
            result["retryable"] = True
            return result
        if not verify_res.get("ok"):
            result["new_password"] = new_password
            result["password_changed"] = True
            result["message"] = ("Пароль изменён, но вход с новым паролем не подтверждён: "
                                 + str(verify_res.get("message") or "неизвестная ошибка"))
            result["retryable"] = bool(verify_res.get("retryable", False))
            return result
        result["ok"] = True
        result["password_changed"] = True
        result["new_password"] = new_password
        result["message"] = "Пароль изменён, вход с новым паролем выполнен"
        return result
