"""Use case чтения сводки прогона ``GET /runs/{run_id}/summaries``."""

from __future__ import annotations

from app.application.use_cases.run_guard import require_run
from app.domain.ports.analytics_ports import (
    AnalyticsUnitOfWorkFactoryPort,
    JsonLoggerPort,
)
from app.domain.services.report_builder import summarize_deal
from app.domain.services.statistics import compute_stats
from app.domain.services.week_window import to_msk_iso


class GetSummariesUseCase:
    """Отдаёт сделки прогона с summary и детерминированный ``stats``."""

    def __init__(
        self,
        *,
        uow_factory: AnalyticsUnitOfWorkFactoryPort,
        logger: JsonLoggerPort,
    ) -> None:
        self._uow_factory = uow_factory
        self._logger = logger

    async def execute(self, run_id: str) -> dict[str, object]:
        """Возвращает JSON по контракту.

        Raises:
            NotFoundError: run не найден.
        """
        async with self._uow_factory.create() as uow:
            run = require_run(await uow.repository.get_run(run_id), run_id)
            deals = await uow.repository.list_deal_rows(run_id)

        self._logger.info(
            "analytics_summaries_read",
            run_id=run_id,
            deals=len(deals),
        )
        return {
            "run_id": run.run_id,
            "week_start": run.week_start.isoformat(),
            "window_start": to_msk_iso(run.window_start),
            "window_end": to_msk_iso(run.window_end),
            "stats": compute_stats(deals),
            "deals": [summarize_deal(deal) for deal in deals],
        }
