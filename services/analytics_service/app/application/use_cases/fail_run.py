"""Use case фиксации ошибки прогона ``POST /runs/{run_id}/fail``."""

from __future__ import annotations

from typing import Any

from app.application.use_cases.run_guard import ensure_run_active, require_run
from app.domain.ports.analytics_ports import (
    AnalyticsUnitOfWorkFactoryPort,
    JsonLoggerPort,
)

#: Статус проваленного прогона.
RUN_STATUS_FAILED = "failed"


class FailRunUseCase:
    """Переводит run в ``failed`` (ветка ошибок n8n)."""

    def __init__(
        self,
        *,
        uow_factory: AnalyticsUnitOfWorkFactoryPort,
        logger: JsonLoggerPort,
    ) -> None:
        self._uow_factory = uow_factory
        self._logger = logger

    async def execute(self, run_id: str, body: dict[str, Any]) -> dict[str, str]:
        """Ставит ``failed`` с текстом ошибки.

        Завершённый (``completed``) прогон не трогается — 409.

        Raises:
            NotFoundError: run не найден.
            ConflictError: run уже завершён.
        """
        error_text = str(body.get("error") or "").strip() or "run failed"
        async with self._uow_factory.create() as uow:
            async with uow.transaction():
                run = require_run(await uow.repository.get_run(run_id), run_id)
                ensure_run_active(run, "fail")
                await uow.repository.update_run_status(
                    run_id,
                    RUN_STATUS_FAILED,
                    error=error_text,
                )

        self._logger.info("analytics_run_failed", run_id=run_id)
        return {"status": "failed"}
