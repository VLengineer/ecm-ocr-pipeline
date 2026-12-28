"""Use case запуска формирования отчёта по проектам ``POST /refresh``.

Алгоритм:
1. Проверить, что задан webhook n8n (иначе 503).
2. Валидировать ``category`` (``all``/``tc``/``other``) и ``limit`` (>= 0).
3. Все активные (``forming``) прогоны перевести в ``error`` — новое
   формирование заменяет старое.
4. Создать прогон (``forming``) и вызвать n8n webhook с ``run_id``.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import datetime, timezone

from app.domain.errors import ConfigurationError, ExternalServiceError, ValidationError
from app.domain.ports.analytics_ports import (
    AnalyticsUnitOfWorkFactoryPort,
    JsonLoggerPort,
    ProjectWebhookPort,
)
from app.domain.services.project_report import STATE_FORMING
from app.domain.services.project_scope import (
    CATEGORY_ALL,
    REQUEST_CATEGORIES,
)

#: Причина отмены старого формирующегося прогона.
REPLACED_REASON = "заменён новым формированием"

#: Сообщение об ошибке категории.
CATEGORY_ERROR = "category must be one of: all, tc, other"
#: Сообщение об ошибке лимита.
LIMIT_ERROR = "limit must be a non-negative integer"


def utc_now() -> datetime:
    """Текущее время UTC."""
    return datetime.now(timezone.utc)


class RefreshProjectReportUseCase:
    """Запускает формирование отчёта по проектам ELMA365."""

    def __init__(
        self,
        *,
        uow_factory: AnalyticsUnitOfWorkFactoryPort,
        webhook: ProjectWebhookPort,
        logger: JsonLoggerPort,
        webhook_url: str,
        api_token: str,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self._uow_factory = uow_factory
        self._webhook = webhook
        self._logger = logger
        self._webhook_url = webhook_url.strip()
        self._api_token = api_token
        self._clock = clock

    async def execute(
        self,
        raw_category: str | None = None,
        raw_limit: int | None = None,
    ) -> dict[str, object]:
        """Запускает формирование; ошибки — по контракту.

        Raises:
            ValidationError: неверные ``category``/``limit`` (400).
            ConfigurationError: не задан webhook (503).
            ExternalServiceError: webhook недоступен (500).
        """
        if not self._webhook_url:
            raise ConfigurationError("n8n webhook is not configured")
        category = _parse_category(raw_category)
        limit = _parse_limit(raw_limit)
        run_id = str(uuid.uuid4())

        await self._start_run(run_id, category, limit)
        try:
            await self._webhook.trigger_project(
                self._webhook_url,
                self._api_token,
                run_id,
            )
        except ExternalServiceError:
            await self._mark_failed(run_id)
            raise

        self._logger.info(
            "project_report_refresh_triggered",
            run_id=run_id,
            category=category,
            limit_per_category=limit,
        )
        return {
            "run_id": run_id,
            "state": STATE_FORMING,
            "category": category,
            "limit_per_category": limit,
        }

    async def _start_run(self, run_id: str, category: str, limit: int) -> None:
        """Инвалидирует старые ``forming`` и создаёт новый прогон."""
        async with self._uow_factory.create() as uow:
            async with uow.transaction():
                await uow.project_repository.invalidate_active_project_runs(
                    REPLACED_REASON,
                )
                await uow.project_repository.insert_project_run(
                    run_id=run_id,
                    category=category,
                    limit_per_category=limit,
                    state=STATE_FORMING,
                )

    async def _mark_failed(self, run_id: str) -> None:
        """Webhook не запустился — прогон в ``error``."""
        error_text = "не удалось запустить n8n webhook"
        async with self._uow_factory.create() as uow:
            async with uow.transaction():
                await uow.project_repository.fail_project_run(run_id, error_text)
        self._logger.warning(
            "project_report_webhook_failed",
            run_id=run_id,
        )


def _parse_category(raw: str | None) -> str:
    """Категория прогона: пусто → ``all``; неизвестная → ValidationError."""
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return CATEGORY_ALL
    value = str(raw).strip().lower()
    if value not in REQUEST_CATEGORIES:
        raise ValidationError(CATEGORY_ERROR)
    return value


def _parse_limit(raw: int | None) -> int:
    """Лимит проектов на категорию: пусто → 0 (без ограничения)."""
    if raw is None:
        return 0
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise ValidationError(LIMIT_ERROR)
    if raw < 0:
        raise ValidationError(LIMIT_ERROR)
    return raw


__all__ = [
    "CATEGORY_ERROR",
    "LIMIT_ERROR",
    "REPLACED_REASON",
    "RefreshProjectReportUseCase",
]
