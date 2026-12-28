"""Нормализация денежных значений ELMA365 (MONEY) в копейки.

ELMA365 отдаёт денежные поля объектом ``{"cents": N, "currency": "RUB"}``.
Внутри сервиса и БД суммы хранятся целыми копейками; в рубли переводятся
только при формировании JSON-ответа (``cents / 100``).
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any

#: Ключ количества копеек в MONEY ELMA365.
CENTS_KEY = "cents"


def parse_money_cents(value: Any) -> int | None:
    """Возвращает сумму в копейках по значению MONEY ELMA365.

    Поддерживаются формы:

    * ``{"cents": N, "currency": "RUB"}`` — основная форма;
    * целое/дробное число — трактуется как рубли (запасной вариант);
    * строка с числом — как рубли;
    * ``None``, пустая строка, мусор — ``None``.
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, dict):
        return _cents_from_dict(value)
    return _rubles_to_cents(value)


def _cents_from_dict(value: dict[str, Any]) -> int | None:
    """Извлекает ``cents`` из объекта MONEY."""
    raw_cents = value.get(CENTS_KEY)
    if raw_cents is None:
        return None
    decimal = _to_decimal(raw_cents)
    if decimal is None:
        return None
    return int(decimal.to_integral_value(rounding="ROUND_HALF_UP"))


def _rubles_to_cents(value: Any) -> int | None:
    """Переводит рубли в копейки (запасная форма без ``cents``)."""
    decimal = _to_decimal(value)
    if decimal is None:
        return None
    return int(
        (decimal * Decimal(100)).to_integral_value(rounding="ROUND_HALF_UP"),
    )


def _to_decimal(value: Any) -> Decimal | None:
    """Приводит число или строку к Decimal без потери точности."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, str):
        text = value.strip().replace(",", ".")
        if not text:
            return None
        value = text
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def cents_to_rub(cents: int | None) -> float | None:
    """Переводит копейки в рубли для JSON (``None`` остаётся ``None``)."""
    if cents is None:
        return None
    return round(cents / 100.0, 2)
