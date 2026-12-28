"""Схемы запросов и ответов API отчёта по успешно закрытым сделкам."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class RefreshClosedReportRequest(BaseModel):
    """Тело ``POST /api/v1/closed-reports/refresh``."""

    period_from: str | None = Field(
        default=None,
        description="Начало периода YYYY-MM-DD (по умолчанию — 1 января текущего года)",
    )
    period_to: str | None = Field(
        default=None,
        description="Конец периода YYYY-MM-DD (по умолчанию — 31 декабря текущего года)",
    )


class SaveClosedSummaryRequest(BaseModel):
    """Тело ``POST /runs/{run_id}/deals/{deal_id}/summary``."""

    summary: dict[str, Any] | None = Field(default=None, description="Ответ LLM по сделке")
    model: str | None = Field(default=None, description="Модель LLM")
    error: str | None = Field(default=None, description="Текст ошибки LLM")


class CompleteClosedReportRequest(BaseModel):
    """Тело ``POST /runs/{run_id}/complete``."""

    synthesis: dict[str, Any] = Field(default_factory=dict)
    model: str | None = Field(default=None)
    errors: list[dict[str, Any]] = Field(default_factory=list)


class FailClosedReportRequest(BaseModel):
    """Тело ``POST /runs/{run_id}/fail``."""

    error: str | None = Field(default=None)
