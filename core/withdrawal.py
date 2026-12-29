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
