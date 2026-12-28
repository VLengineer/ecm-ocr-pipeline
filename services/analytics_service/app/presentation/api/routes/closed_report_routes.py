"""Маршруты API отчёта по успешно закрытым сделкам.

Все эндпоинты под ``/api/v1/closed-reports`` защищены Bearer
``ANALYTICS_API_TOKEN``. Роуты тонкие: разбирают вход, вызывают use case,
отдают JSON. См. ``services/docs/CLOSED_REPORT_CONTRACT.md``.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends, Query, status

from app.application.use_cases.closed_report_lifecycle import (
    CompleteClosedReportUseCase,
    FailClosedReportUseCase,
    GetClosedSummariesUseCase,
    QueryClosedReportUseCase,
    SaveClosedSummaryUseCase,
)
from app.application.use_cases.prepare_closed_report import PrepareClosedReportUseCase
from app.application.use_cases.refresh_closed_report import RefreshClosedReportUseCase
from app.presentation.api.deps import (
    get_closed_complete,
    get_closed_fail,
    get_closed_prepare,
    get_closed_query,
    get_closed_refresh,
    get_closed_save_summary,
    get_closed_summaries,
    require_api_token,
)
from app.presentation.schemas.closed_schemas import (
    CompleteClosedReportRequest,
    FailClosedReportRequest,
    RefreshClosedReportRequest,
    SaveClosedSummaryRequest,
)

router = APIRouter(
    prefix="/api/v1/closed-reports",
    tags=["ClosedDealsReport"],
    dependencies=[Depends(require_api_token)],
)


@router.post(
    "/refresh",
    status_code=status.HTTP_200_OK,
    summary="Запустить формирование отчёта по закрытым сделкам",
)
async def refresh(
    body: RefreshClosedReportRequest | None = Body(default=None),
    use_case: RefreshClosedReportUseCase = Depends(get_closed_refresh),
) -> dict[str, Any]:
    """Создаёт прогон, обновляет состояние и запускает n8n webhook."""
    raw_from = body.period_from if body is not None else None
    raw_to = body.period_to if body is not None else None
    return await use_case.execute(raw_from, raw_to)


@router.get("/latest", summary="Последний прогон (или за период)")
async def latest(
    period_from: str | None = Query(default=None),
    period_to: str | None = Query(default=None),
    use_case: QueryClosedReportUseCase = Depends(get_closed_query),
) -> dict[str, Any]:
    """Последний прогон; с параметрами периода — последний за период."""
    has_period = period_from is not None or period_to is not None
    return await use_case.latest(period_from, period_to, has_period=has_period)


@router.get("/runs/{run_id}", summary="Прогон по идентификатору")
async def run_by_id(
    run_id: str,
    use_case: QueryClosedReportUseCase = Depends(get_closed_query),
) -> dict[str, Any]:
    """Состояние и отчёт прогона."""
    return await use_case.by_run(run_id)


@router.post("/runs/{run_id}/prepare", summary="Подготовить детерминированный отчёт")
async def prepare(
    run_id: str,
    use_case: PrepareClosedReportUseCase = Depends(get_closed_prepare),
) -> dict[str, Any]:
    """Собирает отчёт из ELMA и пакеты фактов для LLM."""
    return await use_case.execute(run_id)


@router.get(
    "/runs/{run_id}/summaries",
    summary="Выжимки и статистика прогона",
)
async def summaries(
    run_id: str,
    use_case: GetClosedSummariesUseCase = Depends(get_closed_summaries),
) -> dict[str, Any]:
    """Выжимки по сделкам и цифры отчёта для синтеза."""
    return await use_case.execute(run_id)


@router.post(
    "/runs/{run_id}/deals/{deal_id}/summary",
    summary="Сохранить выжимку по сделке",
)
async def save_summary(
    run_id: str,
    deal_id: str,
    body: SaveClosedSummaryRequest,
    use_case: SaveClosedSummaryUseCase = Depends(get_closed_save_summary),
) -> dict[str, str]:
    """Сохраняет ответ LLM или ошибку анализа по сделке."""
    return await use_case.execute(run_id, deal_id, body.model_dump())


@router.post("/runs/{run_id}/complete", summary="Завершить формирование отчёта")
async def complete(
    run_id: str,
    body: CompleteClosedReportRequest | None = Body(default=None),
    use_case: CompleteClosedReportUseCase = Depends(get_closed_complete),
) -> dict[str, str]:
    """Вливает выжимки и синтез, переводит прогон в ready."""
    payload = body.model_dump() if body is not None else {}
    return await use_case.execute(run_id, payload)


@router.post("/runs/{run_id}/fail", summary="Пометить прогон как ошибочный")
async def fail(
    run_id: str,
    body: FailClosedReportRequest | None = Body(default=None),
    use_case: FailClosedReportUseCase = Depends(get_closed_fail),
) -> dict[str, str]:
    """Переводит прогон в error и обновляет состояние."""
    payload = body.model_dump() if body is not None else {}
    return await use_case.execute(run_id, payload)
