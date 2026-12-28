"""Use case чтения отчётов: ``/weeks``, ``/latest``, ``/reports/{week_start}``."""

from __future__ import annotations

from datetime import date
from typing import Any

from app.domain.errors import NotFoundError, ValidationError
from app.domain.ports.analytics_ports import (
    AnalyticsUnitOfWorkFactoryPort,
    JsonLoggerPort,
)

#: Формат ``week_start`` в URL.
_WEEK_FORMAT_ERROR = "week_start must be YYYY-MM-DD"


class QueryReportsUseCase:
    """Чтение готовых отчётов."""

    def __init__(
        self,
        *,
        uow_factory: AnalyticsUnitOfWorkFactoryPort,
        logger: JsonLoggerPort,
    ) -> None:
        self._uow_factory = uow_factory
        self._logger = logger

    async def weeks(self) -> dict[str, object]:
        """Список готовых недель, новые первыми."""
        async with self._uow_factory.create() as uow:
            rows = await uow.repository.list_weeks()
        return {
            "weeks": [
                {
                    "week_start": row.week_start.isoformat(),
                    "generated_at": row.generated_at.isoformat(),
                    "status": "completed",
                    "model": row.model,
                    "deals_count": row.deals_count,
                }
                for row in rows
            ],
        }

    async def latest(self) -> dict[str, Any]:
        """Последний отчёт как есть; 404, если отчётов нет."""
        async with self._uow_factory.create() as uow:
            report = await uow.repository.get_latest_report()
        if report is None:
            raise NotFoundError("report not found")
        return report

    async def report(self, raw_week_start: str) -> dict[str, Any]:
        """Отчёт по неделе как есть; 404, если нет."""
        week_start = _parse_week(raw_week_start)
        async with self._uow_factory.create() as uow:
            report = await uow.repository.get_report_by_week(week_start)
        if report is None:
            raise NotFoundError(f"report for {week_start.isoformat()} not found")
        return report


def _parse_week(raw: str) -> date:
    """Разбирает ``week_start`` из URL.

    Raises:
        ValidationError: неверный формат даты.
    """
    try:
        return date.fromisoformat(str(raw).strip())
    except ValueError as error:
        raise ValidationError(_WEEK_FORMAT_ERROR) from error
