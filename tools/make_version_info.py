# -*- coding: utf-8 -*-
"""Генерирует файл версии PyInstaller для свойств FunPay.exe."""
import os
import re
import sys

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from core.version import APP_VERSION  # noqa: E402


def version_tuple(version: str) -> tuple:
    numbers = [int(part) for part in re.findall(r"\d+", version)]
    numbers = numbers[:4] + [0] * (4 - min(len(numbers), 4))
    return tuple(numbers[:4])


def build_content() -> str:
    numbers = ", ".join(str(n) for n in version_tuple(APP_VERSION))
    return f"""VSVersionInfo(
  ffi=FixedFileInfo(
    filevers=({numbers}),
    prodvers=({numbers}),
    mask=0x3f,
    flags=0x0,
    OS=0x40004,
    fileType=0x1,
    subtype=0x0,
    date=(0, 0)
  ),
  kids=[
    StringFileInfo([
      StringTable(
        '040904B0',
        [
          StringStruct('CompanyName', 'Zukzer'),
          StringStruct('FileDescription', 'FunPay — автоматизация продаж на FunPay'),
          StringStruct('FileVersion', '{APP_VERSION}'),
          StringStruct('InternalName', 'FunPay'),
          StringStruct('LegalCopyright', '© Zukzer'),
          StringStruct('OriginalFilename', 'FunPay.exe'),
          StringStruct('ProductName', 'FunPay'),
          StringStruct('ProductVersion', '{APP_VERSION}')
        ])
    ]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
"""


def main() -> None:
    build_dir = os.path.join(BASE_DIR, "build")
    os.makedirs(build_dir, exist_ok=True)
    target = os.path.join(build_dir, "funpay_version_info.txt")
    with open(target, "w", encoding="utf-8") as f:
        f.write(build_content())
    print(f"Version info: {target} ({APP_VERSION})")


if __name__ == "__main__":
    main()
