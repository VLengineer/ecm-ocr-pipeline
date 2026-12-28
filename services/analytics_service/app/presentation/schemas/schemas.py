"""Схемы запросов и ответов API аналитики."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class HealthResponse(BaseModel):
    """Ответ healthcheck ``GET /``."""

    status: str
    service: str


class PrepareRunRequest(BaseModel):
    """Тело ``POST /api/v1/analytics/runs``."""

    week_start: str | None = Field(
        default=None,
        description="Понедельник недели YYYY-MM-DD (по умолчанию — текущий по Europe/Moscow)",
    )


class SaveSummaryRequest(BaseModel):
    """Тело ``POST /runs/{run_id}/deals/{deal_id}/summary``."""

    summary: dict[str, Any] | None = Field(default=None, description="Ответ LLM по сделке")
    model: str | None = Field(default=None, description="Модель LLM")
    error: str | None = Field(default=None, description="Текст ошибки LLM")


class CompleteRunRequest(BaseModel):
    """Тело ``POST /runs/{run_id}/complete``."""

    synthesis: dict[str, Any] = Field(default_factory=dict)
    model: str | None = Field(default=None)
    errors: list[dict[str, Any]] = Field(default_factory=list)


class FailRunRequest(BaseModel):
    """Тело ``POST /runs/{run_id}/fail``."""

    error: str | None = Field(default=None)


class StatusResponse(BaseModel):
    """Простые ответы-статусы."""

    status: str
