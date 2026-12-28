"""Composition root analytics_service.

Здесь инфраструктурные адаптеры соединяются с use case. Домен и application
не импортируют конкретику, поэтому в тестах подменяется любой узел.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncEngine

from app.application.use_cases.complete_run import CompleteRunUseCase
from app.application.use_cases.fail_run import FailRunUseCase
from app.application.use_cases.get_summaries import GetSummariesUseCase
from app.application.use_cases.prepare_run import PrepareRunUseCase
from app.application.use_cases.query_reports import QueryReportsUseCase
from app.application.use_cases.refresh import RefreshUseCase
from app.application.use_cases.save_summary import SaveSummaryUseCase
from app.application.use_cases.closed_report_lifecycle import (
    CompleteClosedReportUseCase,
    FailClosedReportUseCase,
    GetClosedSummariesUseCase,
    QueryClosedReportUseCase,
    SaveClosedSummaryUseCase,
)
from app.application.use_cases.prepare_closed_report import PrepareClosedReportUseCase
from app.application.use_cases.prepare_project_report import (
    PrepareProjectReportUseCase,
)
from app.application.use_cases.project_report_lifecycle import (
    CompleteProjectReportUseCase,
    FailProjectReportUseCase,
    GetProjectSummariesUseCase,
    QueryProjectReportUseCase,
    SaveProjectSummaryUseCase,
)
from app.application.use_cases.refresh_closed_report import RefreshClosedReportUseCase
from app.application.use_cases.refresh_project_report import (
    RefreshProjectReportUseCase,
)
from app.core.config import Settings
from app.core.logging import StructuredLogger, get_logger
from app.core.utils import sanitize_url
from app.infrastructure.external.elma_budget_client import ElmaBudgetFileClient
from app.infrastructure.external.elma_client import ElmaAnalyticsClient
from app.infrastructure.external.elma_state_adapter import ElmaClosedStateAdapter
from app.infrastructure.external.n8n_client import N8nWebhookClient
from app.infrastructure.persistence.database import create_engine
from app.infrastructure.persistence.unit_of_work import AnalyticsUnitOfWorkFactory

logger = get_logger(__name__)

#: Имена логгеров слоёв.
USE_CASE_LOGGER_NAME = "analytics.use_case"


@dataclass(slots=True)
class Container:
    """Собранные зависимости сервиса; владеет ресурсами (HTTP-клиенты, пул БД)."""

    settings: Settings
    engine: AsyncEngine
    elma: ElmaAnalyticsClient
    webhook: N8nWebhookClient
    prepare_run: PrepareRunUseCase
    save_summary: SaveSummaryUseCase
    get_summaries: GetSummariesUseCase
    complete_run: CompleteRunUseCase
    fail_run: FailRunUseCase
    query_reports: QueryReportsUseCase
    refresh: RefreshUseCase
    budget_files: ElmaBudgetFileClient | None = None
    refresh_closed: RefreshClosedReportUseCase | None = None
    query_closed: QueryClosedReportUseCase | None = None
    prepare_closed: PrepareClosedReportUseCase | None = None
    closed_summaries: GetClosedSummariesUseCase | None = None
    save_closed_summary: SaveClosedSummaryUseCase | None = None
    complete_closed: CompleteClosedReportUseCase | None = None
    fail_closed: FailClosedReportUseCase | None = None
    refresh_project: RefreshProjectReportUseCase | None = None
    query_project: QueryProjectReportUseCase | None = None
    prepare_project: PrepareProjectReportUseCase | None = None
    project_summaries: GetProjectSummariesUseCase | None = None
    save_project_summary: SaveProjectSummaryUseCase | None = None
    complete_project: CompleteProjectReportUseCase | None = None
    fail_project: FailProjectReportUseCase | None = None

    async def shutdown(self) -> None:
        """Освобождает ресурсы."""
        await self.elma.aclose()
        await self.webhook.aclose()
        if self.budget_files is not None:
            await self.budget_files.aclose()
        await self.engine.dispose()
        logger.info("analytics_container_shutdown")


def build_container(settings: Settings) -> Container:
    """Собирает зависимости сервиса (адаптеры → use case)."""
    engine = create_engine(settings)
    elma = ElmaAnalyticsClient(settings)
    budget_files = ElmaBudgetFileClient(settings)
    webhook = N8nWebhookClient(timeout_sec=settings.analytics_n8n_timeout_sec)
    uow_factory = AnalyticsUnitOfWorkFactory(engine)
    use_case_logger = StructuredLogger(logging.getLogger(USE_CASE_LOGGER_NAME))
    state = ElmaClosedStateAdapter(
        elma=elma,
        namespace=settings.closed_state_namespace,
        app_code=settings.closed_state_app,
        external_id=settings.closed_state_external_id,
    )

    return Container(
        settings=settings,
        engine=engine,
        elma=elma,
        webhook=webhook,
        prepare_run=PrepareRunUseCase(
            elma=elma,
            uow_factory=uow_factory,
            logger=use_case_logger,
        ),
        save_summary=SaveSummaryUseCase(
            uow_factory=uow_factory,
            logger=use_case_logger,
        ),
        get_summaries=GetSummariesUseCase(
            uow_factory=uow_factory,
            logger=use_case_logger,
        ),
        complete_run=CompleteRunUseCase(
            uow_factory=uow_factory,
            logger=use_case_logger,
            retention_days=settings.analytics_retention_days,
        ),
        fail_run=FailRunUseCase(
            uow_factory=uow_factory,
            logger=use_case_logger,
        ),
        query_reports=QueryReportsUseCase(
            uow_factory=uow_factory,
            logger=use_case_logger,
        ),
        refresh=RefreshUseCase(
            uow_factory=uow_factory,
            webhook=webhook,
            webhook_url=settings.analytics_n8n_webhook_url,
            api_token=settings.analytics_api_token,
            logger=use_case_logger,
        ),
        budget_files=budget_files,
        refresh_closed=RefreshClosedReportUseCase(
            uow_factory=uow_factory,
            webhook=webhook,
            state=state,
            logger=use_case_logger,
            webhook_url=settings.closed_reports_n8n_webhook_url,
            api_token=settings.analytics_api_token,
        ),
        query_closed=QueryClosedReportUseCase(
            uow_factory=uow_factory,
            logger=use_case_logger,
        ),
        prepare_closed=PrepareClosedReportUseCase(
            elma=elma,
            elma_common=elma,
            budget_files=budget_files,
            uow_factory=uow_factory,
            logger=use_case_logger,
        ),
        closed_summaries=GetClosedSummariesUseCase(
            uow_factory=uow_factory,
            logger=use_case_logger,
        ),
        save_closed_summary=SaveClosedSummaryUseCase(
            uow_factory=uow_factory,
            logger=use_case_logger,
        ),
        complete_closed=CompleteClosedReportUseCase(
            uow_factory=uow_factory,
            state=state,
            logger=use_case_logger,
            retention_days=settings.analytics_retention_days,
        ),
        fail_closed=FailClosedReportUseCase(
            uow_factory=uow_factory,
            state=state,
            logger=use_case_logger,
        ),
        refresh_project=RefreshProjectReportUseCase(
            uow_factory=uow_factory,
            webhook=webhook,
            logger=use_case_logger,
            webhook_url=settings.project_reports_n8n_webhook_url,
            api_token=settings.analytics_api_token,
        ),
        query_project=QueryProjectReportUseCase(
            uow_factory=uow_factory,
            logger=use_case_logger,
        ),
        prepare_project=PrepareProjectReportUseCase(
            elma=elma,
            elma_common=elma,
            budget_files=budget_files,
            uow_factory=uow_factory,
            logger=use_case_logger,
        ),
        project_summaries=GetProjectSummariesUseCase(
            uow_factory=uow_factory,
            logger=use_case_logger,
        ),
        save_project_summary=SaveProjectSummaryUseCase(
            uow_factory=uow_factory,
            logger=use_case_logger,
        ),
        complete_project=CompleteProjectReportUseCase(
            uow_factory=uow_factory,
            logger=use_case_logger,
            retention_days=settings.analytics_retention_days,
        ),
        fail_project=FailProjectReportUseCase(
            uow_factory=uow_factory,
            logger=use_case_logger,
        ),
    )


def describe_settings(settings: Settings) -> dict[str, Any]:
    """Снимок конфигурации для лога запуска (без секретов)."""
    return {
        "app_port": settings.app_port,
        "log_level": settings.log_level,
        "postgres_host": settings.postgres_host,
        "postgres_db": settings.postgres_db,
        "elma_base_url": sanitize_url(settings.elma_base_url_normalized),
        "elma_token_configured": bool(settings.elma_token),
        "elma_request_timeout_sec": settings.elma_request_timeout_sec,
        "elma_max_retries": settings.elma_max_retries,
        "analytics_api_token_configured": bool(settings.analytics_api_token),
        "analytics_retention_days": settings.analytics_retention_days,
        "analytics_n8n_webhook_configured": settings.n8n_is_configured,
        "closed_n8n_webhook_configured": settings.closed_n8n_is_configured,
        "project_n8n_webhook_configured": settings.project_n8n_is_configured,
        "closed_state_app": settings.closed_state_app,
        "closed_budget_elma_base_url": sanitize_url(settings.budget_elma_base_url),
        "closed_budget_elma_token_configured": bool(settings.budget_elma_token),
    }


__all__ = ["Container", "build_container", "describe_settings"]
