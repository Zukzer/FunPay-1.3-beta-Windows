# -*- coding: utf-8 -*-
"""ZIP-резервная копия склада (accounts.db + vault.json) и её чтение."""
import os
import zipfile

DB_NAME = "accounts.db"
VAULT_NAME = "vault.json"


def create_backup_zip(target_path: str, db_path: str, vault_path: str | None = None) -> list[str]:
    """Создаёт ZIP с базой склада и vault.json (если есть). Возвращает список файлов."""
    if not db_path or not os.path.isfile(db_path):
        raise FileNotFoundError("База склада accounts.db не найдена.")
    included = []
    with zipfile.ZipFile(target_path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.write(db_path, DB_NAME)
        included.append(DB_NAME)
        if vault_path and os.path.isfile(vault_path):
            zf.write(vault_path, VAULT_NAME)
            included.append(VAULT_NAME)
    return included


def read_backup_zip(source_path: str) -> dict:
    """Проверяет и читает ZIP склада. Возвращает {'accounts.db': bytes, 'vault.json': bytes|None}."""
    with zipfile.ZipFile(source_path, "r") as zf:
        names = set(zf.namelist())
        if DB_NAME not in names:
            raise ValueError("В архиве нет accounts.db — это не резервная копия склада.")
        db_bytes = zf.read(DB_NAME)
        if not db_bytes.startswith(b"SQLite format 3\x00"):
            raise ValueError("Файл accounts.db в архиве повреждён или не является базой SQLite.")
        vault_bytes = zf.read(VAULT_NAME) if VAULT_NAME in names else None
    return {DB_NAME: db_bytes, VAULT_NAME: vault_bytes}
