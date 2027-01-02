# -*- coding: utf-8 -*-
"""Собирает release-архивы для GitHub: win64 (exe) и исходники, а также SHA256SUMS.txt."""
import hashlib
import os
import zipfile

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VERSION_SLUG = "1.6-beta"
RELEASE_DIR = os.path.join(BASE_DIR, "release")
WIN_ZIP_NAME = f"FunPay-{VERSION_SLUG}-win64.zip"
SOURCE_ZIP_NAME = f"FunPay-{VERSION_SLUG}-source.zip"
SOURCE_ROOT = f"FunPay-{VERSION_SLUG}-source"
WIN_ROOT = f"FunPay-{VERSION_SLUG}"


def sha256_file(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def add_file(zf: zipfile.ZipFile, relative_path: str, arcname: str) -> None:
    full_path = os.path.join(BASE_DIR, relative_path)
    if not os.path.isfile(full_path):
        raise FileNotFoundError(relative_path)
    zf.write(full_path, arcname)


def add_screenshots(zf: zipfile.ZipFile, target_root: str) -> None:
    screenshots_dir = os.path.join(BASE_DIR, "assets", "screenshots")
    if not os.path.isdir(screenshots_dir):
        return
    for entry in sorted(os.listdir(screenshots_dir)):
        if entry.lower().endswith((".png", ".jpg", ".jpeg")):
            relative_path = f"assets/screenshots/{entry}"
            add_file(zf, relative_path, f"{target_root}/{relative_path}")


def build_win_zip(exe_path: str, target: str) -> None:
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        zf.write(exe_path, f"{WIN_ROOT}/FunPay.exe")
        add_file(zf, "README.md", f"{WIN_ROOT}/README.md")
        add_screenshots(zf, WIN_ROOT)


def build_source_zip(target: str) -> None:
    root_files = [
        ".gitignore",
        "README.md",
        "requirements.txt",
        "app.py",
        "install.bat",
        "start.bat",
        "build_exe.bat",
        "FunPay.spec",
        "assets/funpay.ico",
        ".github/workflows/tests.yml",
        "tools/make_icon.py",
        "tools/make_version_info.py",
        "tools/package_release.py",
        "tools/vault_cli.py",
    ]
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for relative_path in root_files:
            add_file(zf, relative_path, f"{SOURCE_ROOT}/{relative_path}")
        for folder in ("core", "tests"):
            folder_path = os.path.join(BASE_DIR, folder)
            for entry in sorted(os.listdir(folder_path)):
                if entry.endswith(".py") and os.path.isfile(os.path.join(folder_path, entry)):
                    add_file(zf, f"{folder}/{entry}", f"{SOURCE_ROOT}/{folder}/{entry}")
        add_screenshots(zf, SOURCE_ROOT)


def main() -> None:
    exe_path = os.path.join(BASE_DIR, "dist", "FunPay.exe")
    if not os.path.isfile(exe_path):
        raise SystemExit("Сначала соберите dist/FunPay.exe (build_exe.bat).")
    os.makedirs(RELEASE_DIR, exist_ok=True)
    win_zip = os.path.join(RELEASE_DIR, WIN_ZIP_NAME)
    source_zip = os.path.join(RELEASE_DIR, SOURCE_ZIP_NAME)
    build_win_zip(exe_path, win_zip)
    build_source_zip(source_zip)

    checksums = [
        (sha256_file(win_zip), WIN_ZIP_NAME),
        (sha256_file(source_zip), SOURCE_ZIP_NAME),
    ]
    checksums_path = os.path.join(RELEASE_DIR, "SHA256SUMS.txt")
    with open(checksums_path, "w", encoding="utf-8", newline="\n") as f:
        for digest, name in checksums:
            f.write(f"{digest}  {name}\n")

    for digest, name in checksums:
        size = os.path.getsize(os.path.join(RELEASE_DIR, name))
        print(f"{name}: {size} байт, SHA-256 {digest}")
    print(f"Готово: {RELEASE_DIR}")


if __name__ == "__main__":
    main()
