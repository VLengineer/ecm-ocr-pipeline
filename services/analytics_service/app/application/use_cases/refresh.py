"""Use case ручного запуска ``POST /api/v1/analytics/refresh``."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.domain.constants import ACTIVE_RUN_TTL_HOURS
from app.domain.errors import ConfigurationError, ConflictError
from app.domain.ports.analytics_ports import (
    AnalyticsUnitOfWorkFactoryPort,
    JsonLoggerPort,
    WebhookPort,
)


def utc_now() -> datetime:
    """Текущее время UTC."""
    return datetime.now(timezone.utc)


class RefreshUseCase:
    """Проверяет отсутствие активного run и дёргает n8n webhook."""

    def __init__(
        self,
        *,
        uow_factory: AnalyticsUnitOfWorkFactoryPort,
        webhook: WebhookPort,
        webhook_url: str,
        api_token: str,
        logger: JsonLoggerPort,
        clock=utc_now,
    ) -> None:
        self._uow_factory = uow_factory
        self._webhook = webhook
        self._webhook_url = webhook_url.strip()
        self._api_token = api_token
        self._logger = logger
        self._clock = clock

    async def execute(self) -> dict[str, str]:
        """POST на webhook с ``X-Analytics-Token``; ответ ``{"status":"triggered"}``.

        Raises:
            ConfigurationError: webhook URL не настроен (503).
            ConflictError: есть активный run моложе 6 часов (409).
            ExternalServiceError: webhook недоступен (500).
        """
        if not self._webhook_url:
            raise ConfigurationError("n8n webhook is not configured")

        cutoff = self._clock() - timedelta(hours=ACTIVE_RUN_TTL_HOURS)
        async with self._uow_factory.create() as uow:
            active = await uow.repository.find_any_active_run(cutoff)
        if active is not None:
            raise ConflictError("run already in progress")

        await self._webhook.trigger(self._webhook_url, self._api_token)
        self._logger.info("analytics_refresh_triggered")
        return {"status": "triggered"}
