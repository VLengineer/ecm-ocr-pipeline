"""Период отчёта по успешно закрытым сделкам (Europe/Moscow).

Период задаётся парой дат ``period_from`` / ``period_to`` включительно.
Виджет присылает их как строки ``YYYY-MM-DD``; сервис проверяет формат и
порядок. Ключ периода — ``from_to`` (например, ``2026-01-01_2026-12-31``).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from app.domain.constants import MOSCOW_TZ_NAME
from app.domain.errors import ValidationError

MOSCOW_TZ = ZoneInfo(MOSCOW_TZ_NAME)

#: Ошибка формата даты периода.
_DATE_FORMAT_ERROR = "period dates must be YYYY-MM-DD"
#: Ошибка порядка дат.
_DATE_ORDER_ERROR = "period_from must be earlier than or equal to period_to"


@dataclass(frozen=True, slots=True)
class Period:
    """Период отчёта: даты включительно и границы в UTC."""

    date_from: date
    date_to: date

    @property
    def key(self) -> str:
        """Ключ периода для хранения и запросов."""
        return f"{self.date_from.isoformat()}_{self.date_to.isoformat()}"

    def contains(self, moment: datetime | None) -> bool:
        """Попадает ли момент (UTC) в период (по Москве, включительно)."""
        if moment is None:
            return False
        local = moment.astimezone(MOSCOW_TZ).date()
        return self.date_from <= local <= self.date_to

    @property
    def start_utc(self) -> datetime:
        """Начало периода: ``date_from 00:00 МСК`` в UTC."""
        return datetime.combine(self.date_from, time.min, tzinfo=MOSCOW_TZ).astimezone(
            timezone.utc,
        )

    @property
    def end_utc(self) -> datetime:
        """Конец периода: ``date_to 24:00 МСК`` (исключительно) в UTC."""
        next_day = datetime.combine(
            self.date_to + timedelta(days=1),
            time.min,
            tzinfo=MOSCOW_TZ,
        )
        return next_day.astimezone(timezone.utc)


def parse_period(
    raw_from: str | date | None,
    raw_to: str | date | None,
    *,
    now: datetime | None = None,
) -> Period:
    """Разбирает и валидирует период; пустые даты — текущий год по Москве.

    Raises:
        ValidationError: неверный формат даты или ``from > to``.
    """
    moment = (now or datetime.now(timezone.utc)).astimezone(MOSCOW_TZ)
    default_year = moment.year
    date_from = _parse_date(raw_from, default_year, is_end=False)
    date_to = _parse_date(raw_to, default_year, is_end=True)
    if date_from > date_to:
        raise ValidationError(_DATE_ORDER_ERROR)
    return Period(date_from=date_from, date_to=date_to)


def _parse_date(value: str | date | None, year: int, *, is_end: bool) -> date:
    """Одна граница периода; по умолчанию — начало/конец текущего года."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return date(year, 12, 31) if is_end else date(year, 1, 1)
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value).strip())
    except ValueError as error:
        raise ValidationError(_DATE_FORMAT_ERROR) from error


def period_key(raw_from: str | date | None, raw_to: str | date | None) -> str:
    """Ключ периода из сырых границ (пустые — текущий год)."""
    return parse_period(raw_from, raw_to).key


__all__ = ["Period", "parse_period", "period_key"]
