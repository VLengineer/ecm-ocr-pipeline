"""Use case завершения прогона ``POST /runs/{run_id}/complete``.

Собирает report JSON из snapshot + summary, делает UPSERT в
``analytics_reports`` по ``week_start``, переводит run в ``completed``,
чистит retention (180 дней) для reports и runs.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from app.application.use_cases.run_guard import ensure_run_active, require_run
from app.domain.ports.analytics_ports import (
    AnalyticsUnitOfWorkFactoryPort,
    JsonLoggerPort,
)
from app.domain.services.report_builder import build_report

#: Статус завершённого прогона.
RUN_STATUS_COMPLETED = "completed"


def utc_now() -> datetime:
    """Текущее время UTC."""
    return datetime.now(timezone.utc)


class CompleteRunUseCase:
    """Формирует и сохраняет итоговый отчёт недели."""

    def __init__(
        self,
        *,
        uow_factory: AnalyticsUnitOfWorkFactoryPort,
        logger: JsonLoggerPort,
        retention_days: int,
        clock=utc_now,
    ) -> None:
        self._uow_factory = uow_factory
        self._logger = logger
        self._retention_days = retention_days
        self._clock = clock

    async def execute(
        self,
        run_id: str,
        body: dict[str, Any],
    ) -> dict[str, str]:
        """Собирает и сохраняет отчёт.

        Raises:
            NotFoundError: run не найден.
            ConflictError: run уже завершён.
        """
        synthesis = body.get("synthesis") if isinstance(body.get("synthesis"), dict) else {}
        model = _model(body)
        body_errors = body.get("errors") if isinstance(body.get("errors"), list) else []
        now = self._clock()

        async with self._uow_factory.create() as uow:
            async with uow.transaction():
                run = require_run(await uow.repository.get_run(run_id), run_id)
                ensure_run_active(run, "complete")
                deals = await uow.repository.list_deal_rows(run_id)

                report = build_report(
                    run=run,
                    deals=deals,
                    synthesis=synthesis,
                    model=model,
                    body_errors=body_errors,
                    generated_at=now,
                )
                report_id = await uow.repository.upsert_report(
                    run_id=run_id,
                    week_start=run.week_start,
                    report=report,
                    model=model or run.model,
                    deals_count=len(deals),
                    generated_at=now,
                )
                await uow.repository.update_run_status(
                    run_id,
                    RUN_STATUS_COMPLETED,
                    model=model,
                    completed=True,
                    deals_count=len(deals),
                )
                cutoff = now - timedelta(days=self._retention_days)
                await uow.repository.delete_retention(cutoff, cutoff)

        self._logger.info(
            "analytics_run_completed",
            run_id=run_id,
            report_id=report_id,
            deals_total=len(deals),
            week_start=run.week_start.isoformat(),
        )
        return {
            "report_id": report_id,
            "week_start": run.week_start.isoformat(),
            "status": "completed",
        }


def _model(body: dict[str, Any]) -> str | None:
    """Имя модели из тела запроса."""
    value = body.get("model")
    if value is None:
        return None
    text = str(value).strip()
    return text or None
