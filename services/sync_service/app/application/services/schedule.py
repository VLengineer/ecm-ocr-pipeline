"""
Расчёт момента суточного прогона сверки.

Сверка запускается не по интервалу, а в фиксированное время суток
(``SYNC_SCHEDULE_TIME`` в поясе ``SYNC_SCHEDULE_TZ``). Так GPU занят ночью и
свободен днём для ``analyzis_corr`` и поиска: часовая сверка ставила пачки
круглосуточно и конкурировала с ними.

Расчёт вынесен из раннера в чистую функцию: расписание — источник тонких
ошибок (переход через полночь, переход на летнее время), и его нужно
проверять тестами без запуска сервиса и без ожидания реального времени.
"""

from __future__ import annotations

from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

#: Пояс по умолчанию, если в конфиге не задан.
DEFAULT_TIMEZONE = "Europe/Moscow"


def parse_schedule(schedule_time: str) -> tuple[int, int]:
    """Разбирает ``HH:MM`` в пару ``(час, минута)``.

    Args:
        schedule_time: Время в формате ``HH:MM`` (например, ``"20:00"``).

    Returns:
        Кортеж ``(hour, minute)``.

    Raises:
        ValueError: если формат не ``HH:MM`` или значения вне допустимых границ.
            Ошибка не маскируется: неверное расписание означает, что сверка
            не запустится никогда, и об этом нужно узнать при старте сервиса,
            а не по отсутствию задач через сутки.
    """
    parts = schedule_time.strip().split(":")
    if len(parts) != 2:
        raise ValueError(f"SYNC_SCHEDULE_TIME должен быть в формате HH:MM, получено: {schedule_time!r}")
    try:
        hour, minute = int(parts[0]), int(parts[1])
    except ValueError as error:
        raise ValueError(
            f"SYNC_SCHEDULE_TIME содержит не числа: {schedule_time!r}"
        ) from error
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError(f"SYNC_SCHEDULE_TIME вне диапазона 00:00..23:59: {schedule_time!r}")
    return hour, minute


def resolve_timezone(name: str) -> ZoneInfo:
    """Возвращает часовой пояс по IANA-имени.

    Raises:
        ValueError: если пояс неизвестен. Молча подставлять UTC нельзя: сдвиг
            на несколько часов незаметно перенёс бы ночной прогон на рабочее
            время.
    """
    try:
        return ZoneInfo(name)
    except Exception as error:  # noqa: BLE001 — ZoneInfoNotFoundError недоступен без tzdata
        raise ValueError(f"Неизвестный часовой пояс SYNC_SCHEDULE_TZ: {name!r}") from error


def next_run_at(
    now: datetime,
    hour: int,
    minute: int,
    tz: ZoneInfo,
) -> datetime:
    """Ближайший момент ``hour:minute`` в поясе ``tz``, строго позже ``now``.

    Если сегодняшнее время уже прошло (или наступило ровно сейчас), берётся
    следующий день. Дата следующего дня вычисляется календарно, а не
    прибавлением суток к моменту времени: арифметика над aware-datetime
    сохраняет сдвиг, и при переходе на летнее время прогон уехал бы на час.

    Args:
        now: Текущий момент (любой пояс; сравнивается в ``tz``).
        hour: Час запуска в ``tz``.
        minute: Минута запуска в ``tz``.
        tz: Часовой пояс расписания.

    Returns:
        Момент времени в поясе ``tz``.
    """
    local_now = now.astimezone(tz)
    today_run = datetime.combine(local_now.date(), time(hour, minute), tzinfo=tz)
    if today_run > local_now:
        return today_run
    tomorrow = local_now.date() + timedelta(days=1)
    return datetime.combine(tomorrow, time(hour, minute), tzinfo=tz)


def seconds_until(target: datetime, now: datetime) -> float:
    """Сколько секунд ждать до ``target``.

    Неотрицательно: опоздание (например, из-за долгого цикла) даёт ``0``,
    а не отрицательную паузу, которую ``asyncio.sleep`` молча превратил бы
    в отсутствие паузы.
    """
    return max(0.0, (target - now).total_seconds())


def is_within_window(
    now: datetime,
    start_hour: int,
    start_minute: int,
    end_hour: int,
    end_minute: int,
    tz: ZoneInfo,
) -> bool:
    """Открыто ли окно загрузки в момент ``now`` (полуинтервал [start, end)).

    Окно может пересекать полночь (20:00–08:00): тогда оно открыто от
    ``start`` до полуночи и от полуночи до ``end``. Ровно в ``end`` окно уже
    закрыто: «загрузка до 8:00» означает, что новые пачки после 08:00 не
    ставятся. Ровно в ``start`` окно открыто.

    Время суток сравнивается в поясе расписания, а не в UTC: иначе ночное
    окно незаметно сместилось бы на несколько часов.
    """
    if (start_hour, start_minute) == (end_hour, end_minute):
        return False

    local_now = now.astimezone(tz)
    current = local_now.time()
    start = time(start_hour, start_minute)
    end = time(end_hour, end_minute)

    if start < end:
        return start <= current < end
    # Переход через полночь: [start; 24:00) ∪ [00:00; end)
    return current >= start or current < end


def seconds_until_window_end(
    now: datetime,
    start_hour: int,
    start_minute: int,
    end_hour: int,
    end_minute: int,
    tz: ZoneInfo,
) -> float:
    """Сколько секунд осталось до закрытия окна загрузки ``[start, end)``.

    Нужно, чтобы пауза между доборами не перешагнула конец окна: иначе раннер
    мог бы проспать лишние минуты и только потом заметить, что пора
    останавливаться. Вне окна (в том числе ровно в его конце) возвращает 0.
    """
    if not is_within_window(now, start_hour, start_minute, end_hour, end_minute, tz):
        return 0.0

    local_now = now.astimezone(tz)
    end = datetime.combine(local_now.date(), time(end_hour, end_minute), tzinfo=tz)
    if end <= local_now:
        # Окно пересекает полночь, и сейчас уже «утренняя» его часть: конец —
        # 08:00 следующего календарного дня.
        end = datetime.combine(
            local_now.date() + timedelta(days=1),
            time(end_hour, end_minute),
            tzinfo=tz,
        )
    return max(0.0, (end - local_now).total_seconds())


def utc_now() -> datetime:
    """Текущий момент в UTC — точка подмены в тестах."""
    return datetime.now(timezone.utc)


__all__ = [
    "DEFAULT_TIMEZONE",
    "is_within_window",
    "next_run_at",
    "parse_schedule",
    "resolve_timezone",
    "seconds_until",
    "seconds_until_window_end",
    "utc_now",
]
