"""Репозиторий analytics_service (implement ``AnalyticsRepositoryPort``).

SQL — только ``sqlalchemy.text`` с bind-параметрами; JSONB передаётся через
``CAST(:param AS jsonb)``. Транзакцией управляет единица работы (use case).
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from datetime import date, datetime
from typing import Any

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncConnection

from app.domain.errors import PersistenceError
from app.domain.models.analytics import (
    DealRecord,
    DealRow,
    RunInfo,
    WeekSummary,
)
from app.infrastructure.persistence.statements import resolve_statement


class AnalyticsRepository:
    """Чтение и запись analytics_runs/analytics_deals/analytics_reports."""

    def __init__(
        self,
        connection: AsyncConnection,
        *,
        statement_provider: Callable[[str], Any] | None = None,
    ) -> None:
        self._connection = connection
        self._statements = statement_provider or resolve_statement

    async def find_active_run(
        self,
        week_start: date,
        created_after: datetime,
    ) -> RunInfo | None:
        """Активный run на неделю не старше порога."""
        row = await self._fetch_one(
            "find_active_run",
            {"week_start": week_start, "created_after": created_after},
        )
        return _to_run(row) if row is not None else None

    async def find_any_active_run(self, created_after: datetime) -> RunInfo | None:
        """Любой активный run не старше порога."""
        row = await self._fetch_one(
            "find_any_active_run",
            {"created_after": created_after},
        )
        return _to_run(row) if row is not None else None

    async def insert_run(
        self,
        run_id: str,
        week_start: date,
        window_start: datetime,
        window_end: datetime,
        status: str,
    ) -> None:
        """Создаёт analytics_runs."""
        await self._execute(
            "insert_run",
            {
                "run_id": run_id,
                "week_start": week_start,
                "window_start": window_start,
                "window_end": window_end,
                "status": status,
            },
        )

    async def insert_deals(
        self,
        run_id: str,
        deals: Sequence[DealRecord],
    ) -> None:
        """Сохраняет пакеты сделок."""
        for deal in deals:
            await self._execute(
                "insert_deal",
                {
                    "run_id": run_id,
                    "deal_id": deal.deal_id,
                    "name": deal.name,
                    "status_code": deal.status_code,
                    "amount_cents": deal.amount_cents,
                    "owner_id": deal.owner_id,
                    "owner_name": deal.owner_name,
                    "snapshot": json.dumps(deal.snapshot, ensure_ascii=False),
                },
            )

    async def update_run_status(
        self,
        run_id: str,
        status: str,
        *,
        error: str | None = None,
        model: str | None = None,
        completed: bool = False,
        deals_count: int | None = None,
    ) -> None:
        """Меняет статус прогона."""
        await self._execute(
            "update_run_status",
            {
                "run_id": run_id,
                "status": status,
                "error": error,
                "model": model,
                "deals_count": deals_count,
                "completed": completed,
            },
        )

    async def get_run(self, run_id: str) -> RunInfo | None:
        """Прогон по id."""
        row = await self._fetch_one("get_run", {"run_id": run_id})
        return _to_run(row) if row is not None else None

    async def save_summary(
        self,
        run_id: str,
        deal_id: str,
        summary: dict[str, Any] | None,
        summary_status: str,
        summary_error: str | None,
        summary_model: str | None,
    ) -> bool:
        """Сохраняет summary; False, если строки сделки нет."""
        rowcount = await self._execute(
            "save_summary",
            {
                "run_id": run_id,
                "deal_id": deal_id,
                "summary": json.dumps(summary, ensure_ascii=False) if summary is not None else None,
                "summary_status": summary_status,
                "summary_error": summary_error,
                "summary_model": summary_model,
            },
        )
        return rowcount > 0

    async def list_deal_rows(self, run_id: str) -> list[DealRow]:
        """Все сделки прогона."""
        rows = await self._fetch_all("list_deal_rows", {"run_id": run_id})
        return [_to_deal_row(row) for row in rows]

    async def upsert_report(
        self,
        *,
        run_id: str,
        week_start: date,
        report: dict[str, Any],
        model: str | None,
        deals_count: int,
        generated_at: datetime,
    ) -> str:
        """UPSERT отчёта по week_start."""
        row = await self._fetch_one(
            "upsert_report",
            {
                "run_id": run_id,
                "week_start": week_start,
                "report": json.dumps(report, ensure_ascii=False),
                "model": model,
                "deals_count": deals_count,
                "generated_at": generated_at,
            },
        )
        if row is None:
            raise PersistenceError("upsert_report не вернул report_id")
        return str(row["report_id"])

    async def get_report_by_week(self, week_start: date) -> dict[str, Any] | None:
        """Report JSON по неделе."""
        row = await self._fetch_one(
            "get_report_by_week",
            {"week_start": week_start},
        )
        return _report_json(row) if row is not None else None

    async def get_latest_report(self) -> dict[str, Any] | None:
        """Последний отчёт."""
        row = await self._fetch_one("get_latest_report", {})
        return _report_json(row) if row is not None else None

    async def list_weeks(self) -> list[WeekSummary]:
        """Готовые отчёты, новые первыми."""
        rows = await self._fetch_all("list_weeks", {})
        return [
            WeekSummary(
                week_start=_as_date(row["week_start"]),
                generated_at=_as_datetime(row["generated_at"]),
                model=row["model"],
                deals_count=int(row["deals_count"] or 0),
            )
            for row in rows
        ]

    async def delete_retention(
        self,
        reports_cutoff: datetime,
        runs_cutoff: datetime,
    ) -> None:
        """Удаляет отчёты и прогоны старше cutoff."""
        await self._execute("delete_reports_retention", {"cutoff": reports_cutoff})
        await self._execute("delete_runs_retention", {"cutoff": runs_cutoff})

    # ──────────────────────────────────────────────
    # Служебные
    # ──────────────────────────────────────────────

    async def _fetch_one(
        self,
        statement_name: str,
        params: dict[str, Any],
    ) -> Any:
        """Первая строка результата (или None)."""
        rows = await self._fetch_all(statement_name, params)
        return rows[0] if rows else None

    async def _fetch_all(
        self,
        statement_name: str,
        params: dict[str, Any],
    ) -> list[Any]:
        """Все строки результата."""
        try:
            result = await self._connection.execute(
                self._statements(statement_name),
                params,
            )
        except SQLAlchemyError as error:
            raise PersistenceError(f"{statement_name}: {error}") from error
        return list(result.mappings())

    async def _execute(self, statement_name: str, params: dict[str, Any]) -> int:
        """Выполняет запись, возвращает rowcount."""
        try:
            result = await self._connection.execute(
                self._statements(statement_name),
                params,
            )
        except SQLAlchemyError as error:
            raise PersistenceError(f"{statement_name}: {error}") from error
        return int(result.rowcount or 0)


def _to_run(row: Any) -> RunInfo:
    """Строка analytics_runs → RunInfo."""
    return RunInfo(
        run_id=str(row["run_id"]),
        week_start=_as_date(row["week_start"]),
        window_start=_as_datetime(row["window_start"]),
        window_end=_as_datetime(row["window_end"]),
        status=str(row["status"]),
        model=row["model"],
        deals_count=int(row["deals_count"] or 0),
        error=row["error"],
        created_at=_as_datetime(row["created_at"]),
        updated_at=_as_datetime(row["updated_at"]),
        completed_at=(
            _as_datetime(row["completed_at"]) if row["completed_at"] else None
        ),
    )


def _to_deal_row(row: Any) -> DealRow:
    """Строка analytics_deals → DealRow."""
    return DealRow(
        deal_id=str(row["deal_id"]),
        name=row["name"],
        status_code=row["status_code"],
        amount_cents=(
            int(row["amount_cents"]) if row["amount_cents"] is not None else None
        ),
        owner_id=row["owner_id"],
        owner_name=row["owner_name"],
        snapshot=_as_json(row["snapshot"]) or {},
        summary=_as_json(row["summary"]),
        summary_status=str(row["summary_status"] or "pending"),
        summary_error=row["summary_error"],
        summary_model=row["summary_model"],
    )


def _as_json(value: Any) -> Any:
    """JSONB может прийти строкой (в зависимости от драйвера) или объектом."""
    if value is None:
        return None
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return None
    return value


def _report_json(row: Any) -> dict[str, Any] | None:
    """Поле report из строки analytics_reports."""
    value = _as_json(row["report"])
    return value if isinstance(value, dict) else None


def _as_date(value: Any) -> date:
    """Приводит значение к date."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value))


def _as_datetime(value: Any) -> datetime:
    """Приводит значение к datetime."""
    if isinstance(value, datetime):
        return value
    return datetime.fromisoformat(str(value))


__all__ = ["AnalyticsRepository"]
