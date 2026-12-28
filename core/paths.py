# -*- coding: utf-8 -*-
"""Пути приложения в обычном запуске и в собранном exe."""
import os


def resolve_base_dir(frozen: bool, executable: str, module_file: str) -> str:
    """Папка с данными: рядом с exe для собранного приложения, иначе рядом с app.py."""
    if frozen:
        return os.path.dirname(os.path.abspath(executable))
    return os.path.dirname(os.path.abspath(module_file))
