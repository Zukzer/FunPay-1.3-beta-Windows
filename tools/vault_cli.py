# -*- coding: utf-8 -*-
"""Управление vault для локального ПК и хостинга.

Примеры:
  python tools/vault_cli.py init
  python tools/vault_cli.py init --generate-hosting-key D:\\secrets\\funpay.key
  python tools/vault_cli.py set-hosting-key --key-file /etc/funpay/funpay.key
  python tools/vault_cli.py status

Для хостинга ключ из файла передаётся через переменную окружения
FUNPAY_VAULT_KEY_FILE (или содержимое ключа через FUNPAY_VAULT_KEY).
"""
import argparse
import getpass
import os
import sys

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from core import secrets as secrets_mod  # noqa: E402
from core import vault as vault_mod  # noqa: E402
from core.settings import Settings  # noqa: E402
from core.storage import AccountStorage  # noqa: E402


def _paths(data_dir: str):
    data_dir = os.path.abspath(data_dir)
    return {
        "data_dir": data_dir,
        "vault": os.path.join(data_dir, "vault.json"),
        "config": os.path.join(data_dir, "config.json"),
        "db": os.path.join(data_dir, "accounts.db"),
    }


def _inside(path: str, directory: str) -> bool:
    try:
        path_norm = os.path.normcase(os.path.abspath(path))
        dir_norm = os.path.normcase(os.path.abspath(directory))
        return os.path.commonpath([path_norm, dir_norm]) == dir_norm
    except (ValueError, OSError):
        return False


def _ask_new_password():
    while True:
        pwd = getpass.getpass("Новый мастер-пароль (не короче 8 символов): ")
        if len(pwd) < 8:
            print("Пароль слишком короткий.", file=sys.stderr)
            continue
        confirm = getpass.getpass("Повторите мастер-пароль: ")
        if pwd != confirm:
            print("Пароли не совпадают.", file=sys.stderr)
            continue
        return pwd


def _ask_password(prompt="Мастер-пароль: "):
    return getpass.getpass(prompt)


def _migrate(paths):
    changed = 0
    errors = []
    if os.path.isfile(paths["config"]):
        settings = Settings(paths["config"])
        failures = list(getattr(settings, "decrypt_failures", []) or [])
        if failures:
            errors.append(
                "не расшифрованы поля настроек: " + ", ".join(failures)
                + " (прежние значения сохранены в файле)")
        settings.save()
    if os.path.isfile(paths["db"]):
        storage = AccountStorage(paths["db"])
        try:
            changed = storage.reencrypt_secrets()
            for error in getattr(storage, "last_migration_errors", []) or []:
                errors.append(str(error))
        finally:
            try:
                storage.checkpoint()
            finally:
                storage.close()
    return changed, errors


def _key_from_args(args, data_dir: str):
    if getattr(args, "generate_hosting_key", ""):
        path = os.path.abspath(args.generate_hosting_key)
        if _inside(path, data_dir):
            raise vault_mod.VaultError("Файл ключа хостинга нельзя хранить в папке data.")
        key = vault_mod.generate_hosting_key()
        vault_mod.save_hosting_key_file(path, key)
        return key, path
    path = getattr(args, "hosting_key_file", "") or getattr(args, "key_file", "")
    if path:
        path = os.path.abspath(path)
        if _inside(path, data_dir):
            raise vault_mod.VaultError("Файл ключа хостинга нельзя хранить в папке data.")
        return vault_mod.load_hosting_key_file(path), path
    return None, ""


def cmd_init(args) -> int:
    paths = _paths(args.data_dir)
    if os.path.isfile(paths["vault"]):
        print("Vault уже существует. Используйте set-hosting-key или status.", file=sys.stderr)
        return 1
    password = _ask_new_password()
    hosting_key, key_path = _key_from_args(args, paths["data_dir"])
    vault = vault_mod.Vault.create(paths["vault"], password, hosting_key=hosting_key)
    secrets_mod.set_vault(vault)
    try:
        changed, errors = _migrate(paths)
    except Exception as exc:  # noqa: BLE001
        print(f"Vault создан, но миграция секретов не выполнена: {exc}", file=sys.stderr)
        print("После устранения причины выполните: python tools/vault_cli.py migrate",
              file=sys.stderr)
        return 1
    vault.save()
    print(f"Vault создан: {paths['vault']}")
    print(f"Перешифровано аккаунтов из DPAPI: {changed}")
    for error in errors[:10]:
        print(f"Предупреждение: {error}", file=sys.stderr)
    if getattr(vault, "last_warning", ""):
        print(f"Предупреждение: {vault.last_warning}", file=sys.stderr)
    if hosting_key is not None:
        print(f"Ключ хостинга сохранён: {key_path}")
        print(f"Для запуска на хостинге задайте: FUNPAY_VAULT_KEY_FILE={key_path}")
    return 0


def cmd_set_hosting_key(args) -> int:
    paths = _paths(args.data_dir)
    if not os.path.isfile(paths["vault"]):
        print("Vault не найден. Сначала выполните init.", file=sys.stderr)
        return 1
    vault = vault_mod.Vault(paths["vault"])
    password = _ask_password("Мастер-пароль для привязки ключа хостинга: ")
    try:
        vault.unlock_with_password(password)
    except Exception as exc:  # noqa: BLE001
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 1
    if getattr(vault, "last_warning", ""):
        print(f"Предупреждение: {vault.last_warning}", file=sys.stderr)
    try:
        key, key_path = _key_from_args(args, paths["data_dir"])
    except Exception as exc:  # noqa: BLE001
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 1
    if key is None:
        print("Укажите --generate PATH или --key-file PATH.", file=sys.stderr)
        return 2
    try:
        vault.enable_hosting_key(key)
    except Exception as exc:  # noqa: BLE001
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 1
    print(f"Ключ хостинга привязан: {key_path}")
    print(f"Переменная окружения: FUNPAY_VAULT_KEY_FILE={key_path}")
    return 0


def cmd_remove_hosting_key(args) -> int:
    paths = _paths(args.data_dir)
    if not os.path.isfile(paths["vault"]):
        print("Vault не найден.", file=sys.stderr)
        return 1
    vault = vault_mod.Vault(paths["vault"])
    password = _ask_password("Мастер-пароль для отвязки ключа хостинга: ")
    try:
        vault.unlock_with_password(password)
    except Exception as exc:  # noqa: BLE001
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 1
    if getattr(vault, "last_warning", ""):
        print(f"Предупреждение: {vault.last_warning}", file=sys.stderr)
    if not vault.has_hosting_wrap():
        print("Ключ хостинга не настроен.")
        return 0
    try:
        vault.remove_hosting_key()
    except Exception as exc:  # noqa: BLE001
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 1
    print("Ключ хостинга отвязан от vault.")
    return 0


def cmd_status(args) -> int:
    paths = _paths(args.data_dir)
    if not os.path.isfile(paths["vault"]):
        print("Vault не настроен (используется Windows DPAPI, если доступен).")
        return 0
    vault = vault_mod.Vault(paths["vault"])
    status = vault.status()
    print(f"Vault: {paths['vault']}")
    print(f"Привязка к устройству: {'да' if status['device_binding'] else 'нет'}")
    print(f"Ключ хостинга: {'добавлен' if status['hosting_key'] else 'не добавлен'}")
    print(f"DPAPI-обёртка: {'есть' if status['dpapi_wrap'] else 'нет'}")
    if args.auto:
        try:
            env_key = vault_mod.load_hosting_key_from_env()
        except Exception as exc:  # noqa: BLE001
            print(f"Ключ хостинга из окружения: ошибка — {exc}")
            env_key = None
        if env_key is not None:
            try:
                vault.unlock_with_hosting_key(env_key)
                print("Авторасблокировка ключом хостинга: успешно")
                return 0
            except Exception as exc:  # noqa: BLE001
                print(f"Авторасблокировка ключом хостинга: ошибка — {exc}")
        if vault.try_auto_unlock():
            print("Авторасблокировка устройством: успешно")
            return 0
        print("Авторасблокировка: требуется мастер-пароль")
    return 0


def cmd_migrate(args) -> int:
    paths = _paths(args.data_dir)
    if not os.path.isfile(paths["vault"]):
        print("Vault не найден. Сначала выполните init.", file=sys.stderr)
        return 1
    vault = vault_mod.Vault(paths["vault"])
    password = _ask_password()
    try:
        vault.unlock_with_password(password)
    except Exception as exc:  # noqa: BLE001
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 1
    if getattr(vault, "last_warning", ""):
        print(f"Предупреждение: {vault.last_warning}", file=sys.stderr)
    secrets_mod.set_vault(vault)
    try:
        changed, errors = _migrate(paths)
    except Exception as exc:  # noqa: BLE001
        print(f"Ошибка миграции: {exc}", file=sys.stderr)
        return 1
    print(f"Перешифровано аккаунтов: {changed}")
    for error in errors[:10]:
        print(f"Предупреждение: {error}", file=sys.stderr)
    return 0


def cmd_change_password(args) -> int:
    paths = _paths(args.data_dir)
    if not os.path.isfile(paths["vault"]):
        print("Vault не найден.", file=sys.stderr)
        return 1
    vault = vault_mod.Vault(paths["vault"])
    old = _ask_password("Текущий мастер-пароль: ")
    try:
        vault.unlock_with_password(old)
    except Exception as exc:  # noqa: BLE001
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 1
    if getattr(vault, "last_warning", ""):
        print(f"Предупреждение: {vault.last_warning}", file=sys.stderr)
    new = _ask_new_password()
    try:
        vault.change_password(new)
    except Exception as exc:  # noqa: BLE001
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 1
    print("Мастер-пароль изменён.")
    return 0


def build_parser():
    parser = argparse.ArgumentParser(description="Управление защищённым vault FunPay")
    parser.add_argument("--data-dir", default=os.path.join(BASE_DIR, "data"),
                        help="Папка data (по умолчанию рядом с приложением)")
    sub = parser.add_subparsers(dest="command", required=True)

    init = sub.add_parser("init", help="Создать vault и мастер-пароль")
    init.add_argument("--hosting-key-file", default="", help="Готовый файл ключа хостинга")
    init.add_argument("--generate-hosting-key", default="", help="Создать новый ключ хостинга в файле")
    init.set_defaults(func=cmd_init)

    set_key = sub.add_parser("set-hosting-key", help="Привязать ключ хостинга")
    set_key.add_argument("--hosting-key-file", default="", help="Файл ключа хостинга")
    set_key.add_argument("--key-file", default="", help="Файл ключа хостинга")
    set_key.add_argument("--generate-hosting-key", default="", help="Создать новый ключ хостинга в файле")
    set_key.set_defaults(func=cmd_set_hosting_key)

    remove_key = sub.add_parser("remove-hosting-key", help="Отвязать ключ хостинга от vault")
    remove_key.set_defaults(func=cmd_remove_hosting_key)

    status = sub.add_parser("status", help="Показать состояние vault")
    status.add_argument("--auto", action="store_true", help="Проверить авторасблокировку")
    status.set_defaults(func=cmd_status)

    migrate = sub.add_parser("migrate", help="Перешифровать старые DPAPI-секреты")
    migrate.set_defaults(func=cmd_migrate)

    change = sub.add_parser("change-password", help="Сменить мастер-пароль")
    change.set_defaults(func=cmd_change_password)
    return parser


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args) or 0)
    except KeyboardInterrupt:
        print("Отменено.", file=sys.stderr)
        return 130
    except vault_mod.VaultError as exc:
        print(f"Ошибка vault: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
