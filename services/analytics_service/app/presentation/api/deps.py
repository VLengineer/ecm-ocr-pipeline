"""DI-зависимости HTTP-слоя analytics_service.

Контейнер создаётся в lifespan и кладётся в ``app.state``; тесты подменяют
его через ``app.state`` / ``app.dependency_overrides``.
"""

from __future__ import annotations

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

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
from app.core.config import Settings, settings as default_settings
from app.core.container import Container
from app.core.security import verify_api_token

#: Схема авторизации для Swagger UI.
http_bearer = HTTPBearer(auto_error=False)

#: Ключи ``app.state``.
CONTAINER_STATE_KEY = "analytics_container"
SETTINGS_STATE_KEY = "analytics_settings"


def get_container(request: Request) -> Container:
    """Контейнер приложения.

    Raises:
        HTTPException: 503, если контейнер не собран.
    """
    container = getattr(request.app.state, CONTAINER_STATE_KEY, None)
    if container is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Analytics container is not initialized",
        )
    return container


def get_settings(request: Request) -> Settings:
    """Настройки приложения (из ``app.state`` либо из окружения)."""
    return getattr(request.app.state, SETTINGS_STATE_KEY, None) or default_settings


async def require_api_token(
    credentials: HTTPAuthorizationCredentials | None = Depends(http_bearer),
    current_settings: Settings = Depends(get_settings),
) -> None:
    """Bearer-авторизация ``ANALYTICS_API_TOKEN`` на всех эндпоинтах кроме ``GET /``.

    Raises:
        HTTPException: 401 при отсутствующем или неверном токене.
    """
    token = credentials.credentials if credentials is not None else None
    if not verify_api_token(current_settings, token):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing token",
            headers={"WWW-Authenticate": "Bearer"},
        )


def get_prepare_run(container: Container = Depends(get_container)) -> PrepareRunUseCase:
    """Use case подготовки прогона."""
    return container.prepare_run


def get_complete_run(container: Container = Depends(get_container)) -> CompleteRunUseCase:
    """Use case завершения прогона."""
    return container.complete_run


def get_fail_run(container: Container = Depends(get_container)) -> FailRunUseCase:
    """Use case фиксации ошибки прогона."""
    return container.fail_run


def get_summaries_use_case(
    container: Container = Depends(get_container),
) -> GetSummariesUseCase:
    """Use case чтения сводки прогона."""
    return container.get_summaries


def get_query_reports(
    container: Container = Depends(get_container),
) -> QueryReportsUseCase:
    """Use case чтения отчётов."""
    return container.query_reports


def get_refresh(container: Container = Depends(get_container)) -> RefreshUseCase:
    """Use case ручного запуска."""
    return container.refresh


def get_save_summary(
    container: Container = Depends(get_container),
) -> SaveSummaryUseCase:
    """Use case сохранения summary."""
    return container.save_summary


def get_closed_refresh(
    container: Container = Depends(get_container),
) -> RefreshClosedReportUseCase:
    """Use case запуска формирования закрытого отчёта."""
    return container.refresh_closed


def get_closed_query(
    container: Container = Depends(get_container),
) -> QueryClosedReportUseCase:
    """Use case чтения закрытого отчёта."""
    return container.query_closed


def get_closed_prepare(
    container: Container = Depends(get_container),
) -> PrepareClosedReportUseCase:
    """Use case подготовки закрытого отчёта."""
    return container.prepare_closed


def get_closed_summaries(
    container: Container = Depends(get_container),
) -> GetClosedSummariesUseCase:
    """Use case выжимок закрытого прогона."""
    return container.closed_summaries


def get_closed_save_summary(
    container: Container = Depends(get_container),
) -> SaveClosedSummaryUseCase:
    """Use case сохранения выжимки закрытого прогона."""
    return container.save_closed_summary


def get_closed_complete(
    container: Container = Depends(get_container),
) -> CompleteClosedReportUseCase:
    """Use case завершения закрытого отчёта."""
    return container.complete_closed


def get_closed_fail(
    container: Container = Depends(get_container),
) -> FailClosedReportUseCase:
    """Use case ошибки закрытого отчёта."""
    return container.fail_closed


def get_project_refresh(
    container: Container = Depends(get_container),
) -> RefreshProjectReportUseCase:
    """Use case запуска формирования отчёта по проектам."""
    return container.refresh_project


def get_project_query(
    container: Container = Depends(get_container),
) -> QueryProjectReportUseCase:
    """Use case чтения отчёта по проектам."""
    return container.query_project


def get_project_prepare(
    container: Container = Depends(get_container),
) -> PrepareProjectReportUseCase:
    """Use case подготовки отчёта по проектам."""
    return container.prepare_project


def get_project_summaries(
    container: Container = Depends(get_container),
) -> GetProjectSummariesUseCase:
    """Use case выжимок прогона по проектам."""
    return container.project_summaries


def get_project_save_summary(
    container: Container = Depends(get_container),
) -> SaveProjectSummaryUseCase:
    """Use case сохранения выжимки по проекту."""
    return container.save_project_summary


def get_project_complete(
    container: Container = Depends(get_container),
) -> CompleteProjectReportUseCase:
    """Use case завершения отчёта по проектам."""
    return container.complete_project


def get_project_fail(
    container: Container = Depends(get_container),
) -> FailProjectReportUseCase:
    """Use case ошибки отчёта по проектам."""
    return container.fail_project
