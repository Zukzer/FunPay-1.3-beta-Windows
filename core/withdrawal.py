# -*- coding: utf-8 -*-
"""Вывод средств FunPay: подписи, проверка суммы и форматирование баланса."""
import math

CURRENCY_LABELS = {
    "RUB": "RUB — рубли",
    "USD": "USD — доллары",
    "EUR": "EUR — евро",
}

WALLET_LABELS = {
    "QIWI": "QIWI",
    "CARD_RUB": "Банковская карта (RUB)",
    "CARD_USD": "Банковская карта (USD)",
    "CARD_EUR": "Банковская карта (EUR)",
    "YOUMONEY": "ЮMoney",
    "WEBMONEY": "WebMoney",
    "BINANCE": "Binance",
    "TRC": "TRON (TRC-20)",
}


def label_to_code(labels: dict, label: str, default: str = "") -> str:
    """Возвращает код валюты/кошелька по отображаемой подписи или сам код."""
    value = str(label or "").strip()
    for code, title in labels.items():
        if value == title or value == code:
            return code
    return default


def parse_amount(text) -> float:
    """Проверяет сумму вывода: положительное конечное число."""
    raw = str(text or "").strip().replace(" ", "").replace(",", ".")
    if not raw:
        raise ValueError("Укажите сумму вывода.")
    try:
        amount = float(raw)
    except (TypeError, ValueError):
        raise ValueError("Сумма должна быть числом, например 500 или 500.50.") from None
    if not math.isfinite(amount) or amount <= 0:
        raise ValueError("Сумма вывода должна быть больше нуля.")
    return round(amount, 2)


def validate_address(address) -> str:
    """Проверяет, что адрес кошелька заполнен."""
    value = str(address or "").strip()
    if len(value) < 4:
        raise ValueError("Укажите адрес кошелька или номер карты.")
    return value


def mask_address(address) -> str:
    """Маскирует адрес для журнала, оставляя последние 4 символа."""
    value = str(address or "").strip()
    if not value:
        return "***"
    if len(value) <= 4:
        return "*" * len(value)
    return "***" + value[-4:]


def available_for(balance, currency_code: str) -> float:
    """Доступная к выводу сумма из объекта Balance FunPayAPI."""
    attr = f"available_{str(currency_code or '').lower()}"
    try:
        value = getattr(balance, attr, None)
        if value is None:
            return 0.0
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def format_balance(balance) -> str:
    """Форматирует баланс по валютам для окна вывода средств."""
    parts = []
    for code in ("RUB", "USD", "EUR"):
        total_attr = f"total_{code.lower()}"
        available = available_for(balance, code)
        try:
            total = float(getattr(balance, total_attr, 0.0) or 0.0)
        except (TypeError, ValueError):
            total = 0.0
        if total or available:
            parts.append(f"{code}: всего {total:.2f}, доступно к выводу {available:.2f}")
    return " | ".join(parts) if parts else "Баланс пуст"


def _safe_lot_id(value):
    try:
        lot_id = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return lot_id if lot_id > 0 else None


def get_balance_with_fallback(account, preferred_lot_id=None):
    """Получает баланс FunPay, подбирая существующий ID лота.

    В FunPayAPI 1.1.0 get_balance() по умолчанию использует устаревший ID лота
    18853876, который теперь отдаёт 404. Сначала пробуем сохранённый ID, затем
    лоты из профиля пользователя и публичные лоты из доступных подкатегорий.
    Возвращает (Balance, использованный_lot_id) либо выбрасывает RuntimeError.
    """
    tried = set()
    errors = []

    def try_lot(lot_id):
        if not lot_id or lot_id in tried:
            return None
        tried.add(lot_id)
        try:
            return account.get_balance(lot_id=lot_id)
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)
            return None

    preferred = _safe_lot_id(preferred_lot_id)
    if preferred:
        balance = try_lot(preferred)
        if balance is not None:
            return balance, preferred

    user_id = _safe_lot_id(getattr(account, "id", None))
    if user_id:
        try:
            profile = account.get_user(user_id)
            lots_getter = getattr(profile, "get_lots", None)
            lots = lots_getter() if callable(lots_getter) else []
            for lot in lots or []:
                lot_id = _safe_lot_id(getattr(lot, "id", None))
                balance = try_lot(lot_id)
                if balance is not None:
                    return balance, lot_id
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    try:
        subcategories = account.get_sorted_subcategories() or {}
        attempts = 0
        for subcategory_type, mapping in subcategories.items():
            if attempts >= 12:
                break
            for subcategory_id in list((mapping or {}).keys()):
                if attempts >= 12:
                    break
                attempts += 1
                try:
                    lots = account.get_subcategory_public_lots(
                        subcategory_type, subcategory_id) or []
                except Exception as exc:  # noqa: BLE001
                    errors.append(exc)
                    continue
                for lot in lots:
                    lot_id = _safe_lot_id(getattr(lot, "id", None))
                    balance = try_lot(lot_id)
                    if balance is not None:
                        return balance, lot_id
                if lots:
                    # В подкатегории есть лоты, но get_balance не сработал —
                    # пробуем следующую подкатегорию.
                    continue
    except Exception as exc:  # noqa: BLE001
        errors.append(exc)

    last = str(errors[-1]) if errors else ""
    if "404" in last:
        raise RuntimeError(
            "FunPay вернул 404 при запросе баланса. Не найден действующий лот "
            "для проверки баланса — создайте или включите любой лот и повторите.")
    if last:
        raise RuntimeError(f"Не удалось получить баланс FunPay: {last}")
    raise RuntimeError("Не удалось получить баланс FunPay: не найден действующий лот.")
