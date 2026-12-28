"""Маршруты API отчёта по проектам ELMA365.

Все эндпоинты под ``/api/v1/project-reports`` защищены Bearer
``ANALYTICS_API_TOKEN``. Роуты тонкие: разбирают вход, вызывают use case,
отдают JSON. См. ``services/docs/PROJECT_REPORT_CONTRACT.md``.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends, Query, status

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
from app.application.use_cases.refresh_project_report import (
    RefreshProjectReportUseCase,
)
from app.presentation.api.deps import (
    get_project_complete,
    get_project_fail,
    get_project_prepare,
    get_project_query,
    get_project_refresh,
    get_project_save_summary,
    get_project_summaries,
    require_api_token,
)
from app.presentation.schemas.project_schemas import (
    CompleteProjectReportRequest,
    FailProjectReportRequest,
    RefreshProjectReportRequest,
    SaveProjectSummaryRequest,
)

router = APIRouter(
    prefix="/api/v1/project-reports",
    tags=["ProjectsReport"],
    dependencies=[Depends(require_api_token)],
)


@router.post(
    "/refresh",
    status_code=status.HTTP_200_OK,
    summary="Запустить формирование отчёта по проектам",
)
async def refresh(
    body: RefreshProjectReportRequest | None = Body(default=None),
    use_case: RefreshProjectReportUseCase = Depends(get_project_refresh),
) -> dict[str, Any]:
    """Создаёт прогон и запускает n8n webhook."""
    category = body.category if body is not None else None
    limit = body.limit if body is not None else None
    return await use_case.execute(category, limit)


@router.get("/latest", summary="Последний прогон отчёта по проектам")
async def latest(
    category: str | None = Query(
        default=None,
        description="Категория отчёта: tc | other | all (по умолчанию all)",
    ),
    use_case: QueryProjectReportUseCase = Depends(get_project_query),
) -> dict[str, Any]:
    """Последний прогон; с ``category`` — только эта категория отчёта."""
    return await use_case.latest(category)


@router.get("/runs/{run_id}", summary="Прогон по идентификатору")
async def run_by_id(
    run_id: str,
    use_case: QueryProjectReportUseCase = Depends(get_project_query),
) -> dict[str, Any]:
    """Состояние и отчёт прогона."""
    return await use_case.by_run(run_id)


@router.post(
    "/runs/{run_id}/prepare",
    summary="Подготовить детерминированный отчёт по проектам",
)
async def prepare(
    run_id: str,
    use_case: PrepareProjectReportUseCase = Depends(get_project_prepare),
) -> dict[str, Any]:
    """Собирает отчёт из ELMA и пакеты фактов для LLM."""
    return await use_case.execute(run_id)


@router.get(
    "/runs/{run_id}/summaries",
    summary="Выжимки и статистика прогона по проектам",
)
async def summaries(
    run_id: str,
    use_case: GetProjectSummariesUseCase = Depends(get_project_summaries),
) -> dict[str, Any]:
    """Выжимки по проектам и цифры отчёта для синтеза."""
    return await use_case.execute(run_id)


@router.post(
    "/runs/{run_id}/projects/{project_id}/summary",
    summary="Сохранить выжимку по проекту",
)
async def save_summary(
    run_id: str,
    project_id: str,
    body: SaveProjectSummaryRequest,
    use_case: SaveProjectSummaryUseCase = Depends(get_project_save_summary),
) -> dict[str, str]:
    """Сохраняет ответ LLM или ошибку анализа по проекту."""
    return await use_case.execute(run_id, project_id, body.model_dump())


@router.post("/runs/{run_id}/complete", summary="Завершить формирование отчёта")
async def complete(
    run_id: str,
    body: CompleteProjectReportRequest | None = Body(default=None),
    use_case: CompleteProjectReportUseCase = Depends(get_project_complete),
) -> dict[str, str]:
    """Вливает выжимки и синтез, переводит прогон в ready."""
    payload = body.model_dump() if body is not None else {}
    return await use_case.execute(run_id, payload)


@router.post("/runs/{run_id}/fail", summary="Пометить прогон как ошибочный")
async def fail(
    run_id: str,
    body: FailProjectReportRequest | None = Body(default=None),
    use_case: FailProjectReportUseCase = Depends(get_project_fail),
) -> dict[str, str]:
    """Переводит прогон в error."""
    payload = body.model_dump() if body is not None else {}
    return await use_case.execute(run_id, payload)
