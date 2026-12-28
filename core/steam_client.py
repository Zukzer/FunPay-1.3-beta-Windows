# -*- coding: utf-8 -*-
"""Веб-клиент Steam: проверка входа и смена пароля (best-effort).

Использует только requests. Для входа с почтовым кодом вызывает переданный
code_provider(), который читает код из почты через IMAP. Смена пароля повторяет
последовательность запросов мастера help.steampowered.com; из-за периодических
изменений на стороне Valve возможны сбои — при ошибке аккаунт помечается
«требует внимания», а не считается рабочим.
"""
import base64
import os
import re
import time
from urllib.parse import parse_qs, urlparse

import requests

from .steamguard import generate_steam_guard_code

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)
LOGIN_URL = "https://steamcommunity.com/login/dologin/"
RSA_URL = "https://steamcommunity.com/login/getrsakey/"
HELP_BASE = "https://help.steampowered.com"


def rsa_encrypt_password(password: str, mod_hex: str, exp_hex: str) -> str:
    """Шифрует пароль для Steam Web (RSA PKCS#1 v1.5) и кодирует в base64."""
    modulus = int(str(mod_hex), 16)
    exponent = int(str(exp_hex), 16)
    key_bytes = (modulus.bit_length() + 7) // 8
    message = str(password).encode("utf-8")
    padding_len = key_bytes - len(message) - 3
    if padding_len < 8:
        raise ValueError("Пароль слишком длинный для RSA-ключа Steam")
    padding = bytearray()
    while len(padding) < padding_len:
        byte = os.urandom(1)[0]
        if byte != 0:
            padding.append(byte)
    block = b"\x00\x02" + bytes(padding) + b"\x00" + message
    encrypted = pow(int.from_bytes(block, "big"), exponent, modulus).to_bytes(key_bytes, "big")
    return base64.b64encode(encrypted).decode("ascii")


class SteamWebClient:
    """Минимальный клиент Steam Web для проверки входа и смены пароля."""

    def __init__(self, log=None, session_factory=None, timeout: float = 20.0, sleep=None):
        self.log = log
        self.session_factory = session_factory or requests.Session
        self.timeout = timeout
        self.sleep = sleep or time.sleep

    def _log(self, level: str, message: str):
        if self.log is not None and hasattr(self.log, level):
            getattr(self.log, level)(message)

    @staticmethod
    def _new_session(factory):
        session = factory()
        if hasattr(session, "headers"):
            try:
                session.headers.update({"User-Agent": USER_AGENT})
            except Exception:  # noqa: BLE001
                pass
        return session

    @staticmethod
    def _cookie(session, name: str) -> str:
        try:
            return str(session.cookies.get(name) or "")
        except Exception:  # noqa: BLE001
            return ""

    @staticmethod
    def _json(response) -> dict:
        try:
            data = response.json()
            return data if isinstance(data, dict) else {}
        except Exception:  # noqa: BLE001
            return {}

    def _fail(self, result: dict, message: str, auth_failed: bool = False,
              retryable: bool = False) -> dict:
        result["ok"] = False
        result["message"] = message
        result["auth_failed"] = auth_failed
        result["retryable"] = retryable
        return result

    def login(self, username: str, password: str, shared_secret: str = "",
              email_code_provider=None) -> dict:
        """Пробует войти в Steam Web. Возвращает словарь с ok/session/message."""
        result = {"ok": False, "message": "", "auth_failed": False,
                  "retryable": False, "session": None, "needs_email": False}
        session = self._new_session(self.session_factory)
        try:
            login_token = ""
            try:
                page = session.get("https://steamcommunity.com/login/home/", timeout=self.timeout)
                match = re.search(r'name="logintoken"[^>]*value="([^"]+)"', page.text)
                if match:
                    login_token = match.group(1)
            except Exception:  # noqa: BLE001
                login_token = ""
            try:
                rsa_response = session.get(
                    RSA_URL, params={"username": username, "emailauth": ""}, timeout=self.timeout)
                rsa = self._json(rsa_response)
            except Exception as exc:  # noqa: BLE001
                return self._fail(result, f"Steam недоступен: {exc}", retryable=True)
            if not rsa.get("publickey_mod") or not rsa.get("publickey_exp"):
                return self._fail(result, "Steam не вернул RSA-ключ для входа", retryable=True)
            try:
                encrypted = rsa_encrypt_password(password, rsa["publickey_mod"], rsa["publickey_exp"])
            except Exception as exc:  # noqa: BLE001
                return self._fail(result, f"Ошибка шифрования пароля: {exc}", retryable=False)
            data = {
                "username": username,
                "password": encrypted,
                "emailauth": "",
                "logintoken": login_token,
                "remember_login": "false",
            }
            if shared_secret:
                try:
                    data["twofactorcode"] = generate_steam_guard_code(shared_secret)
                except Exception as exc:  # noqa: BLE001
                    return self._fail(result, f"Неверный секрет Steam Guard: {exc}", retryable=False)
            try:
                payload = self._json(session.post(LOGIN_URL, data=data, timeout=self.timeout))
            except Exception as exc:  # noqa: BLE001
                return self._fail(result, f"Ошибка запроса входа Steam: {exc}", retryable=True)

            if payload.get("emailauth_needed"):
                result["needs_email"] = True
                if email_code_provider is None:
                    return self._fail(result, "Steam требует код из почты, но почта не указана",
                                      auth_failed=True)
                code = None
                try:
                    code = email_code_provider()
                except Exception as exc:  # noqa: BLE001
                    return self._fail(result, f"Не удалось прочитать код из почты: {exc}", retryable=True)
                if not code:
                    return self._fail(result, "Код из почты не найден", retryable=True)
                data["emailauth"] = str(code).strip()
                if shared_secret:
                    try:
                        data["twofactorcode"] = generate_steam_guard_code(shared_secret)
                    except Exception:  # noqa: BLE001
                        pass
                try:
                    payload = self._json(session.post(LOGIN_URL, data=data, timeout=self.timeout))
                except Exception as exc:  # noqa: BLE001
                    return self._fail(result, f"Ошибка запроса входа Steam: {exc}", retryable=True)

            if payload.get("captcha_needed"):
                return self._fail(result, "Steam запросил капчу — проверьте аккаунт вручную", retryable=True)
            if payload.get("requires_twofactor") and not data.get("twofactorcode"):
                return self._fail(result, "Steam требует код Steam Guard, но секрет не указан",
                                  auth_failed=True)
            if not payload.get("success"):
                message = payload.get("message") or "Steam отклонил вход (неверный логин, пароль или код)"
                auth_failed = not payload.get("requires_twofactor")
                return self._fail(result, str(message), auth_failed=auth_failed,
                                  retryable=not auth_failed)
            for transfer in payload.get("transfer_info") or []:
                url = transfer.get("url")
                if not url:
                    continue
                try:
                    session.get(url, params=transfer.get("params") or {}, timeout=self.timeout)
                except Exception:  # noqa: BLE001
                    pass
            result["ok"] = True
            result["session"] = session
            result["message"] = "Вход выполнен"
            return result
        except Exception as exc:  # noqa: BLE001
            return self._fail(result, f"Ошибка проверки Steam: {exc}", retryable=True)

    # ---------- Смена пароля через мастер помощи Steam ----------
    def change_password(self, username: str, old_password: str, new_password: str,
                        shared_secret: str = "", session=None,
                        email_code_provider=None) -> dict:
        """Best-effort смена пароля. Возвращает ok/message/retryable/password_changed."""
        result = {"ok": False, "message": "", "retryable": False, "password_changed": False}
        if not new_password:
            result["message"] = "Пустой новый пароль"
            return result
        if session is None:
            login_result = self.login(username, old_password, shared_secret=shared_secret,
                                      email_code_provider=email_code_provider)
            if not login_result.get("ok"):
                result["message"] = login_result.get("message") or "Не удалось войти в Steam"
                result["retryable"] = bool(login_result.get("retryable"))
                return result
            session = login_result["session"]
        try:
            response = session.get(
                f"{HELP_BASE}/wizard/HelpChangePassword?redir=store/account/",
                timeout=self.timeout, allow_redirects=True,
            )
            params = None
            final_url = getattr(response, "url", "") or ""
            query = parse_qs(urlparse(final_url).query)
            if all(key in query for key in ("s", "account", "reset", "lost", "issueid")):
                params = {key: query[key][0] for key in ("s", "account", "reset", "lost", "issueid")}
            if not params:
                html = getattr(response, "text", "") or ""
                match = re.search(r"#error_description[^>]*>([^<]+)<", html)
                message = match.group(1).strip() if match else "Не удалось открыть мастер смены пароля"
                result["message"] = message
                return result
            sessionid = self._cookie(session, "sessionid")
            headers = {"X-Requested-With": "XMLHttpRequest",
                       "Origin": HELP_BASE, "Referer": final_url or HELP_BASE}
            base_params = {
                "s": params["s"], "account": params["account"], "reset": params["reset"],
                "lost": params["lost"], "issueid": params["issueid"],
                "sessionid": sessionid, "wizard_ajax": 1, "gamepad": 0,
            }
            session.get(f"{HELP_BASE}/en/wizard/HelpWithLoginInfoEnterCode",
                        params=base_params, headers=headers, timeout=self.timeout)
            send_resp = self._json(session.post(
                f"{HELP_BASE}/en/wizard/AjaxSendAccountRecoveryCode",
                data={"sessionid": sessionid, "wizard_ajax": "1", "gamepad": "0",
                      "s": params["s"], "method": "8", "link": "", "n": "1"},
                headers=headers, timeout=self.timeout))
            if send_resp.get("errorMsg"):
                result["message"] = str(send_resp["errorMsg"])
                return result
            email_code = None
            if email_code_provider is not None:
                try:
                    email_code = email_code_provider()
                except Exception as exc:  # noqa: BLE001
                    result["message"] = f"Не удалось получить код из почты: {exc}"
                    result["retryable"] = True
                    return result
            if not email_code:
                result["message"] = "Код подтверждения смены пароля из почты не получен"
                return result
            verify_resp = self._json(session.get(
                f"{HELP_BASE}/en/wizard/AjaxVerifyAccountRecoveryCode",
                params={**base_params, "code": str(email_code).strip()},
                headers=headers, timeout=self.timeout))
            if verify_resp.get("errorMsg"):
                result["message"] = str(verify_resp["errorMsg"])
                return result
            next_resp = self._json(session.post(
                f"{HELP_BASE}/en/wizard/AjaxAccountRecoveryGetNextStep",
                data={"sessionid": sessionid, "wizard_ajax": 1, "s": params["s"],
                      "account": params["account"], "reset": params["reset"],
                      "issueid": params["issueid"], "lost": 2},
                headers=headers, timeout=self.timeout))
            if next_resp.get("errorMsg"):
                result["message"] = str(next_resp["errorMsg"])
                return result
            rsa = self._json(session.post(
                f"{HELP_BASE}/en/login/getrsakey/",
                data={"sessionid": sessionid, "username": username},
                headers=headers, timeout=self.timeout))
            if rsa.get("errorMsg") or not rsa.get("publickey_mod"):
                result["message"] = str(rsa.get("errorMsg") or "Steam не вернул ключ для смены пароля")
                return result
            encrypted_old = rsa_encrypt_password(old_password, rsa["publickey_mod"], rsa["publickey_exp"])
            verify_pw = self._json(session.post(
                f"{HELP_BASE}/en/wizard/AjaxAccountRecoveryVerifyPassword/",
                data={"sessionid": sessionid, "s": params["s"], "lost": 2, "reset": 1,
                      "password": encrypted_old, "rsatimestamp": rsa.get("timestamp")},
                headers=headers, timeout=self.timeout))
            if verify_pw.get("errorMsg"):
                result["message"] = str(verify_pw["errorMsg"])
                return result
            available = self._json(session.post(
                f"{HELP_BASE}/en/wizard/AjaxCheckPasswordAvailable/",
                data={"sessionid": sessionid, "wizard_ajax": 1, "password": new_password},
                headers=headers, timeout=self.timeout))
            if available.get("available") is False:
                result["message"] = "Steam не принял новый пароль (недоступен)"
                return result
            rsa2 = self._json(session.post(
                f"{HELP_BASE}/en/login/getrsakey/",
                data={"sessionid": sessionid, "username": username},
                headers=headers, timeout=self.timeout))
            if rsa2.get("errorMsg") or not rsa2.get("publickey_mod"):
                result["message"] = str(rsa2.get("errorMsg") or "Steam не вернул ключ для смены пароля")
                return result
            encrypted_new = rsa_encrypt_password(new_password, rsa2["publickey_mod"], rsa2["publickey_exp"])
            change_resp = self._json(session.post(
                f"{HELP_BASE}/ru/wizard/AjaxAccountRecoveryChangePassword/",
                data={"sessionid": sessionid, "wizard_ajax": 1, "s": params["s"],
                      "account": params["account"], "password": encrypted_new,
                      "rsatimestamp": rsa2.get("timestamp")},
                headers=headers, timeout=self.timeout))
            if change_resp.get("errorMsg"):
                result["message"] = str(change_resp["errorMsg"])
                return result
            if change_resp.get("success") is False:
                result["message"] = "Steam не подтвердил смену пароля"
                return result
            result["ok"] = True
            result["password_changed"] = True
            result["message"] = "Пароль изменён"
            return result
        except requests.RequestException as exc:
            result["message"] = f"Сеть при смене пароля: {exc}"
            result["retryable"] = True
            return result
        except Exception as exc:  # noqa: BLE001
            result["message"] = f"Ошибка смены пароля: {exc}"
            result["retryable"] = True
            return result
