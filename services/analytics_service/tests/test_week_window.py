"""Тесты недельного окна: отчёт понедельника — за предыдущую неделю."""

from __future__ import annotations

from datetime import date, datetime, timezone

from app.domain.services.week_window import parse_week_start, week_window


def test_default_week_start_on_monday_is_previous_week():
    """В понедельник 21.12 отчёт по умолчанию — за 14.12–20.12."""
    now = datetime(2026, 12, 21, 1, 0, tzinfo=timezone.utc)  # 04:00 МСК
    assert parse_week_start(None, now) == date(2026, 12, 14)


def test_default_week_start_is_previous_monday_midweek():
    """В середине недели по умолчанию берётся понедельник прошлой недели."""
    now = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
    assert parse_week_start(None, now) == date(2026, 12, 7)


def test_week_window_covers_reported_week():
    """Окно фактов совпадает с отчётной неделей: [пн 00:00, +7 дней) МСК."""
    start, end = week_window(date(2026, 12, 14))
    assert start.isoformat() == "2026-12-14T00:00:00+03:00"
    assert end.isoformat() == "2026-12-21T00:00:00+03:00"


def test_explicit_week_start_is_kept():
    """Явный понедельник возвращается как есть."""
    now = datetime(2026, 12, 21, 1, 0, tzinfo=timezone.utc)
    assert parse_week_start("2026-12-14", now) == date(2026, 12, 14)
