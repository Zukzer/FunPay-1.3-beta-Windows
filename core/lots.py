# -*- coding: utf-8 -*-
"""Массовое изменение цен лотов FunPay."""
from __future__ import annotations


def adjust_lot_price(current_price, percent, mode: str = "markup") -> float:
    """Возвращает новую цену лота: наценка или скидка в процентах.

    mode: "markup" — увеличить на percent %, "discount" — уменьшить на percent %.
    """
    try:
        price = float(str(current_price).strip().replace(",", "."))
    except (TypeError, ValueError):
        raise ValueError("Текущая цена лота некорректна.") from None
    if price <= 0:
        raise ValueError("Текущая цена лота должна быть больше 0.")
    try:
        pct = float(str(percent).replace(",", "."))
    except (TypeError, ValueError):
        raise ValueError("Процент должен быть числом.") from None
    if pct < 0:
        raise ValueError("Процент не может быть отрицательным.")
    if mode == "markup":
        result = price * (1.0 + pct / 100.0)
    elif mode == "discount":
        if pct >= 100:
            raise ValueError("Скидка должна быть меньше 100%.")
        result = price * (1.0 - pct / 100.0)
    else:
        raise ValueError("Неизвестный тип изменения цены.")
    result = round(result, 2)
    if result < 0.01:
        raise ValueError("Новая цена должна быть не меньше 0.01.")
    return result


def list_user_lots(account) -> list[dict]:
    """Возвращает список лотов владельца аккаунта FunPay."""
    user_id = getattr(account, "id", None)
    if not user_id:
        raise ValueError("Не удалось определить ID аккаунта FunPay.")
    if not hasattr(account, "get_user"):
        raise ValueError("Библиотека FunPayAPI не поддерживает получение лотов.")
    profile = account.get_user(user_id)
    lots = []
    for lot in (profile.get_lots() if hasattr(profile, "get_lots") else []):
        subcategory = getattr(lot, "subcategory", None)
        try:
            price = float(getattr(lot, "price", 0) or 0)
        except (TypeError, ValueError):
            price = 0.0
        lots.append({
            "id": str(getattr(lot, "id", "")),
            "title": str(getattr(lot, "title", None) or getattr(lot, "description", "") or ""),
            "price": price,
            "category": str(getattr(subcategory, "name", "") or ""),
        })
    return lots


def apply_price_changes(account, lots, percent, mode: str = "markup") -> list[dict]:
    """Меняет цены выбранных лотов через get_lot_fields/save_lot."""
    results = []
    for lot in lots:
        lot_id = str(lot.get("id") or "").strip()
        item = {"id": lot_id, "title": str(lot.get("title") or ""), "ok": False, "error": ""}
        try:
            if not lot_id.isdigit():
                raise ValueError("ID лота должен быть числом.")
            fields = account.get_lot_fields(int(lot_id))
            old_price = float(getattr(fields, "price", 0) or 0)
            new_price = adjust_lot_price(old_price, percent, mode)
            fields.price = new_price
            account.save_lot(fields)
            item.update({"old_price": old_price, "new_price": new_price, "ok": True})
        except Exception as exc:  # noqa: BLE001
            item["error"] = str(exc)
        results.append(item)
    return results
