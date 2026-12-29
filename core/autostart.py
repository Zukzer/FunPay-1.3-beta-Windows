# -*- coding: utf-8 -*-
"""Автозапуск с Windows и защита от второго экземпляра приложения."""
import os
import sys

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE_NAME = "FunPayBot"
MUTEX_NAME = os.environ.get("FUNPAY_MUTEX_NAME") or "Local\\FunPayBot_1_0_beta"

_single_mutex = None


def build_autostart_command(app_path: str, python_exe: str | None = None) -> str:
    """Формирует команду запуска для реестра (pythonw без чёрного окна, если он есть)."""
    path = os.path.abspath(app_path)
    if path.lower().endswith(".exe"):
        return f'"{path}"'
    exe = python_exe or sys.executable
    if exe.lower().endswith("python.exe"):
        candidate = os.path.join(os.path.dirname(exe), "pythonw.exe")
        if os.path.exists(candidate):
            exe = candidate
    return f'"{exe}" "{path}"'


def is_autostart_enabled() -> bool:
    if sys.platform != "win32":
        return False
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            winreg.QueryValueEx(key, VALUE_NAME)
            return True
    except OSError:
        return False


def set_autostart(enabled: bool, app_path: str) -> tuple[bool, str]:
    """Включает или выключает автозапуск в HKCU. Возвращает (успех, текст ошибки)."""
    if sys.platform != "win32":
        return False, "Автозапуск поддерживается только в Windows."
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            if enabled:
                winreg.SetValueEx(key, VALUE_NAME, 0, winreg.REG_SZ,
                                  build_autostart_command(app_path))
            else:
                try:
                    winreg.DeleteValue(key, VALUE_NAME)
                except FileNotFoundError:
                    pass
        return True, ""
    except OSError as exc:
        return False, str(exc)


def acquire_single_instance(name: str = MUTEX_NAME) -> bool:
    """Не даёт запустить второй экземпляр на Windows. Возвращает True, если можно работать."""
    global _single_mutex
    if sys.platform != "win32":
        return True
    import ctypes
    kernel32 = ctypes.windll.kernel32
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    handle = kernel32.CreateMutexW(None, False, name)
    if not handle:
        return True
    ERROR_ALREADY_EXISTS = 183
    if kernel32.GetLastError() == ERROR_ALREADY_EXISTS:
        kernel32.CloseHandle(handle)
        return False
    _single_mutex = handle
    return True
