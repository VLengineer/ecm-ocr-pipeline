"""
Маршруты синхронизации.

``POST /api/v1/sync/run`` — ручной запуск полной сверки. Нужен для проверки
и для аварийного «догнать сейчас», не дожидаясь часового таймера.
Защищён тем же JWT, что и API ``ocr_service``.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, status

from app.application.services.sync_runner import SyncRunner
from app.core.config import Settings
from app.presentation.api.deps import get_current_user, get_runner, get_settings
from app.presentation.schemas.schemas import SyncRunResponse, SyncStatusResponse

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/sync", tags=["Sync"])


@router.post(
    "/run",
    response_model=SyncRunResponse,
    status_code=status.HTTP_200_OK,
    summary="Запустить полную сверку вручную",
    description=(
        "Выполняет один цикл полной сверки ELMA365 с журналом индексации и "
        "ставит недостающие документы в очередь task. Требует JWT-авторизацию. "
        "Если цикл уже выполняется — отвечает 409."
    ),
)
async def run_sync(
    runner: SyncRunner = Depends(get_runner),
    _current_user: dict = Depends(get_current_user),
) -> SyncRunResponse:
    """Запускает сверку и возвращает её итог.

    Raises:
        HTTPException: 409, если цикл уже идёт или не уложился в таймаут.
    """
    result = await runner.run_manually(wait=True)
    if result is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Sync cycle is already running or did not finish in time",
        )
    return SyncRunResponse(status="completed", result=result.as_dict())


@router.get(
    "/status",
    response_model=SyncStatusResponse,
    status_code=status.HTTP_200_OK,
    summary="Состояние фоновой сверки",
    description="Отдаёт настройки цикла и итог последнего прогона. Требует JWT-авторизацию.",
)
async def sync_status(
    runner: SyncRunner = Depends(get_runner),
    current_settings: Settings = Depends(get_settings),
    _current_user: dict = Depends(get_current_user),
) -> SyncStatusResponse:
    """Возвращает состояние фонового цикла."""
    state = runner.state
    return SyncStatusResponse(
        enabled=runner.enabled,
        schedule_time=runner.schedule_time,
        schedule_end_time=runner.schedule_end_time,
        schedule_tz=runner.schedule_tz,
        max_tasks_per_cycle=current_settings.sync_max_tasks_per_cycle,
        running=state.running,
        cycles_total=state.cycles_total,
        last_started_at=state.as_dict()["last_started_at"],
        last_finished_at=state.as_dict()["last_finished_at"],
        last_result=state.last_result,
        last_error=state.last_error,
    )
