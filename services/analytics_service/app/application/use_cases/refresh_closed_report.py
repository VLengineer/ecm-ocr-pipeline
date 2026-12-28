"""Use case запуска формирования закрытого отчёта ``POST /refresh``.

Алгоритм:
1. Разобрать период (пустые даты — текущий год Europe/Moscow).
2. Все активные (``forming``) прогоны перевести в ``error`` — новое
   формирование заменяет старое.
3. Создать прогон (``forming``), обновить элемент состояния в ELMA
   (``forming``), вызвать n8n webhook с ``run_id``.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import datetime, timezone

from app.domain.errors import ConfigurationError, ExternalServiceError
from app.domain.ports.analytics_ports import (
    AnalyticsUnitOfWorkFactoryPort,
    ClosedStatePort,
    ClosedWebhookPort,
    JsonLoggerPort,
)
from app.domain.services.closed_report import STATE_FORMING
from app.domain.services.period import parse_period

#: Причина отмены старого формирующегося прогона.
REPLACED_REASON = "заменён новым формированием"


def utc_now() -> datetime:
    """Текущее время UTC."""
    return datetime.now(timezone.utc)


class RefreshClosedReportUseCase:
    """Запускает формирование отчёта по успешно закрытым сделкам."""

    def __init__(
        self,
        *,
        uow_factory: AnalyticsUnitOfWorkFactoryPort,
        webhook: ClosedWebhookPort,
        state: ClosedStatePort,
        logger: JsonLoggerPort,
        webhook_url: str,
        api_token: str,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self._uow_factory = uow_factory
        self._webhook = webhook
        self._state = state
        self._logger = logger
        self._webhook_url = webhook_url.strip()
        self._api_token = api_token
        self._clock = clock

    async def execute(
        self,
        raw_from: str | None,
        raw_to: str | None,
    ) -> dict[str, object]:
        """Запускает формирование; ошибки — по контракту.

        Raises:
            ValidationError: неверный период.
            ConfigurationError: не задан webhook (503).
            ExternalServiceError: webhook недоступен (500).
        """
        if not self._webhook_url:
            raise ConfigurationError("n8n webhook is not configured")
        period = parse_period(raw_from, raw_to, now=self._clock())
        run_id = str(uuid.uuid4())

        await self._start_run(run_id, period)
        await self._state.update_state(
            {
                "state": STATE_FORMING,
                "period_from": period.date_from.isoformat(),
                "period_to": period.date_to.isoformat(),
                "run_id": run_id,
                "error": "",
                "ai_status": "pending",
            },
        )

        try:
            await self._webhook.trigger_closed(
                self._webhook_url,
                self._api_token,
                run_id,
            )
        except ExternalServiceError:
            await self._mark_failed(run_id, period)
            raise

        self._logger.info(
            "closed_report_refresh_triggered",
            run_id=run_id,
            period_from=period.date_from.isoformat(),
            period_to=period.date_to.isoformat(),
        )
        return {
            "run_id": run_id,
            "state": STATE_FORMING,
            "period_from": period.date_from.isoformat(),
            "period_to": period.date_to.isoformat(),
            "period_key": period.key,
        }

    async def _start_run(self, run_id: str, period) -> None:
        """Инвалидирует старые ``forming`` и создаёт новый прогон."""
        async with self._uow_factory.create() as uow:
            async with uow.transaction():
                await uow.closed_repository.invalidate_active_closed_runs(
                    REPLACED_REASON,
                )
                await uow.closed_repository.insert_closed_run(
                    run_id=run_id,
                    period_from=period.date_from,
                    period_to=period.date_to,
                    period_key=period.key,
                    state=STATE_FORMING,
                )

    async def _mark_failed(self, run_id: str, period) -> None:
        """Webhook не запустился — прогон в ``error``, состояние обновляется."""
        error_text = "не удалось запустить n8n webhook"
        try:
            async with self._uow_factory.create() as uow:
                async with uow.transaction():
                    await uow.closed_repository.fail_closed_run(run_id, error_text)
        finally:
            await self._state.update_state(
                {
                    "state": "error",
                    "period_from": period.date_from.isoformat(),
                    "period_to": period.date_to.isoformat(),
                    "run_id": run_id,
                    "error": error_text,
                    "ai_status": "pending",
                },
            )


__all__ = ["RefreshClosedReportUseCase", "REPLACED_REASON"]
