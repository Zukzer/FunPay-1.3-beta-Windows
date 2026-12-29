# -*- coding: utf-8 -*-
"""Проверка и установка обновлений FunPay.exe через GitHub Releases."""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from dataclasses import dataclass

from .version import APP_VERSION

DEFAULT_GITHUB_REPO = "Zukzer/FunPay-1.2-beta-Windows"
GITHUB_API_BASE = "https://api.github.com"
UPDATE_HELPER_FLAG = "--apply-update"
MAX_UPDATE_BYTES = 300 * 1024 * 1024

_VERSION_PATTERN = re.compile(r"^\s*[vV]?(\d+)(?:\.(\d+))?(?:\.(\d+))?")
_GITHUB_NAME_PATTERN = re.compile(r"^[A-Za-z0-9_.-]+$")


class UpdateError(Exception):
    """Ошибка проверки или установки обновления."""


@dataclass
class UpdateInfo:
    version: str
    tag: str
    title: str
    notes: str
    release_url: str
    asset_name: str
    asset_url: str
    asset_size: int
    asset_digest: str
    checksum_url: str
    version_key: tuple


def parse_version(value) -> tuple | None:
    """Извлекает (major, minor, patch) из строки вида «1.3 beta» или «v1.3-beta»."""
    match = _VERSION_PATTERN.match(str(value or ""))
    if not match:
        return None
    parts = [int(part) if part is not None else 0 for part in match.groups()]
    return tuple(parts)


def normalize_github_repo(value: str) -> str:
    """Приводит owner/repo или ссылку GitHub к виду owner/repo."""
    raw = str(value or "").strip()
    if not raw:
        return ""
    if raw.startswith("git@github.com:"):
        raw = raw.split(":", 1)[1]
    elif "://" in raw:
        parsed = urllib.parse.urlparse(raw)
        if parsed.netloc.lower() not in ("github.com", "www.github.com"):
            raise ValueError("Ссылка должна вести на github.com.")
        raw = parsed.path
    parts = [part for part in raw.strip("/").split("/") if part]
    if len(parts) < 2:
        raise ValueError("Укажите репозиторий GitHub в формате owner/repo.")
    owner, repo = parts[0], parts[1]
    if repo.lower().endswith(".git"):
        repo = repo[:-4]
    if (not _GITHUB_NAME_PATTERN.match(owner) or not _GITHUB_NAME_PATTERN.match(repo)
            or owner in (".", "..") or repo in (".", "..")):
        raise ValueError("Некорректное имя репозитория GitHub.")
    return f"{owner}/{repo}"


def _open_url(url: str, opener=None, timeout: float = 15.0, accept: str = "application/json"):
    request = urllib.request.Request(url, headers={
        "User-Agent": f"FunPayBot/{APP_VERSION}",
        "Accept": accept,
    })
    open_func = opener or urllib.request.urlopen
    try:
        return open_func(request, timeout=timeout)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise UpdateError(
                "Репозиторий или релиз GitHub не найден. Проверьте настройку репозитория.") from exc
        if exc.code in (403, 429):
            raise UpdateError("GitHub временно ограничил частоту запросов. Попробуйте позже.") from exc
        raise UpdateError(f"GitHub вернул ошибку HTTP {exc.code}.") from exc
    except urllib.error.URLError as exc:
        raise UpdateError(f"Нет связи с GitHub: {exc.reason}") from exc
    except UpdateError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise UpdateError(f"Не удалось подключиться к GitHub: {exc}") from exc


def _read_response_bytes(url: str, opener=None, timeout: float = 15.0,
                         accept: str = "application/json", limit: int | None = None) -> bytes:
    with _open_url(url, opener=opener, timeout=timeout, accept=accept) as response:
        data = response.read(limit + 1) if limit else response.read()
    if limit and len(data) > limit:
        raise UpdateError("Ответ GitHub слишком большой.")
    return data


def _fetch_json(url: str, opener=None, timeout: float = 15.0):
    raw = _read_response_bytes(url, opener=opener, timeout=timeout,
                               accept="application/vnd.github+json")
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise UpdateError("GitHub вернул некорректный ответ.") from exc


def fetch_releases(repo: str, opener=None, timeout: float = 15.0) -> list:
    url = f"{GITHUB_API_BASE}/repos/{repo}/releases?per_page=20"
    data = _fetch_json(url, opener=opener, timeout=timeout)
    if not isinstance(data, list):
        raise UpdateError("Не удалось получить список релизов GitHub.")
    return data


def _asset_digest(asset: dict) -> str:
    digest = str(asset.get("digest") or "").strip().lower()
    if digest.startswith("sha256:"):
        digest = digest.split(":", 1)[1]
    return digest if re.fullmatch(r"[0-9a-f]{64}", digest) else ""


def select_windows_asset(release: dict) -> dict | None:
    for asset in release.get("assets") or []:
        name = str(asset.get("name") or "")
        lower = name.lower()
        if lower.startswith("funpay") and "win64" in lower and lower.endswith(".zip"):
            return asset
    return None


def find_checksum_asset(release: dict) -> dict | None:
    for asset in release.get("assets") or []:
        name = str(asset.get("name") or "").lower()
        if name in ("sha256sums.txt", "sha256sums", "checksums.txt"):
            return asset
    return None


def parse_sha256sums(text: str) -> dict:
    result = {}
    for line in str(text or "").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        match = re.match(r"^([0-9a-fA-F]{64})\s+\*?(.+?)\s*$", line)
        if not match:
            continue
        filename = os.path.basename(match.group(2).strip()).lower()
        result[filename] = match.group(1).lower()
    return result


def build_update_info(release: dict) -> UpdateInfo | None:
    if not isinstance(release, dict):
        return None
    asset = select_windows_asset(release)
    if asset is None:
        return None
    checksum_asset = find_checksum_asset(release)
    tag = str(release.get("tag_name") or "").strip()
    version = tag[1:] if tag[:1].lower() == "v" else tag
    version_key = parse_version(tag) or parse_version(version)
    if not version_key:
        return None
    title = str(release.get("name") or "").strip() or version or "Обновление"
    return UpdateInfo(
        version=version or title,
        tag=tag,
        title=title,
        notes=str(release.get("body") or "").strip(),
        release_url=str(release.get("html_url") or "").strip(),
        asset_name=str(asset.get("name") or "").strip(),
        asset_url=str(asset.get("browser_download_url") or "").strip(),
        asset_size=int(asset.get("size") or 0),
        asset_digest=_asset_digest(asset),
        checksum_url=(str(checksum_asset.get("browser_download_url") or "").strip()
                      if checksum_asset else ""),
        version_key=tuple(version_key),
    )


def find_available_update(releases: list, current_version: str = APP_VERSION) -> UpdateInfo | None:
    current_key = parse_version(current_version) or (0, 0, 0)
    best_info = None
    best_sort = None
    for release in releases or []:
        if not isinstance(release, dict) or release.get("draft"):
            continue
        info = build_update_info(release)
        if info is None or info.version_key <= current_key:
            continue
        published = str(release.get("published_at") or release.get("created_at") or "")
        sort_key = (info.version_key, 0 if release.get("prerelease") else 1, published)
        if best_sort is None or sort_key > best_sort:
            best_sort = sort_key
            best_info = info
    return best_info


def check_for_update(repo: str, current_version: str = APP_VERSION,
                     opener=None, timeout: float = 15.0) -> UpdateInfo | None:
    try:
        normalized = normalize_github_repo(repo)
    except ValueError as exc:
        raise UpdateError(str(exc)) from exc
    if not normalized:
        raise UpdateError("Не указан репозиторий GitHub для проверки обновлений.")
    releases = fetch_releases(normalized, opener=opener, timeout=timeout)
    return find_available_update(releases, current_version)


def sha256_file(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _download_file(url: str, destination: str, opener=None,
                   timeout: float = 60.0, max_bytes: int = MAX_UPDATE_BYTES,
                   progress=None, expected_size: int = 0) -> int:
    parsed = urllib.parse.urlparse(str(url or ""))
    if parsed.scheme.lower() != "https" or not parsed.netloc:
        raise UpdateError("Ссылка на архив обновления должна быть HTTPS.")
    temp_path = destination + ".part"
    total = 0
    try:
        with _open_url(url, opener=opener, timeout=timeout,
                       accept="application/octet-stream") as response, open(temp_path, "wb") as f:
            while True:
                chunk = response.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    raise UpdateError("Архив обновления слишком большой.")
                f.write(chunk)
                if progress is not None:
                    try:
                        progress(total, expected_size)
                    except Exception:  # noqa: BLE001
                        pass
        os.replace(temp_path, destination)
        if progress is not None:
            try:
                progress(total, expected_size or total)
            except Exception:  # noqa: BLE001
                pass
        return total
    except Exception:
        try:
            if os.path.exists(temp_path):
                os.remove(temp_path)
        except OSError:
            pass
        raise


def _cleanup_update_dir(updates_dir: str) -> None:
    try:
        for name in os.listdir(updates_dir):
            if not name.startswith("FunPay-"):
                continue
            if name.endswith((".zip", ".part", "-new.exe")):
                path = os.path.join(updates_dir, name)
                if os.path.isfile(path):
                    try:
                        os.remove(path)
                    except OSError:
                        pass
    except OSError:
        pass


def prepare_update(info: UpdateInfo, updates_dir: str, opener=None,
                   timeout: float = 60.0, progress=None) -> str:
    """Скачивает архив обновления, проверяет SHA-256 и возвращает путь к новому exe."""
    if not info or not info.asset_url:
        raise UpdateError("В релизе нет ссылки на архив обновления.")
    os.makedirs(updates_dir, exist_ok=True)
    _cleanup_update_dir(updates_dir)
    safe_version = re.sub(r"[^A-Za-z0-9._-]+", "_", info.version) or "new"
    zip_path = os.path.join(updates_dir, f"FunPay-{safe_version}-win64.zip")

    digest = str(info.asset_digest or "").strip().lower()
    checksum_expected = ""
    if info.checksum_url:
        try:
            raw = _read_response_bytes(
                info.checksum_url, opener=opener, timeout=timeout,
                accept="text/plain", limit=1024 * 1024)
            sums = parse_sha256sums(raw.decode("utf-8", errors="replace"))
            checksum_expected = sums.get(info.asset_name.lower(), "")
        except UpdateError:
            if not digest:
                raise
    if digest and checksum_expected and digest != checksum_expected:
        raise UpdateError("Контрольные суммы релиза не совпадают. Обновление отменено.")
    expected = digest or checksum_expected
    if not expected:
        raise UpdateError("В релизе нет SHA-256 для архива обновления. Установка отменена.")

    _download_file(info.asset_url, zip_path, opener=opener, timeout=timeout,
                   progress=progress, expected_size=info.asset_size)
    actual = sha256_file(zip_path)
    if actual.lower() != expected.lower():
        try:
            os.remove(zip_path)
        except OSError:
            pass
        raise UpdateError("Контрольная сумма загруженного архива не совпала. Обновление отменено.")

    staged_exe = os.path.join(updates_dir, f"FunPay-{safe_version}-new.exe")
    temp_exe = staged_exe + ".part"
    try:
        with zipfile.ZipFile(zip_path) as zf:
            entries = [item for item in zf.infolist()
                       if not item.is_dir() and os.path.basename(item.filename).lower() == "funpay.exe"]
            if not entries:
                raise UpdateError("В архиве обновления не найден FunPay.exe.")
            if len(entries) > 1:
                raise UpdateError("В архиве обновления несколько FunPay.exe — установка отменена.")
            entry = entries[0]
            if entry.file_size <= 0 or entry.file_size > MAX_UPDATE_BYTES:
                raise UpdateError("Некорректный размер FunPay.exe в архиве обновления.")
            with zf.open(entry) as source, open(temp_exe, "wb") as target:
                shutil.copyfileobj(source, target, length=1024 * 1024)
        with open(temp_exe, "rb") as f:
            if f.read(2) != b"MZ":
                raise UpdateError("Файл обновления не является исполняемым файлом Windows.")
        os.replace(temp_exe, staged_exe)
    except zipfile.BadZipFile as exc:
        raise UpdateError("Архив обновления повреждён.") from exc
    except UpdateError:
        try:
            if os.path.exists(temp_exe):
                os.remove(temp_exe)
        except OSError:
            pass
        raise
    except Exception as exc:  # noqa: BLE001
        try:
            if os.path.exists(temp_exe):
                os.remove(temp_exe)
        except OSError:
            pass
        raise UpdateError(f"Не удалось распаковать обновление: {exc}") from exc
    try:
        os.remove(zip_path)
    except OSError:
        pass
    return staged_exe


def _process_alive(pid: int) -> bool:
    if sys.platform == "win32":
        import ctypes
        process_synchronize = 0x00100000
        kernel32 = ctypes.windll.kernel32
        kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        kernel32.WaitForSingleObject.restype = ctypes.c_uint32
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle.restype = ctypes.c_int
        handle = kernel32.OpenProcess(process_synchronize, 0, int(pid))
        if not handle:
            return False
        try:
            wait_result = kernel32.WaitForSingleObject(handle, 0)
            return wait_result != 0
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(int(pid), 0)
        return True
    except OSError:
        return False


def wait_for_process_exit(pid: int | None, timeout: float = 60.0, poll: float = 0.2) -> bool:
    if not pid:
        return True
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not _process_alive(int(pid)):
            return True
        time.sleep(poll)
    return not _process_alive(int(pid))


def parse_apply_update_args(argv) -> tuple[int, str] | None:
    args = list(argv or [])
    if UPDATE_HELPER_FLAG not in args:
        return None
    index = args.index(UPDATE_HELPER_FLAG)
    if len(args) < index + 3:
        raise ValueError("Недостаточно аргументов для установки обновления.")
    try:
        old_pid = int(args[index + 1])
    except (TypeError, ValueError) as exc:
        raise ValueError("Некорректный идентификатор старого процесса.") from exc
    target_exe = str(args[index + 2]).strip()
    if not target_exe:
        raise ValueError("Не указан путь к FunPay.exe.")
    return old_pid, target_exe


def launch_update_helper(staged_exe: str, target_exe: str, old_pid: int) -> None:
    staged_exe = os.path.abspath(staged_exe)
    target_exe = os.path.abspath(target_exe)
    if not os.path.isfile(staged_exe):
        raise UpdateError("Файл обновления не найден.")
    target_dir = os.path.dirname(target_exe)
    if not os.path.isdir(target_dir):
        raise UpdateError("Папка приложения не найдена.")
    flags = 0
    if sys.platform == "win32":
        flags = (getattr(subprocess, "DETACHED_PROCESS", 0)
                 | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
    try:
        subprocess.Popen(
            [staged_exe, UPDATE_HELPER_FLAG, str(int(old_pid)), target_exe],
            cwd=target_dir, close_fds=True, creationflags=flags,
        )
    except Exception as exc:  # noqa: BLE001
        raise UpdateError(f"Не удалось запустить установщик обновления: {exc}") from exc


def write_health_marker(app_dir: str, version: str) -> None:
    """Отмечает успешный запуск приложения для отката обновления."""
    try:
        data_dir = os.path.join(app_dir, "data")
        os.makedirs(data_dir, exist_ok=True)
        with open(os.path.join(data_dir, "update_ok.json"), "w", encoding="utf-8") as f:
            json.dump({"version": version, "time": time.time()}, f, ensure_ascii=False)
    except OSError:
        pass


def _wait_for_update_health(marker_path: str, process=None, timeout: float = 60.0) -> bool:
    deadline = time.time() + max(0.0, timeout)
    while time.time() < deadline:
        if os.path.isfile(marker_path):
            return True
        if process is not None:
            try:
                if process.poll() is not None:
                    return False
            except Exception:  # noqa: BLE001
                pass
        time.sleep(0.5)
    return os.path.isfile(marker_path)


def apply_update(staged_exe: str, target_exe: str, old_pid=None,
                 wait_timeout: float = 60.0, launch: bool = True,
                 health_timeout: float = 60.0) -> bool:
    """Заменяет старый exe новым после выхода старого процесса и запускает его."""
    staged_exe = os.path.abspath(staged_exe)
    target_exe = os.path.abspath(target_exe)
    if not os.path.isfile(staged_exe):
        raise UpdateError("Файл обновления не найден.")
    target_dir = os.path.dirname(target_exe)
    if not os.path.isdir(target_dir):
        raise UpdateError("Папка приложения не найдена.")
    if old_pid and not wait_for_process_exit(int(old_pid), timeout=wait_timeout):
        raise UpdateError("Старая версия приложения не завершилась. Обновление отменено.")

    backup_path = ""
    if os.path.isfile(target_exe):
        try:
            backup_dir = os.path.join(target_dir, "data", "backups")
            os.makedirs(backup_dir, exist_ok=True)
            backup_path = os.path.join(backup_dir, "FunPay-before-update.exe")
            shutil.copy2(target_exe, backup_path)
        except OSError:
            backup_path = ""

    temp_target = target_exe + ".new"
    last_error = None
    for _ in range(50):
        try:
            shutil.copy2(staged_exe, temp_target)
            last_error = None
            break
        except OSError as exc:
            last_error = exc
            time.sleep(0.2)
    if last_error is not None:
        try:
            if os.path.exists(temp_target):
                os.remove(temp_target)
        except OSError:
            pass
        raise UpdateError(f"Не удалось подготовить новый FunPay.exe: {last_error}")
    try:
        os.replace(temp_target, target_exe)
    except Exception as exc:  # noqa: BLE001
        try:
            if os.path.exists(temp_target):
                os.remove(temp_target)
        except OSError:
            pass
        raise UpdateError(f"Не удалось заменить FunPay.exe: {exc}") from exc

    if launch:
        marker_path = os.path.join(target_dir, "data", "update_ok.json")
        try:
            if os.path.exists(marker_path):
                os.remove(marker_path)
        except OSError:
            pass
        proc = None
        try:
            flags = 0
            if sys.platform == "win32":
                flags = (getattr(subprocess, "DETACHED_PROCESS", 0)
                         | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
            proc = subprocess.Popen([target_exe], cwd=target_dir, close_fds=True, creationflags=flags)
        except Exception as exc:  # noqa: BLE001
            if backup_path and os.path.isfile(backup_path):
                try:
                    shutil.copy2(backup_path, target_exe)
                except OSError:
                    pass
            raise UpdateError(f"Не удалось запустить новую версию: {exc}") from exc
        if health_timeout and not _wait_for_update_health(marker_path, proc, health_timeout):
            try:
                if proc is not None and proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=5)
                    except Exception:  # noqa: BLE001
                        proc.kill()
            except Exception:  # noqa: BLE001
                pass
            if backup_path and os.path.isfile(backup_path):
                try:
                    shutil.copy2(backup_path, target_exe)
                    if sys.platform == "win32":
                        flags = (getattr(subprocess, "DETACHED_PROCESS", 0)
                                 | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
                    else:
                        flags = 0
                    subprocess.Popen([target_exe], cwd=target_dir, close_fds=True,
                                     creationflags=flags)
                    raise UpdateError(
                        "Новая версия не запустилась — восстановлена предыдущая версия.")
                except UpdateError:
                    raise
                except Exception:  # noqa: BLE001
                    pass
            raise UpdateError("Новая версия не запустилась, резервная копия не найдена.")
    return True


def write_update_log(target_exe: str, message: str) -> None:
    try:
        base_dir = os.path.dirname(os.path.abspath(target_exe)) if target_exe else os.getcwd()
        log_dir = os.path.join(base_dir, "data")
        os.makedirs(log_dir, exist_ok=True)
        with open(os.path.join(log_dir, "updater.log"), "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {message}\n")
    except Exception:  # noqa: BLE001
        pass
