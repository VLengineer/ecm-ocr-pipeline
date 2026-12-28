"""Маршруты API аналитики.

Все эндпоинты под ``/api/v1/analytics`` защищены Bearer ``ANALYTICS_API_TOKEN``.
Роуты тонкие: разбирают вход, вызывают use case, отдают JSON.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends, status

from app.application.use_cases.complete_run import CompleteRunUseCase
from app.application.use_cases.fail_run import FailRunUseCase
from app.application.use_cases.get_summaries import GetSummariesUseCase
from app.application.use_cases.prepare_run import PrepareRunUseCase
from app.application.use_cases.query_reports import QueryReportsUseCase
from app.application.use_cases.refresh import RefreshUseCase
from app.application.use_cases.save_summary import SaveSummaryUseCase
from app.presentation.api.deps import (
    get_complete_run,
    get_fail_run,
    get_prepare_run,
    get_query_reports,
    get_refresh,
    get_save_summary,
    get_summaries_use_case,
    require_api_token,
)
from app.presentation.schemas.schemas import (
    CompleteRunRequest,
    FailRunRequest,
    PrepareRunRequest,
    SaveSummaryRequest,
)

router = APIRouter(
    prefix="/api/v1/analytics",
    tags=["Analytics"],
    dependencies=[Depends(require_api_token)],
)


@router.post(
    "/runs",
    status_code=status.HTTP_200_OK,
    summary="Подготовить прогон недельной аналитики",
)
async def prepare_run(
    body: PrepareRunRequest | None = Body(default=None),
    use_case: PrepareRunUseCase = Depends(get_prepare_run),
) -> dict[str, Any]:
    """Собирает пакеты фактов по сделкам и сохраняет прогон."""
    raw_week_start = body.week_start if body is not None else None
    return await use_case.execute(raw_week_start)


@router.post(
    "/runs/{run_id}/deals/{deal_id}/summary",
    summary="Сохранить summary по сделке",
)
async def save_summary(
    run_id: str,
    deal_id: str,
    body: SaveSummaryRequest,
    use_case: SaveSummaryUseCase = Depends(get_save_summary),
) -> dict[str, str]:
    """Сохраняет ответ LLM (или ошибку) по сделке."""
    return await use_case.execute(run_id, deal_id, body.model_dump())


@router.get(
    "/runs/{run_id}/summaries",
    summary="Сделки прогона с summary и статистикой",
)
async def get_summaries(
    run_id: str,
    use_case: GetSummariesUseCase = Depends(get_summaries_use_case),
) -> dict[str, Any]:
    """Отдаёт summary всех сделок и детерминированный ``stats``."""
    return await use_case.execute(run_id)


@router.post(
    "/runs/{run_id}/complete",
    summary="Собрать и сохранить итоговый отчёт",
)
async def complete_run(
    run_id: str,
    body: CompleteRunRequest | None = Body(default=None),
    use_case: CompleteRunUseCase = Depends(get_complete_run),
) -> dict[str, str]:
    """Собирает report JSON, сохраняет и закрывает прогон."""
    payload = body.model_dump() if body is not None else {}
    return await use_case.execute(run_id, payload)


@router.post(
    "/runs/{run_id}/fail",
    summary="Пометить прогон как failed",
)
async def fail_run(
    run_id: str,
    body: FailRunRequest | None = Body(default=None),
    use_case: FailRunUseCase = Depends(get_fail_run),
) -> dict[str, str]:
    """Ветка ошибок n8n: переводит run в ``failed``."""
    payload = body.model_dump() if body is not None else {}
    return await use_case.execute(run_id, payload)


@router.get("/weeks", summary="Список готовых отчётов")
async def list_weeks(
    use_case: QueryReportsUseCase = Depends(get_query_reports),
) -> dict[str, Any]:
    """Готовые недели, новые первыми."""
    return await use_case.weeks()


@router.get("/latest", summary="Последний отчёт")
async def latest_report(
    use_case: QueryReportsUseCase = Depends(get_query_reports),
) -> dict[str, Any]:
    """Последний отчёт по ``generated_at``; 404, если отчётов нет."""
    return await use_case.latest()


@router.get("/reports/{week_start}", summary="Отчёт по неделе")
async def report_by_week(
    week_start: str,
    use_case: QueryReportsUseCase = Depends(get_query_reports),
) -> dict[str, Any]:
    """Сохранённый report JSON; 404, если нет."""
    return await use_case.report(week_start)


@router.post("/refresh", summary="Ручной запуск через n8n webhook")
async def refresh(
    use_case: RefreshUseCase = Depends(get_refresh),
) -> dict[str, str]:
    """Вызывает n8n webhook; 503, если не настроен; 409 при активном run."""
    return await use_case.execute()
