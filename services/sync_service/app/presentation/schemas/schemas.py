"""
Схемы ответов API синхронизации.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class HealthResponse(BaseModel):
    """Ответ healthcheck ``GET /``."""

    status: str = Field(description="Статус сервиса", examples=["ok"])
    service: str = Field(description="Имя сервиса")


class SyncRunResponse(BaseModel):
    """Итог ручного запуска сверки ``POST /api/v1/sync/run``."""

    status: str = Field(description="accepted | running | completed | failed")
    result: dict[str, Any] | None = Field(
        default=None,
        description="Итог цикла: scanned, enqueued, skipped_no_file, errors и т.д.",
    )
    detail: str | None = Field(default=None, description="Пояснение статуса")


class SyncStatusResponse(BaseModel):
    """Текущее состояние фонового цикла ``GET /api/v1/sync/status``."""

    enabled: bool = Field(description="Включён ли фоновый цикл (SYNC_ENABLED)")
    schedule_time: str = Field(description="Время начала суточного прогона HH:MM (SYNC_SCHEDULE_TIME)")
    schedule_end_time: str = Field(
        default="08:00",
        description="Время окончания ночного добора HH:MM (SYNC_SCHEDULE_END_TIME)",
    )
    schedule_tz: str = Field(description="Часовой пояс расписания (SYNC_SCHEDULE_TZ)")
    max_tasks_per_cycle: int = Field(description="Сколько документов берётся за один добор")
    running: bool = Field(description="Выполняется ли цикл прямо сейчас")
    cycles_total: int = Field(description="Сколько циклов выполнено с момента старта")
    last_started_at: str | None = Field(default=None, description="Начало последнего цикла, UTC")
    last_finished_at: str | None = Field(default=None, description="Окончание последнего цикла, UTC")
    last_result: dict[str, Any] | None = Field(
        default=None,
        description="Итог последнего завершённого цикла",
    )
    last_error: str | None = Field(default=None, description="Ошибка последнего цикла")
