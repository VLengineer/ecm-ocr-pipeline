"""Недельное окно отчёта (Europe/Moscow).

``week_start`` — понедельник отчётной недели; окно фактов — эта же неделя:
``[week_start 00:00 МСК, week_start + 7 дней 00:00 МСК)``. Запуск по
расписанию в понедельник формирует отчёт за **предыдущую** неделю, поэтому
по умолчанию ``week_start`` — понедельник прошлой недели.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from app.domain.constants import MOSCOW_TZ_NAME
from app.domain.errors import ValidationError

MOSCOW_TZ = ZoneInfo(MOSCOW_TZ_NAME)


def current_monday(now: datetime | None = None) -> date:
    """Понедельник текущей недели по Europe/Moscow."""
    moment = (now or datetime.now(timezone.utc)).astimezone(MOSCOW_TZ)
    return moment.date() - timedelta(days=moment.weekday())


def previous_monday(now: datetime | None = None) -> date:
    """Понедельник предыдущей недели по Europe/Moscow (отчётная неделя)."""
    return current_monday(now) - timedelta(days=7)


def parse_week_start(value: str | date | None, now: datetime | None = None) -> date:
    """Разбирает и валидирует ``week_start``: это должен быть понедельник.

    По умолчанию (``None``) — понедельник предыдущей недели: отчёт,
    сформированный в понедельник, покрывает завершившуюся неделю.

    Raises:
        ValidationError: неверный формат или не понедельник.
    """
    if value is None:
        return previous_monday(now)
    if isinstance(value, datetime):
        value = value.date()
    if isinstance(value, date):
        week = value
    else:
        try:
            week = date.fromisoformat(str(value).strip())
        except ValueError as error:
            raise ValidationError(
                "week_start must be YYYY-MM-DD",
            ) from error
    if week.weekday() != 0:
        raise ValidationError("week_start must be a Monday")
    return week


def week_window(week_start: date) -> tuple[datetime, datetime]:
    """Окно фактов: ``[week_start 00:00 МСК, week_start + 7 дней 00:00 МСК)``."""
    week_start_moment = datetime.combine(week_start, time.min, tzinfo=MOSCOW_TZ)
    week_end = week_start_moment + timedelta(days=7)
    return week_start_moment, week_end


def to_msk_iso(moment: datetime) -> str:
    """ISO-строка с московским смещением (как в контракте: +03:00)."""
    return moment.astimezone(MOSCOW_TZ).isoformat()
