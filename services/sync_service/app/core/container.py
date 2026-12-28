"""
Composition root sync_service.

Здесь и только здесь инфраструктурные адаптеры соединяются с use case:
домен и application не импортируют конкретику. Благодаря этому в тестах
подменяется любой узел — клиент ELMA365, фабрика единиц работы, логгер,
параметры цикла.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncEngine

from app.application.services.sync_config import SyncCycleConfig
from app.application.services.sync_runner import SyncRunner
from app.application.use_cases.sync_documents_use_case import SyncDocumentsUseCase
from app.core.config import Settings
from app.core.logging import StructuredLogger, get_logger
from app.infrastructure.external.elma_client import ElmaClient
from app.infrastructure.persistence.database import create_engine
from app.infrastructure.persistence.unit_of_work import SyncUnitOfWorkFactory

logger = get_logger(__name__)

#: Имена логгеров слоёв — по ним удобно фильтровать структурный вывод.
USE_CASE_LOGGER_NAME = "sync.use_case"
RUNNER_LOGGER_NAME = "sync.runner"


@dataclass(slots=True)
class Container:
    """Собранные зависимости сервиса; владеет ресурсами (HTTP-клиент, пул БД)."""

    settings: Settings
    engine: AsyncEngine
    elma: ElmaClient
    use_case: SyncDocumentsUseCase
    runner: SyncRunner

    async def shutdown(self) -> None:
        """Освобождает ресурсы: останавливает цикл, закрывает клиент и пул БД."""
        await self.runner.stop()
        await self.elma.aclose()
        await self.engine.dispose()
        logger.info("sync_container_shutdown")


def build_container(settings: Settings) -> Container:
    """Собирает все зависимости сервиса.

    Порядок сборки повторяет направление зависимостей: адаптеры → use case →
    раннер. Use case получает порты и маленький объект параметров, а не класс
    ``Settings`` с секретами и DSN.
    """
    engine = create_engine(settings)
    elma = ElmaClient(settings)
    uow_factory = SyncUnitOfWorkFactory(engine)
    cycle_config = SyncCycleConfig.from_settings(settings)

    use_case = SyncDocumentsUseCase(
        elma=elma,
        uow_factory=uow_factory,
        config=cycle_config,
        logger=StructuredLogger(logging.getLogger(USE_CASE_LOGGER_NAME)),
    )
    runner = SyncRunner(
        use_case=use_case,
        config=cycle_config,
        logger=StructuredLogger(logging.getLogger(RUNNER_LOGGER_NAME)),
        schedule_time=settings.sync_schedule_time,
        schedule_end_time=settings.sync_schedule_end_time,
        schedule_tz=settings.sync_schedule_tz,
        drain_interval_sec=settings.sync_drain_interval_sec,
        enabled=settings.sync_enabled,
        run_on_startup=settings.sync_run_on_startup,
    )
    return Container(
        settings=settings,
        engine=engine,
        elma=elma,
        use_case=use_case,
        runner=runner,
    )


def describe_settings(settings: Settings) -> dict[str, Any]:
    """Снимок конфигурации для лога запуска.

    Секреты не включаются: ``ELMA_TOKEN`` представлен флагом наличия,
    ``POSTGRES_PASSWORD`` и ``JWT_SECRET`` не выводятся вовсе. Для JWT
    логируются только алгоритм и признак наличия секрета.
    """
    return {
        "app_port": settings.app_port,
        "log_level": settings.log_level,
        "sync_schedule_time": settings.sync_schedule_time,
        "sync_schedule_end_time": settings.sync_schedule_end_time,
        "sync_schedule_tz": settings.sync_schedule_tz,
        "sync_drain_interval_sec": settings.sync_drain_interval_sec,
        "sync_enabled": settings.sync_enabled,
        "sync_run_on_startup": settings.sync_run_on_startup,
        "sync_max_tasks_per_cycle": settings.sync_max_tasks_per_cycle,
        "sync_max_attempts": settings.sync_max_attempts,
        "elma_base_url": settings.elma_base_url_normalized,
        "elma_token_configured": bool(settings.elma_token),
        "elma_page_size": settings.elma_page_size,
        "elma_request_timeout_sec": settings.elma_request_timeout_sec,
        "elma_max_retries": settings.elma_max_retries,
        "postgres_host": settings.postgres_host,
        "postgres_db": settings.postgres_db,
        "jwt_algorithm": settings.jwt_algorithm,
        "jwt_secret_configured": bool(settings.jwt_secret),
    }


__all__ = ["Container", "build_container", "describe_settings"]
