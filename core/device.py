# -*- coding: utf-8 -*-
"""Привязка ключей к компьютеру, Windows и загрузке."""
import ctypes
import functools
import hashlib
import os
import platform
import sys
import time


def _win_machine_guid() -> str:
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography") as key:
            value, _ = winreg.QueryValueEx(key, "MachineGuid")
            return str(value or "")
    except Exception:  # noqa: BLE001
        return ""


def _windows_system_drive() -> str:
    drive = os.environ.get("SystemDrive", "").strip()
    if drive:
        return drive if drive.endswith("\\") else drive + "\\"
    return "C:\\"


def _win_volume_serial() -> str:
    try:
        serial = ctypes.c_uint32(0)
        ok = ctypes.windll.kernel32.GetVolumeInformationW(
            _windows_system_drive(), None, 0, ctypes.byref(serial), None, None, None, 0)
        return f"{serial.value:08x}" if ok else ""
    except Exception:  # noqa: BLE001
        return ""


def _win_smbios_uuid() -> str:
    try:
        kernel32 = ctypes.windll.kernel32
        kernel32.GetSystemFirmwareTable.argtypes = [
            ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32]
        kernel32.GetSystemFirmwareTable.restype = ctypes.c_uint32
        provider = 0x52534D42  # 'RSMB'
        size = kernel32.GetSystemFirmwareTable(provider, 0, None, 0)
        if size <= 0:
            return ""
        buf = ctypes.create_string_buffer(size)
        got = kernel32.GetSystemFirmwareTable(provider, 0, buf, size)
        data = bytes(buf.raw[:got])
        if len(data) < 8:
            return ""
        table_len = int.from_bytes(data[4:8], "little")
        table = data[8:8 + table_len]
        i = 0
        while i + 4 <= len(table):
            stype = table[i]
            slen = table[i + 1]
            if slen < 4 or i + slen > len(table):
                break
            if stype == 1 and slen >= 0x19:
                raw_uuid = table[i + 8:i + 24]
                if raw_uuid not in (b"\x00" * 16, b"\xff" * 16):
                    return raw_uuid.hex()
            j = i + slen
            while j + 1 < len(table) and not (table[j] == 0 and table[j + 1] == 0):
                j += 1
            i = j + 2
    except Exception:  # noqa: BLE001
        pass
    return ""


def _win_boot_identifier() -> str:
    """Уникальный GUID текущей загрузки Windows (SystemBootEnvironmentInformation)."""
    try:
        class _BootEnvironment(ctypes.Structure):
            _fields_ = [
                ("BootIdentifier", ctypes.c_byte * 16),
                ("FirmwareType", ctypes.c_uint),
                ("BootFlags", ctypes.c_ulonglong),
            ]

        ntdll = ctypes.windll.ntdll
        ntdll.NtQuerySystemInformation.argtypes = [
            ctypes.c_ulong, ctypes.c_void_p, ctypes.c_ulong,
            ctypes.POINTER(ctypes.c_ulong)]
        ntdll.NtQuerySystemInformation.restype = ctypes.c_long
        info = _BootEnvironment()
        returned = ctypes.c_ulong(0)
        status = ntdll.NtQuerySystemInformation(
            90, ctypes.byref(info), ctypes.sizeof(info), ctypes.byref(returned))
        if status == 0 and any(info.BootIdentifier):
            return bytes(info.BootIdentifier).hex()
    except Exception:  # noqa: BLE001
        pass
    return ""


def _win_boot_time() -> str:
    """Время загрузки Windows в FILETIME — резерв, если GUID загрузки недоступен."""
    try:
        class _TimeOfDay(ctypes.Structure):
            _fields_ = [
                ("BootTime", ctypes.c_longlong),
                ("CurrentTime", ctypes.c_longlong),
                ("TimeZoneBias", ctypes.c_longlong),
                ("TimeZoneId", ctypes.c_ulong),
                ("Reserved", ctypes.c_ulong),
                ("BootTimeBias", ctypes.c_ulonglong),
                ("SleepTimeBias", ctypes.c_ulonglong),
            ]

        ntdll = ctypes.windll.ntdll
        ntdll.NtQuerySystemInformation.argtypes = [
            ctypes.c_ulong, ctypes.c_void_p, ctypes.c_ulong,
            ctypes.POINTER(ctypes.c_ulong)]
        ntdll.NtQuerySystemInformation.restype = ctypes.c_long
        info = _TimeOfDay()
        returned = ctypes.c_ulong(0)
        status = ntdll.NtQuerySystemInformation(
            3, ctypes.byref(info), ctypes.sizeof(info), ctypes.byref(returned))
        if status == 0 and info.BootTime > 0:
            return str(int(info.BootTime))
    except Exception:  # noqa: BLE001
        pass
    return ""


def _linux_file(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            return f.read().strip()
    except OSError:
        return ""


def _collect_parts() -> list[str]:
    parts = [sys.platform]
    if sys.platform == "win32":
        parts.extend([
            _win_machine_guid(),
            _win_volume_serial(),
            _win_smbios_uuid(),
        ])
    elif sys.platform.startswith("linux"):
        parts.extend([
            _linux_file("/etc/machine-id"),
            _linux_file("/sys/class/dmi/id/product_uuid"),
            _linux_file("/sys/class/dmi/id/board_serial"),
        ])
    else:
        parts.append(platform.node())
    stable = [p for p in parts if p]
    if len(stable) <= 1:
        # Если стабильные идентификаторы недоступны, хотя бы различаем машины по имени.
        name = platform.node()
        if name:
            stable.append(name)
    return stable


@functools.lru_cache(maxsize=1)
def device_fingerprint() -> str:
    """Хеш стабильных идентификаторов ОС и оборудования (без учётной записи пользователя)."""
    material = "funpay-device-v3|" + "|".join(_collect_parts())
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


_FALLBACK_BOOT_ID = f"fallback:{platform.node()}:{int(time.time())}"


def boot_id() -> str:
    """Идентификатор текущей загрузки ОС (меняется после перезагрузки)."""
    if sys.platform == "win32":
        identifier = _win_boot_identifier()
        if identifier:
            return "win:" + identifier
        boot_time = _win_boot_time()
        if boot_time:
            return "winft:" + boot_time
        try:
            kernel32 = ctypes.windll.kernel32
            kernel32.GetTickCount64.restype = ctypes.c_ulonglong
            ticks = int(kernel32.GetTickCount64())
            boot_epoch = time.time() - ticks / 1000.0
            return f"winticks:{int(round(boot_epoch))}"
        except Exception:  # noqa: BLE001
            pass
    if sys.platform.startswith("linux"):
        for line in _linux_file("/proc/stat").splitlines():
            if line.startswith("btime "):
                return "linux:" + line.split()[1]
    return _FALLBACK_BOOT_ID
