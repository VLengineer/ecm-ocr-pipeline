"""Разбор дат ELMA365.

ELMA365 отдаёт ISO-8601 с наносекундами (``...896027663Z``) — ``fromisoformat``
в Python не принимает больше 6 знаков дробной части, поэтому дробная часть
обрезается до микросекунд. Время всегда приводится к UTC.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone

#: ISO-время с произвольной дробной частью и суффиксом Z.
_ISO_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}:\d{2})(?:\.(\d+))?(Z|[+-]\d{2}:?\d{2})?$",
)

#: Сколько знаков дробной части оставляем (микросекунды).
_MAX_FRACTION_DIGITS = 6


def parse_elma_datetime(value: object) -> datetime | None:
    """Разбирает дату/время ELMA365 в aware ``datetime`` UTC.

    Возвращает ``None`` для пустых и нераспознанных значений: одно битое
    поле не должно ронять сборку всего отчёта.
    """
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc) if value.tzinfo else value.replace(
            tzinfo=timezone.utc,
        )
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    match = _ISO_RE.match(text)
    if match is None:
        return None
    date_part, time_part, fraction, zone = match.groups()
    fraction = (fraction or "")[:_MAX_FRACTION_DIGITS]
    if fraction:
        normalized = f"{date_part}T{time_part}.{fraction.ljust(6, '0')}"
    else:
        normalized = f"{date_part}T{time_part}"
    if zone and zone != "Z":
        if len(zone) == 5:  # +0300 -> +03:00
            zone = f"{zone[:3]}:{zone[3:]}"
        normalized = f"{normalized}{zone}"
    else:
        normalized = f"{normalized}+00:00"
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    return parsed.astimezone(timezone.utc)


def iso_or_none(value: datetime | None) -> str | None:
    """ISO-строка для JSON; ``None`` остаётся ``None``."""
    if value is None:
        return None
    return value.isoformat()
