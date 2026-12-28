"""
Тесты расчёта суточного расписания сверки.

Расписание — источник тонких ошибок: переход через полночь и переход на летнее
время. Обе проверяются здесь, без запуска сервиса и без ожидания реального
времени.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from app.application.services.schedule import (
    is_within_window,
    next_run_at,
    parse_schedule,
    resolve_timezone,
    seconds_until,
    seconds_until_window_end,
)

MSK = ZoneInfo("Europe/Moscow")


class TestParseSchedule:
    """Разбор ``HH:MM``."""

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("20:00", (20, 0)),
            ("00:00", (0, 0)),
            ("23:59", (23, 59)),
            ("09:05", (9, 5)),
            (" 7:30 ", (7, 30)),
        ],
    )
    def test_valid_values(self, raw: str, expected: tuple[int, int]):
        """Корректные значения разбираются в час и минуту."""
        assert parse_schedule(raw) == expected

    @pytest.mark.parametrize("raw", ["24:00", "20:60", "-1:00", "abc", "20", "20:00:00", ""])
    def test_invalid_values_raise(self, raw: str):
        """Неверное расписание падает громко, а не молча отключает сверку."""
        with pytest.raises(ValueError):
            parse_schedule(raw)


class TestResolveTimezone:
    """Разбор часового пояса."""

    def test_known_zone(self):
        """Известный пояс возвращается."""
        assert str(resolve_timezone("Europe/Moscow")) == "Europe/Moscow"

    def test_unknown_zone_raises(self):
        """Неизвестный пояс не подменяется UTC молча."""
        with pytest.raises(ValueError):
            resolve_timezone("Mars/Olympus")


class TestNextRunAt:
    """Ближайший момент запуска."""

    def test_later_today_when_time_not_reached(self):
        """Если время ещё не наступило — запуск сегодня."""
        now = datetime(2026, 12, 15, 9, 0, tzinfo=MSK)

        target = next_run_at(now, 20, 0, MSK)

        assert target == datetime(2026, 12, 15, 20, 0, tzinfo=MSK)

    def test_tomorrow_when_time_passed(self):
        """Если время прошло — запуск на следующий день."""
        now = datetime(2026, 12, 15, 21, 0, tzinfo=MSK)

        target = next_run_at(now, 20, 0, MSK)

        assert target == datetime(2026, 12, 16, 20, 0, tzinfo=MSK)

    def test_exact_moment_moves_to_tomorrow(self):
        """Ровно в момент запуска берётся следующий день, а не бесконечный цикл.

        Сравнение ``>``, а не ``>=``: иначе цикл, проснувшийся ровно в 20:00:00,
        счёл бы время непройденным, посчитал паузу нулевой и запускался бы
        повторно без остановки.
        """
        now = datetime(2026, 12, 15, 20, 0, tzinfo=MSK)

        target = next_run_at(now, 20, 0, MSK)

        assert target == datetime(2026, 12, 16, 20, 0, tzinfo=MSK)

    def test_midnight_crossing(self):
        """Переход через полночь: 23:30 → запуск 00:30 уже завтра."""
        now = datetime(2026, 12, 15, 23, 30, tzinfo=MSK)

        target = next_run_at(now, 0, 30, MSK)

        assert target == datetime(2026, 12, 16, 0, 30, tzinfo=MSK)

    def test_month_boundary(self):
        """Конец месяца не сдвигает дату на «+30 дней»."""
        now = datetime(2026, 1, 31, 21, 0, tzinfo=MSK)

        target = next_run_at(now, 20, 0, MSK)

        assert target == datetime(2026, 2, 1, 20, 0, tzinfo=MSK)

    def test_naive_utc_now_is_converted(self):
        """Время в UTC пересчитывается в пояс расписания.

        Контейнеры живут в UTC, расписание задано в московском времени: без
        пересчёта ночной прогон уехал бы на 3 часа.
        """
        now = datetime(2026, 12, 15, 6, 0, tzinfo=timezone.utc)  # 09:00 МСК

        target = next_run_at(now, 20, 0, MSK)

        assert target == datetime(2026, 12, 15, 20, 0, tzinfo=MSK)

    def test_daylight_saving_transition_keeps_local_hour(self):
        """Переход на летнее время не сдвигает время прогона.

        Проверяется на поясе с переходом (Europe/Berlin, 29.03.2026). Если
        считать «+24 часа» арифметикой над aware-datetime, local-время уехало
        бы на час; календарный расчёт сохраняет 20:00.
        """
        berlin = ZoneInfo("Europe/Berlin")
        now = datetime(2026, 3, 28, 21, 0, tzinfo=berlin)

        target = next_run_at(now, 20, 0, berlin)

        assert target.hour == 20
        assert target.minute == 0
        assert target.date() == datetime(2026, 3, 29).date()


class TestSecondsUntil:
    """Пауза до запуска."""

    def test_positive_interval(self):
        """Обычный случай — разница в секундах."""
        now = datetime(2026, 12, 15, 19, 0, tzinfo=MSK)
        target = datetime(2026, 12, 15, 20, 0, tzinfo=MSK)

        assert seconds_until(target, now) == 3600.0

    def test_past_target_gives_zero(self):
        """Опоздание даёт 0, а не отрицательное значение.

        Отрицательная пауза была бы опасна: ``asyncio.sleep`` с отрицательным
        аргументом возвращается немедленно, и цикл завертелся бы без паузы.
        """
        now = datetime(2026, 12, 15, 20, 5, tzinfo=MSK)
        target = datetime(2026, 12, 15, 20, 0, tzinfo=MSK)

        assert seconds_until(target, now) == 0.0

    def test_result_matches_timedelta(self):
        """Значение совпадает с разницей моментов."""
        now = datetime(2026, 12, 15, 6, 0, tzinfo=timezone.utc)
        target = datetime(2026, 12, 15, 20, 0, tzinfo=MSK)

        assert seconds_until(target, now) == (target - now).total_seconds()
        assert seconds_until(target, now) > 0


class TestIsWithinWindow:
    """Окно ночной загрузки 20:00–08:00 (переход через полночь)."""

    def test_evening_inside(self):
        """20:30 МСК — окно открыто."""
        now = datetime(2026, 12, 18, 20, 30, tzinfo=MSK)
        assert is_within_window(now, 20, 0, 8, 0, MSK) is True

    def test_start_is_inclusive(self):
        """Ровно в 20:00 окно открыто."""
        now = datetime(2026, 12, 18, 20, 0, tzinfo=MSK)
        assert is_within_window(now, 20, 0, 8, 0, MSK) is True

    def test_after_midnight_inside(self):
        """03:00 МСК — окно ещё открыто."""
        now = datetime(2026, 12, 19, 3, 0, tzinfo=MSK)
        assert is_within_window(now, 20, 0, 8, 0, MSK) is True

    def test_end_is_exclusive(self):
        """Ровно в 08:00 окно уже закрыто: новые пачки не ставятся."""
        now = datetime(2026, 12, 19, 8, 0, tzinfo=MSK)
        assert is_within_window(now, 20, 0, 8, 0, MSK) is False

    def test_daytime_closed(self):
        """14:00 МСК — окно закрыто."""
        now = datetime(2026, 12, 18, 14, 0, tzinfo=MSK)
        assert is_within_window(now, 20, 0, 8, 0, MSK) is False

    def test_utc_now_is_converted(self):
        """UTC-момент пересчитывается в пояс расписания."""
        # 2026-12-18 05:30 UTC = 08:30 МСК — окно закрыто.
        now = datetime(2026, 12, 18, 5, 30, tzinfo=timezone.utc)
        assert is_within_window(now, 20, 0, 8, 0, MSK) is False
        # 2026-12-18 04:59 UTC = 07:59 МСК — окно открыто.
        now = datetime(2026, 12, 18, 4, 59, tzinfo=timezone.utc)
        assert is_within_window(now, 20, 0, 8, 0, MSK) is True

    def test_same_day_window(self):
        """Окно внутри суток (10:00–18:00) не путается с переходом через полночь."""
        assert is_within_window(datetime(2026, 12, 18, 12, 0, tzinfo=MSK), 10, 0, 18, 0, MSK) is True
        assert is_within_window(datetime(2026, 12, 18, 9, 59, tzinfo=MSK), 10, 0, 18, 0, MSK) is False
        assert is_within_window(datetime(2026, 12, 18, 18, 0, tzinfo=MSK), 10, 0, 18, 0, MSK) is False

    def test_empty_window_is_closed(self):
        """Совпадающие начало и конец — пустое окно, добор не идёт."""
        now = datetime(2026, 12, 18, 20, 0, tzinfo=MSK)
        assert is_within_window(now, 20, 0, 20, 0, MSK) is False


class TestSecondsUntilWindowEnd:
    """Пауза до закрытия окна."""

    def test_evening_until_morning(self):
        """20:30 → до 08:00 следующего дня 11.5 часов."""
        now = datetime(2026, 12, 18, 20, 30, tzinfo=MSK)
        assert seconds_until_window_end(now, 20, 0, 8, 0, MSK) == 11.5 * 3600

    def test_after_midnight_until_morning(self):
        """03:00 → до 08:00 пять часов."""
        now = datetime(2026, 12, 19, 3, 0, tzinfo=MSK)
        assert seconds_until_window_end(now, 20, 0, 8, 0, MSK) == 5 * 3600

    def test_exact_end_gives_zero(self):
        """Ровно в 08:00 пауза 0."""
        now = datetime(2026, 12, 19, 8, 0, tzinfo=MSK)
        assert seconds_until_window_end(now, 20, 0, 8, 0, MSK) == 0.0

    def test_after_end_gives_zero(self):
        """После 08:00 пауза 0, а не отрицательная."""
        now = datetime(2026, 12, 19, 9, 0, tzinfo=MSK)
        assert seconds_until_window_end(now, 20, 0, 8, 0, MSK) == 0.0
