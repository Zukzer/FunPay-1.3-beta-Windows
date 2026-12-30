# -*- coding: utf-8 -*-
"""Vault: мастер-пароль, AES-256-GCM и привязка к ПК или ключу хостинга.

Формат vault.json:
- password_wrap: DEK, зашифрованный ключом из мастер-пароля (scrypt);
- dpapi_wrap: DEK, обёрнутый Windows DPAPI с энтропией из текущего отпечатка ПК
  и идентификатора загрузки ОС (в файле хранится только сам DPAPI-блоб);
- hosting_wrap: DEK, зашифрованный ключом хостинга (FUNPAY_VAULT_KEY / FUNPAY_VAULT_KEY_FILE).
Сам DEK и мастер-пароль на диск не записываются.
"""
import base64
import copy
import hashlib
import json
import os
import threading
import time

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from . import device
from . import dpapi

VAULT_VERSION = 2
VAULT_PREFIX = "vault:v2:"
AAD_PASSWORD = b"funpay-vault-password-v2"
AAD_HOSTING = b"funpay-vault-hosting-v2"
AAD_SECRET = b"funpay-secret-v2"
HOSTING_KEY_FILE_ENV = "FUNPAY_VAULT_KEY_FILE"
HOSTING_KEY_ENV = "FUNPAY_VAULT_KEY"
DEFAULT_SCRYPT = {"n": 2 ** 15, "r": 8, "p": 1}


class VaultError(Exception):
    """Ошибка vault."""


class VaultCorruptError(VaultError):
    """Повреждённые данные vault."""


class VaultDecryptError(VaultError):
    """Неверный ключ или повреждённые данные."""


def _validate_new_password(password: str) -> None:
    if not password:
        raise VaultError("Мастер-пароль не может быть пустым.")
    if len(password) < 8:
        raise VaultError("Мастер-пароль должен быть не короче 8 символов.")


def _b64e(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _b64d(text: str) -> bytes:
    try:
        return base64.b64decode(str(text).encode("ascii"), validate=True)
    except Exception as exc:  # noqa: BLE001
        raise VaultCorruptError("Повреждённые данные vault.") from exc


def _derive_key(password: str, salt: bytes, params: dict) -> bytes:
    n = int(params.get("n", DEFAULT_SCRYPT["n"]))
    r = int(params.get("r", DEFAULT_SCRYPT["r"]))
    p = int(params.get("p", DEFAULT_SCRYPT["p"]))
    if n < 2 or n > (2 ** 20) or r < 1 or p < 1:
        raise VaultError("Некорректные параметры scrypt.")
    maxmem = max(64 * 1024 * 1024, 256 * n * r)
    try:
        return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=n, r=r, p=p,
                              dklen=32, maxmem=maxmem)
    except (ValueError, MemoryError) as exc:
        raise VaultError(f"Не удалось вычислить ключ: {exc}") from exc


def _encrypt_with_key(key: bytes, plaintext: bytes, aad: bytes) -> dict:
    nonce = os.urandom(12)
    ciphertext = AESGCM(key).encrypt(nonce, plaintext, aad)
    return {"nonce": _b64e(nonce), "ciphertext": _b64e(ciphertext)}


def _decrypt_with_key(key: bytes, wrapper: dict, aad: bytes) -> bytes:
    if not isinstance(wrapper, dict):
        raise VaultCorruptError("Повреждённое зашифрованное значение.")
    nonce = _b64d(wrapper.get("nonce", ""))
    ciphertext = _b64d(wrapper.get("ciphertext", ""))
    if len(nonce) != 12 or not ciphertext:
        raise VaultCorruptError("Повреждённое зашифрованное значение.")
    try:
        return AESGCM(key).decrypt(nonce, ciphertext, aad)
    except InvalidTag as exc:
        raise VaultDecryptError("Неверный ключ или повреждённые данные.") from exc


def _normalize_hosting_key(key) -> bytes:
    if isinstance(key, str):
        key = key.encode("utf-8")
    if not isinstance(key, (bytes, bytearray)) or len(key) != 32:
        raise VaultError("Ключ хостинга должен быть ровно 32 байта.")
    return bytes(key)


def generate_hosting_key() -> bytes:
    return os.urandom(32)


def load_hosting_key_file(path: str) -> bytes:
    try:
        with open(path, "rb") as f:
            raw = f.read()
    except OSError as exc:
        raise VaultError(f"Не удалось прочитать файл ключа хостинга: {exc}") from exc
    # Сырой 32-байтный ключ может содержать байты, похожие на пробелы/переводы строк.
    if len(raw) == 32:
        return raw
    stripped = raw.strip()
    if len(stripped) == 32:
        return stripped
    try:
        text = stripped.decode("ascii").strip()
    except (UnicodeDecodeError, ValueError):
        text = ""
    if len(text) == 64:
        try:
            data = bytes.fromhex(text)
            if len(data) == 32:
                return data
        except ValueError:
            pass
    try:
        data = base64.b64decode(text, validate=True)
        if len(data) == 32:
            return data
    except Exception:  # noqa: BLE001
        pass
    raise VaultError("Файл ключа хостинга должен содержать 32 байта (base64, hex или raw).")


def save_hosting_key_file(path: str, key: bytes) -> None:
    key = _normalize_hosting_key(key)
    directory = os.path.dirname(os.path.abspath(path))
    try:
        if directory:
            os.makedirs(directory, exist_ok=True)
        # Создаём файл сразу с правами 0600, без промежутка с обычными правами.
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="ascii", newline="\n") as f:
            f.write(base64.b64encode(key).decode("ascii") + "\n")
            f.flush()
            try:
                os.fsync(f.fileno())
            except OSError:
                pass
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    except OSError as exc:
        raise VaultError(f"Не удалось сохранить файл ключа хостинга: {exc}") from exc


def load_hosting_key_from_env():
    """Возвращает ключ хостинга из FUNPAY_VAULT_KEY_FILE или FUNPAY_VAULT_KEY."""
    file_path = os.environ.get(HOSTING_KEY_FILE_ENV, "").strip()
    if file_path:
        return load_hosting_key_file(file_path)
    value = os.environ.get(HOSTING_KEY_ENV, "").strip()
    if not value:
        return None
    if len(value) == 64:
        try:
            data = bytes.fromhex(value)
            if len(data) == 32:
                return data
        except ValueError:
            pass
    try:
        data = base64.b64decode(value, validate=True)
        if len(data) == 32:
            return data
    except Exception:  # noqa: BLE001
        pass
    raise VaultError("FUNPAY_VAULT_KEY должен быть 32 байтами в base64 или hex.")


class Vault:
    """Хранилище ключа данных. Мастер-пароль и DEK никогда не пишутся на диск."""

    def __init__(self, path: str, fingerprint_fn=None, boot_id_fn=None):
        self.path = os.path.abspath(path)
        self._fingerprint_fn = fingerprint_fn or device.device_fingerprint
        self._boot_id_fn = boot_id_fn or device.boot_id
        self._lock = threading.RLock()
        self._dek = None
        self.last_warning = ""
        self.data = {}
        if os.path.isfile(self.path):
            self.load()

    @property
    def exists(self) -> bool:
        return os.path.isfile(self.path)

    @property
    def is_unlocked(self) -> bool:
        return self._dek is not None

    def load(self) -> None:
        with self._lock:
            try:
                with open(self.path, "r", encoding="utf-8") as f:
                    data = json.load(f)
            except OSError as exc:
                raise VaultError(f"Не удалось прочитать vault: {exc}") from exc
            except ValueError as exc:
                raise VaultCorruptError("Файл vault.json повреждён.") from exc
            if not isinstance(data, dict):
                raise VaultCorruptError("Файл vault.json повреждён.")
            try:
                version = int(data.get("version", 0))
            except (TypeError, ValueError) as exc:
                raise VaultCorruptError("Неподдерживаемая версия vault.") from exc
            if version != VAULT_VERSION:
                raise VaultError("Неподдерживаемая версия vault.")
            if not isinstance(data.get("password_wrap"), dict):
                raise VaultCorruptError("В vault отсутствует парольная обёртка ключа.")
            self.data = data

    def save(self) -> None:
        with self._lock:
            directory = os.path.dirname(self.path)
            tmp = self.path + ".tmp"
            try:
                if directory:
                    os.makedirs(directory, exist_ok=True)
                text = json.dumps(self.data, ensure_ascii=False, indent=2)
                fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.write(text)
                    f.flush()
                    try:
                        os.fsync(f.fileno())
                    except OSError:
                        pass
                try:
                    os.chmod(tmp, 0o600)
                except OSError:
                    pass
                os.replace(tmp, self.path)
            except OSError as exc:
                try:
                    if os.path.exists(tmp):
                        os.remove(tmp)
                except OSError:
                    pass
                raise VaultError(f"Не удалось сохранить vault: {exc}") from exc
            try:
                os.chmod(self.path, 0o600)
            except OSError:
                pass

    def _device_entropy(self, fingerprint: str, boot: str) -> bytes:
        return hashlib.sha256(
            f"funpay-device-wrap-v2|{fingerprint}|{boot}".encode("utf-8")).digest()

    def _make_dpapi_wrap(self, dek: bytes):
        if not dpapi.is_available():
            return None
        fingerprint = self._fingerprint_fn()
        boot = self._boot_id_fn()
        entropy = self._device_entropy(fingerprint, boot)
        try:
            blob = dpapi.protect_bytes(dek, entropy)
        except Exception:  # noqa: BLE001
            return None
        # В файле храним только DPAPI-блоб: отпечаток ПК и идентификатор загрузки
        # не записываются, а вычисляются заново при попытке автовхода.
        return {"blob": _b64e(blob)}

    def _save_device_wrap(self, dek: bytes | None = None) -> None:
        dek = self._dek if dek is None else dek
        if dek is None:
            raise VaultError("Хранилище заблокировано.")
        wrap = self._make_dpapi_wrap(dek)
        self.data["device_binding"] = {"bound": bool(wrap)}
        self.data["dpapi_wrap"] = wrap
        self.save()

    @classmethod
    def create(cls, path: str, password: str, hosting_key: bytes | None = None,
               fingerprint_fn=None, boot_id_fn=None, kdf_params: dict | None = None) -> "Vault":
        _validate_new_password(password)
        vault = cls(path, fingerprint_fn=fingerprint_fn, boot_id_fn=boot_id_fn)
        if vault.exists:
            raise VaultError("Vault уже существует.")
        params = dict(DEFAULT_SCRYPT)
        if kdf_params:
            params.update(kdf_params)
        params["algorithm"] = "scrypt"
        salt = os.urandom(16)
        dek = os.urandom(32)
        kek = _derive_key(password, salt, params)
        vault.data = {
            "version": VAULT_VERSION,
            "created_at": time.time(),
            "kdf": {**params, "salt": _b64e(salt)},
            "password_wrap": _encrypt_with_key(kek, dek, AAD_PASSWORD),
            "hosting_wrap": None,
            "dpapi_wrap": None,
        }
        vault._dek = dek
        if hosting_key is not None:
            hkey = _normalize_hosting_key(hosting_key)
            vault.data["hosting_wrap"] = _encrypt_with_key(hkey, dek, AAD_HOSTING)
        vault._save_device_wrap()
        return vault

    def unlock_with_password(self, password: str) -> bool:
        if not self.data:
            raise VaultError("Vault не найден.")
        if not password:
            raise VaultError("Введите мастер-пароль.")
        with self._lock:
            self.last_warning = ""
            kdf = dict(self.data.get("kdf") or {})
            salt_text = kdf.pop("salt", "")
            if not salt_text:
                raise VaultCorruptError("В vault отсутствует соль ключа.")
            salt = _b64d(salt_text)
            kdf.pop("algorithm", None)
            kek = _derive_key(password, salt, kdf)
            try:
                dek = _decrypt_with_key(kek, self.data.get("password_wrap"), AAD_PASSWORD)
            except VaultDecryptError:
                raise VaultError("Неверный мастер-пароль.") from None
            if len(dek) != 32:
                raise VaultCorruptError("Повреждён ключ vault.")
            previous = copy.deepcopy(self.data)
            self._dek = dek
            try:
                self.data["last_password_unlock"] = time.time()
                self._save_device_wrap(dek)
            except Exception as exc:  # noqa: BLE001
                # Пароль верный: оставляем vault разблокированным в памяти, но
                # предупреждаем, что привязку к устройству сохранить не удалось.
                self.data = previous
                self.last_warning = f"Не удалось сохранить привязку к устройству: {exc}"
            return True

    def unlock_with_hosting_key(self, key: bytes) -> bool:
        if not self.data:
            raise VaultError("Vault не найден.")
        wrapper = self.data.get("hosting_wrap")
        if not wrapper:
            raise VaultError("Ключ хостинга не настроен в vault.")
        try:
            dek = _decrypt_with_key(_normalize_hosting_key(key), wrapper, AAD_HOSTING)
        except VaultDecryptError:
            raise VaultError("Неверный ключ хостинга.") from None
        if len(dek) != 32:
            raise VaultCorruptError("Повреждён ключ vault.")
        with self._lock:
            self._dek = dek
        return True

    def try_auto_unlock(self) -> bool:
        """Автовход на том же ПК в рамках той же загрузки Windows."""
        wrap = self.data.get("dpapi_wrap") if self.data else None
        if not isinstance(wrap, dict) or not wrap.get("blob") or not dpapi.is_available():
            return False
        try:
            entropy = self._device_entropy(self._fingerprint_fn(), self._boot_id_fn())
            dek = dpapi.unprotect_bytes(_b64d(wrap["blob"]), entropy)
        except Exception:  # noqa: BLE001
            return False
        if len(dek) != 32:
            return False
        with self._lock:
            self._dek = dek
        return True

    def enable_hosting_key(self, key: bytes) -> None:
        if not self.is_unlocked:
            raise VaultError("Сначала разблокируйте vault мастер-паролем.")
        hkey = _normalize_hosting_key(key)
        with self._lock:
            previous = copy.deepcopy(self.data)
            self.data["hosting_wrap"] = _encrypt_with_key(hkey, self._dek, AAD_HOSTING)
            try:
                self.save()
            except Exception:
                self.data = previous
                raise

    def remove_hosting_key(self) -> None:
        if not self.is_unlocked:
            raise VaultError("Сначала разблокируйте vault мастер-паролем.")
        with self._lock:
            previous = copy.deepcopy(self.data)
            self.data["hosting_wrap"] = None
            try:
                self.save()
            except Exception:
                self.data = previous
                raise

    def has_hosting_wrap(self) -> bool:
        return bool(self.data.get("hosting_wrap"))

    def change_password(self, new_password: str, kdf_params: dict | None = None) -> None:
        if not self.is_unlocked:
            raise VaultError("Сначала разблокируйте vault.")
        _validate_new_password(new_password)
        with self._lock:
            previous = copy.deepcopy(self.data)
            params = dict(self.data.get("kdf") or DEFAULT_SCRYPT)
            params.pop("salt", None)
            params["algorithm"] = "scrypt"
            if kdf_params:
                params.update(kdf_params)
            salt = os.urandom(16)
            kek = _derive_key(new_password, salt, params)
            self.data["kdf"] = {**params, "salt": _b64e(salt)}
            self.data["password_wrap"] = _encrypt_with_key(kek, self._dek, AAD_PASSWORD)
            try:
                self.save()
            except Exception:
                self.data = previous
                raise

    def lock(self) -> None:
        with self._lock:
            self._dek = None

    def encrypt_text(self, text: str) -> str:
        with self._lock:
            if self._dek is None:
                raise VaultError("Хранилище заблокировано.")
            if not text:
                return ""
            nonce = os.urandom(12)
            ciphertext = AESGCM(self._dek).encrypt(nonce, str(text).encode("utf-8"), AAD_SECRET)
            return VAULT_PREFIX + _b64e(nonce + ciphertext)

    def decrypt_text(self, value: str) -> str:
        with self._lock:
            if self._dek is None:
                raise VaultError("Хранилище заблокировано.")
            text = str(value or "")
            if not text.startswith(VAULT_PREFIX):
                raise VaultError("Значение не относится к vault.")
            raw = _b64d(text[len(VAULT_PREFIX):])
            if len(raw) < 13:
                raise VaultCorruptError("Повреждено зашифрованное значение.")
            nonce, ciphertext = raw[:12], raw[12:]
            try:
                plain = AESGCM(self._dek).decrypt(nonce, ciphertext, AAD_SECRET)
            except InvalidTag as exc:
                raise VaultDecryptError("Неверный ключ или повреждённые данные.") from exc
            return plain.decode("utf-8")

    def status(self) -> dict:
        binding = self.data.get("device_binding") or {}
        return {
            "exists": self.exists,
            "unlocked": self.is_unlocked,
            "device_binding": bool(
                binding.get("bound") or binding.get("fingerprint") or self.data.get("dpapi_wrap")),
            "hosting_key": self.has_hosting_wrap(),
            "dpapi_wrap": bool(self.data.get("dpapi_wrap")),
        }
