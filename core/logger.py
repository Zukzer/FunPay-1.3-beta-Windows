# -*- coding: utf-8 -*-
"""Журнал событий: запись в data/app.log (с ротацией) и очередь для окна."""
import logging
import os
import queue
import threading

MAX_LOG_BYTES = 2 * 1024 * 1024


def archive_previous_log(log_path: str) -> str:
    """Сохраняет прошлый app.log как app.log.prev и освобождает путь для новой сессии."""
    try:
        if os.path.isfile(log_path):
            previous = log_path + ".prev"
            if os.path.exists(previous):
                os.remove(previous)
            os.replace(log_path, previous)
            return previous
    except OSError:
        pass
    return ""


class EventLog:
    """Потокобезопасный журнал с очередью сообщений для GUI."""

    _loggers: dict[str, logging.Logger] = {}
    _loggers_lock = threading.Lock()

    def __init__(self, log_path: str):
        os.makedirs(os.path.dirname(log_path), exist_ok=True)
        self.log_path = log_path
        self.queue = queue.Queue()
        key = os.path.abspath(log_path)
        with EventLog._loggers_lock:
            logger = EventLog._loggers.get(key)
            if logger is None:
                self._rotate_if_needed(log_path)
                logger = logging.getLogger(f"funpaybot.{len(EventLog._loggers)}")
                logger.setLevel(logging.INFO)
                logger.propagate = False
                handler = logging.FileHandler(log_path, encoding="utf-8")
                handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s",
                                                       datefmt="%Y-%m-%d %H:%M:%S"))
                logger.addHandler(handler)
                EventLog._loggers[key] = logger
            self._logger = logger

    @staticmethod
    def _rotate_if_needed(log_path: str):
        try:
            if os.path.isfile(log_path) and os.path.getsize(log_path) > MAX_LOG_BYTES:
                backup = log_path + ".1"
                if os.path.exists(backup):
                    os.remove(backup)
                os.replace(log_path, backup)
        except OSError:
            pass

    def log(self, message: str, level: str = "info"):
        message = str(message)
        if level == "error":
            self._logger.error(message)
            tag = "ОШИБКА"
        elif level == "warn":
            self._logger.warning(message)
            tag = "ВНИМАНИЕ"
        else:
            self._logger.info(message)
            tag = "ИНФО"
        self.queue.put(f"{tag}: {message}")

    def info(self, message: str):
        self.log(message, "info")

    def error(self, message: str):
        self.log(message, "error")

    def warn(self, message: str):
        self.log(message, "warn")

    def drain(self, limit: int = 200) -> list[str]:
        """Забирает накопленные сообщения (вызывается из GUI-потока)."""
        items = []
        while len(items) < limit:
            try:
                items.append(self.queue.get_nowait())
            except queue.Empty:
                break
        return items

    def close(self):
        """Закрывает файл журнала (нужно перед удалением папки данных)."""
        key = os.path.abspath(self.log_path)
        with EventLog._loggers_lock:
            if EventLog._loggers.pop(key, None) is None:
                return
            for handler in list(self._logger.handlers):
                try:
                    handler.close()
                except Exception:  # noqa: BLE001
                    pass
                self._logger.removeHandler(handler)
