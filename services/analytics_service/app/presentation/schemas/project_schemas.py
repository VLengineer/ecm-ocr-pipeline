"""Схемы запросов API отчёта по проектам."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class RefreshProjectReportRequest(BaseModel):
    """Тело ``POST /api/v1/project-reports/refresh``."""

    category: str | None = Field(
        default="all",
        description="Категория отчёта: all | tc | other (по умолчанию all)",
    )
    limit: int | None = Field(
        default=0,
        description="Максимум проектов на категорию (0/пусто = все)",
    )


class SaveProjectSummaryRequest(BaseModel):
    """Тело ``POST /runs/{run_id}/projects/{project_id}/summary``."""

    summary: dict[str, Any] | None = Field(
        default=None,
        description="Ответ LLM по проекту",
    )
    model: str | None = Field(default=None, description="Модель LLM")
    error: str | None = Field(default=None, description="Текст ошибки LLM")


class CompleteProjectReportRequest(BaseModel):
    """Тело ``POST /runs/{run_id}/complete``."""

    synthesis: dict[str, Any] = Field(default_factory=dict)
    model: str | None = Field(default=None)
    errors: list[dict[str, Any]] = Field(default_factory=list)


class FailProjectReportRequest(BaseModel):
    """Тело ``POST /runs/{run_id}/fail``."""

    error: str | None = Field(default=None)
