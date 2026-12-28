"""Репозиторий отчёта по успешно закрытым сделкам (``ClosedRunRepositoryPort``).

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
from sqlalchemy.sql.elements import TextClause

from app.domain.errors import PersistenceError
from app.domain.models.analytics import ClosedDealPackage, ClosedRun


def _stmt(sql: str) -> Callable[[], TextClause]:
    """Фабрика SQL-выражения для реестра."""
    return lambda: _text(sql)


def _text(sql: str) -> TextClause:
    """SQL-выражение через sqlalchemy.text."""
    from sqlalchemy import text

    return text(sql)


_STATEMENTS: dict[str, Callable[[], TextClause]] = {
    "closed_find_active": _stmt(
        """
        SELECT run_id, period_from, period_to, period_key, state, report, model,
               error, ai_status, ai_error, created_at, updated_at, completed_at
        FROM analytics_closed_runs
        WHERE state = 'forming'
        ORDER BY created_at DESC
        LIMIT 1
        """,
    ),
    "closed_invalidate_active": _stmt(
        """
        UPDATE analytics_closed_runs
        SET state = 'error',
            error = :reason,
            updated_at = now()
        WHERE state = 'forming'
        """,
    ),
    "closed_insert_run": _stmt(
        """
        INSERT INTO analytics_closed_runs
            (run_id, period_from, period_to, period_key, state,
             ai_status, created_at, updated_at)
        VALUES
            (:run_id, :period_from, :period_to, :period_key, :state,
             'pending', now(), now())
        """,
    ),
    "closed_get_run": _stmt(
        """
        SELECT run_id, period_from, period_to, period_key, state, report, model,
               error, ai_status, ai_error, created_at, updated_at, completed_at
        FROM analytics_closed_runs
        WHERE run_id = :run_id
        """,
    ),
    "closed_latest_run": _stmt(
        """
        SELECT run_id, period_from, period_to, period_key, state, report, model,
               error, ai_status, ai_error, created_at, updated_at, completed_at
        FROM analytics_closed_runs
        ORDER BY created_at DESC
        LIMIT 1
        """,
    ),
    "closed_latest_run_by_period": _stmt(
        """
        SELECT run_id, period_from, period_to, period_key, state, report, model,
               error, ai_status, ai_error, created_at, updated_at, completed_at
        FROM analytics_closed_runs
        WHERE period_key = :period_key
        ORDER BY created_at DESC
        LIMIT 1
        """,
    ),
    "closed_update_report": _stmt(
        """
        UPDATE analytics_closed_runs
        SET report = CAST(:report AS jsonb),
            updated_at = now()
        WHERE run_id = :run_id
        """,
    ),
    "closed_update_ai": _stmt(
        """
        UPDATE analytics_closed_runs
        SET report = COALESCE(CAST(:report AS jsonb), report),
            ai_status = :ai_status,
            ai_error = :ai_error,
            model = COALESCE(CAST(:model AS text), model),
            updated_at = now()
        WHERE run_id = :run_id
        """,
    ),
    "closed_complete_run": _stmt(
        """
        UPDATE analytics_closed_runs
        SET state = 'ready',
            report = CAST(:report AS jsonb),
            ai_status = :ai_status,
            ai_error = :ai_error,
            model = COALESCE(CAST(:model AS text), model),
            completed_at = now(),
            updated_at = now()
        WHERE run_id = :run_id
          AND state = 'forming'
        """,
    ),
    "closed_fail_run": _stmt(
        """
        UPDATE analytics_closed_runs
        SET state = 'error',
            error = :error,
            updated_at = now()
        WHERE run_id = :run_id
        """,
    ),
    "closed_insert_deal": _stmt(
        """
        INSERT INTO analytics_closed_deals
            (run_id, deal_id, name, package, summary_status, updated_at)
        VALUES
            (:run_id, :deal_id, :name, CAST(:package AS jsonb), 'pending', now())
        ON CONFLICT (run_id, deal_id) DO UPDATE
        SET name = EXCLUDED.name,
            package = EXCLUDED.package,
            summary_status = 'pending',
            summary = NULL,
            summary_error = NULL,
            updated_at = now()
        """,
    ),
    "closed_save_summary": _stmt(
        """
        UPDATE analytics_closed_deals
        SET summary = CAST(:summary AS jsonb),
            summary_status = :summary_status,
            summary_error = :summary_error,
            summary_model = :summary_model,
            updated_at = now()
        WHERE run_id = :run_id
          AND deal_id = :deal_id
        """,
    ),
    "closed_list_deals": _stmt(
        """
        SELECT deal_id, name, package, summary, summary_status, summary_error,
               summary_model
        FROM analytics_closed_deals
        WHERE run_id = :run_id
        ORDER BY deal_id
        """,
    ),
    "closed_delete_retention": _stmt(
        """
        DELETE FROM analytics_closed_runs
        WHERE created_at < :cutoff
        """,
    ),
}


def _statement(name: str) -> TextClause:
    """SQL-выражение по имени (KeyError — ошибка кода)."""
    return _STATEMENTS[name]()


class ClosedRunRepository:
    """Чтение и запись ``analytics_closed_runs`` / ``analytics_closed_deals``."""

    def __init__(self, connection: AsyncConnection) -> None:
        self._connection = connection

    async def find_active_closed_run(self) -> ClosedRun | None:
        """Активный прогон (``forming``), если есть."""
        row = await self._fetch_one("closed_find_active", {})
        return _to_run(row) if row is not None else None

    async def invalidate_active_closed_runs(self, reason: str) -> None:
        """Все ``forming`` → ``error`` (заменены новым формированием)."""
        await self._execute("closed_invalidate_active", {"reason": reason})

    async def insert_closed_run(
        self,
        *,
        run_id: str,
        period_from: date,
        period_to: date,
        period_key: str,
        state: str,
    ) -> None:
        """Создать прогон."""
        await self._execute(
            "closed_insert_run",
            {
                "run_id": run_id,
                "period_from": period_from,
                "period_to": period_to,
                "period_key": period_key,
                "state": state,
            },
        )

    async def get_closed_run(self, run_id: str) -> ClosedRun | None:
        """Прогон по id."""
        row = await self._fetch_one("closed_get_run", {"run_id": run_id})
        return _to_run(row) if row is not None else None

    async def get_latest_closed_run(self, period_key: str | None = None) -> ClosedRun | None:
        """Последний прогон (по периоду, если задан)."""
        if period_key:
            row = await self._fetch_one(
                "closed_latest_run_by_period",
                {"period_key": period_key},
            )
        else:
            row = await self._fetch_one("closed_latest_run", {})
        return _to_run(row) if row is not None else None

    async def update_closed_run_report(self, run_id: str, report: dict[str, Any]) -> bool:
        """Сохранить детерминированный report JSON."""
        rowcount = await self._execute(
            "closed_update_report",
            {"run_id": run_id, "report": json.dumps(report, ensure_ascii=False)},
        )
        return rowcount > 0

    async def update_closed_run_ai(
        self,
        run_id: str,
        *,
        report: dict[str, Any] | None = None,
        ai_status: str,
        ai_error: str | None = None,
        model: str | None = None,
    ) -> bool:
        """Сохранить report (если передан) и статус ИИ."""
        rowcount = await self._execute(
            "closed_update_ai",
            {
                "run_id": run_id,
                "report": json.dumps(report, ensure_ascii=False) if report is not None else None,
                "ai_status": ai_status,
                "ai_error": ai_error,
                "model": model,
            },
        )
        return rowcount > 0

    async def complete_closed_run(
        self,
        run_id: str,
        *,
        report: dict[str, Any],
        ai_status: str,
        ai_error: str | None,
        model: str | None,
    ) -> bool:
        """Перевести прогон в ``ready`` (только из ``forming``)."""
        rowcount = await self._execute(
            "closed_complete_run",
            {
                "run_id": run_id,
                "report": json.dumps(report, ensure_ascii=False),
                "ai_status": ai_status,
                "ai_error": ai_error,
                "model": model,
            },
        )
        return rowcount > 0

    async def fail_closed_run(self, run_id: str, error: str) -> bool:
        """Перевести прогон в ``error``."""
        rowcount = await self._execute(
            "closed_fail_run",
            {"run_id": run_id, "error": error},
        )
        return rowcount > 0

    async def insert_closed_deals(
        self,
        run_id: str,
        deals: Sequence[ClosedDealPackage],
    ) -> None:
        """Сохранить пакеты фактов сделок."""
        for deal in deals:
            await self._execute(
                "closed_insert_deal",
                {
                    "run_id": run_id,
                    "deal_id": deal.deal_id,
                    "name": deal.name,
                    "package": json.dumps(deal.package, ensure_ascii=False),
                },
            )

    async def save_closed_deal_summary(
        self,
        run_id: str,
        deal_id: str,
        *,
        summary: dict[str, Any] | None,
        summary_status: str,
        summary_error: str | None,
        summary_model: str | None,
    ) -> bool:
        """Сохранить выжимку по сделке; False, если строки нет."""
        rowcount = await self._execute(
            "closed_save_summary",
            {
                "run_id": run_id,
                "deal_id": deal_id,
                "summary": (
                    json.dumps(summary, ensure_ascii=False)
                    if summary is not None
                    else None
                ),
                "summary_status": summary_status,
                "summary_error": summary_error,
                "summary_model": summary_model,
            },
        )
        return rowcount > 0

    async def list_closed_deals(self, run_id: str) -> list[ClosedDealPackage]:
        """Все сделки прогона с выжимками."""
        rows = await self._fetch_all("closed_list_deals", {"run_id": run_id})
        return [
            ClosedDealPackage(
                deal_id=str(row["deal_id"]),
                name=row["name"],
                package=_as_json(row["package"]) or {},
                summary=_as_json(row["summary"]),
                summary_status=str(row["summary_status"] or "pending"),
                summary_error=row["summary_error"],
                summary_model=row["summary_model"],
            )
            for row in rows
        ]

    async def delete_closed_retention(self, cutoff: datetime) -> None:
        """Удалить прогоны старше cutoff (сделки удалит каскад)."""
        await self._execute("closed_delete_retention", {"cutoff": cutoff})

    # ── служебные ──

    async def _fetch_one(self, name: str, params: dict[str, Any]) -> Any:
        rows = await self._fetch_all(name, params)
        return rows[0] if rows else None

    async def _fetch_all(self, name: str, params: dict[str, Any]) -> list[Any]:
        try:
            result = await self._connection.execute(_statement(name), params)
        except SQLAlchemyError as error:
            raise PersistenceError(f"{name}: {error}") from error
        return list(result.mappings())

    async def _execute(self, name: str, params: dict[str, Any]) -> int:
        try:
            result = await self._connection.execute(_statement(name), params)
        except SQLAlchemyError as error:
            raise PersistenceError(f"{name}: {error}") from error
        return int(result.rowcount or 0)


def _to_run(row: Any) -> ClosedRun:
    """Строка ``analytics_closed_runs`` → ``ClosedRun``."""
    return ClosedRun(
        run_id=str(row["run_id"]),
        period_from=_as_date(row["period_from"]),
        period_to=_as_date(row["period_to"]),
        period_key=str(row["period_key"]),
        state=str(row["state"]),
        report=_as_json(row["report"]),
        model=row["model"],
        error=row["error"],
        ai_status=str(row["ai_status"] or "pending"),
        ai_error=row["ai_error"],
        created_at=_as_datetime(row["created_at"]) if row["created_at"] else None,
        updated_at=_as_datetime(row["updated_at"]) if row["updated_at"] else None,
        completed_at=(
            _as_datetime(row["completed_at"]) if row["completed_at"] else None
        ),
    )


def _as_json(value: Any) -> Any:
    """JSONB может прийти строкой или объектом."""
    if value is None:
        return None
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return None
    return value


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


__all__ = ["ClosedRunRepository"]
