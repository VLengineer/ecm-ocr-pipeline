"""Use cases жизненного цикла отчёта по проектам.

* ``QueryProjectReportUseCase`` — чтение последнего прогона / по id;
* ``GetProjectSummariesUseCase`` — выжимки и статистика для n8n;
* ``SaveProjectSummaryUseCase`` — сохранение LLM-выжимки по проекту;
* ``CompleteProjectReportUseCase`` — вливание выжимок и синтеза, ``ready``;
* ``FailProjectReportUseCase`` — перевод прогона в ``error``.

Все use case возвращают плоские dict по контракту и не знают про FastAPI.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from typing import Any

from app.domain.errors import ConflictError, NotFoundError, ValidationError
from app.domain.models.analytics import ProjectRun
from app.domain.ports.analytics_ports import (
    AnalyticsUnitOfWorkFactoryPort,
    JsonLoggerPort,
)
from app.domain.services.project_report import (
    AI_ERROR,
    AI_OK,
    AI_SKIPPED,
    STATE_ERROR,
    STATE_FORMING,
    STATE_READY,
    apply_project_ai_results,
    filter_report_categories,
    project_ai_status,
)

from app.domain.services.project_scope import (
    CATEGORY_ALL,
    REQUEST_CATEGORIES,
)

#: Сообщение об ошибке категории.
CATEGORY_ERROR = "category must be one of: all, tc, other"


def utc_now() -> datetime:
    """Текущее время UTC."""
    return datetime.now(timezone.utc)


class QueryProjectReportUseCase:
    """Чтение состояния/отчёта прогона по проектам."""

    def __init__(
        self,
        *,
        uow_factory: AnalyticsUnitOfWorkFactoryPort,
        logger: JsonLoggerPort,
        clock=utc_now,
    ) -> None:
        self._uow_factory = uow_factory
        self._logger = logger
        self._clock = clock

    async def latest(self, raw_category: str | None) -> dict[str, Any]:
        """Последний прогон (with category); 404, если прогонов нет."""
        category = _parse_query_category(raw_category)
        search_categories: tuple[str, ...] = (
            (CATEGORY_ALL,) if category == CATEGORY_ALL else (category, CATEGORY_ALL)
        )
        async with self._uow_factory.create() as uow:
            run = await uow.project_repository.get_latest_project_run(
                search_categories,
            )
        if run is None:
            raise NotFoundError("report not found")
        payload = _run_payload(run)
        payload["report"] = filter_report_categories(run.report, category)
        payload["category"] = category
        return payload

    async def by_run(self, run_id: str) -> dict[str, Any]:
        """Прогон по id; 404, если нет."""
        async with self._uow_factory.create() as uow:
            run = await uow.project_repository.get_project_run(run_id)
        if run is None:
            raise NotFoundError(f"project report run {run_id} not found")
        return _run_payload(run)


class GetProjectSummariesUseCase:
    """Выжимки и статистика прогона для n8n (синтез по категориям)."""

    def __init__(
        self,
        *,
        uow_factory: AnalyticsUnitOfWorkFactoryPort,
        logger: JsonLoggerPort,
    ) -> None:
        self._uow_factory = uow_factory
        self._logger = logger

    async def execute(self, run_id: str) -> dict[str, Any]:
        """Проекты прогона с выжимками и цифры отчёта по категориям."""
        async with self._uow_factory.create() as uow:
            run = await uow.project_repository.get_project_run(run_id)
            if run is None:
                raise NotFoundError(f"project report run {run_id} not found")
            items = await uow.project_repository.list_project_items(run_id)
        report = run.report if isinstance(run.report, dict) else {}
        report_categories = report.get("categories")
        report_categories = (
            report_categories if isinstance(report_categories, Mapping) else {}
        )
        categories: dict[str, Any] = {}
        for category in report_categories:
            categories[str(category)] = {
                "projects": [],
                "stats": _stats_for(report_categories, str(category)),
            }
        for item in items:
            block = categories.get(item.category)
            if block is None:
                block = categories[item.category] = {
                    "projects": [],
                    "stats": _stats_for(report_categories, item.category),
                }
            block["projects"].append(
                {
                    "project_id": item.project_id,
                    "name": item.name,
                    "status": item.summary_status,
                    "summary": item.summary,
                    "error": item.summary_error,
                },
            )
        for block in categories.values():
            block["projects"].sort(
                key=lambda project: (
                    str(project.get("name") or "").casefold(),
                    str(project.get("project_id") or ""),
                ),
            )
        return {"run_id": run_id, "categories": categories}


class SaveProjectSummaryUseCase:
    """Сохранение LLM-выжимки по проекту (внутренний, n8n)."""

    def __init__(
        self,
        *,
        uow_factory: AnalyticsUnitOfWorkFactoryPort,
        logger: JsonLoggerPort,
    ) -> None:
        self._uow_factory = uow_factory
        self._logger = logger

    async def execute(
        self,
        run_id: str,
        project_id: str,
        body: Mapping[str, Any],
    ) -> dict[str, str]:
        """Сохраняет summary/error; 404/409 по контракту."""
        summary = (
            dict(body.get("summary"))
            if isinstance(body.get("summary"), Mapping)
            else None
        )
        error_text = body.get("error")
        model = body.get("model")
        if summary is not None:
            summary_status = AI_OK
            summary_error = None
        else:
            summary_status = AI_ERROR
            summary_error = str(
                error_text or "неизвестная ошибка анализа",
            )[:1000]
        async with self._uow_factory.create() as uow:
            async with uow.transaction():
                run = await uow.project_repository.get_project_run(run_id)
                if run is None:
                    raise NotFoundError(f"project report run {run_id} not found")
                if run.state != STATE_FORMING:
                    raise ConflictError(
                        f"project report run {run_id} is {run.state}, not forming",
                    )
                saved = await uow.project_repository.save_project_summary(
                    run_id,
                    project_id,
                    summary=summary,
                    summary_status=summary_status,
                    summary_error=summary_error,
                    summary_model=str(model) if model else None,
                )
        if not saved:
            raise NotFoundError(f"project {project_id} not found in run {run_id}")
        self._logger.info(
            "project_report_summary_saved",
            run_id=run_id,
            project_id=project_id,
            status=summary_status,
        )
        return {"status": "ok"}


class CompleteProjectReportUseCase:
    """Завершение отчёта по проектам: выжимки + синтез → ``ready``."""

    def __init__(
        self,
        *,
        uow_factory: AnalyticsUnitOfWorkFactoryPort,
        logger: JsonLoggerPort,
        retention_days: int,
        clock=utc_now,
    ) -> None:
        self._uow_factory = uow_factory
        self._logger = logger
        self._retention_days = retention_days
        self._clock = clock

    async def execute(self, run_id: str, body: Mapping[str, Any]) -> dict[str, str]:
        """Вливает выжимки/синтез в report, переводит в ``ready``.

        Raises:
            NotFoundError: прогон не найден.
            ConflictError: прогон не ``forming``.
        """
        synthesis = (
            body.get("synthesis") if isinstance(body.get("synthesis"), Mapping) else {}
        )
        model = _clean(body.get("model"))
        body_errors = (
            body.get("errors") if isinstance(body.get("errors"), list) else []
        )
        async with self._uow_factory.create() as uow:
            async with uow.transaction():
                run = await uow.project_repository.get_project_run(run_id)
                if run is None:
                    raise NotFoundError(f"project report run {run_id} not found")
                if run.state != STATE_FORMING:
                    raise ConflictError(
                        f"project report run {run_id} is {run.state}, not forming",
                    )
                items = await uow.project_repository.list_project_items(run_id)
                summaries = {
                    item.project_id: {
                        "status": item.summary_status,
                        "summary": item.summary,
                        "error": item.summary_error,
                    }
                    for item in items
                }
                base_report = run.report if isinstance(run.report, dict) else {}
                report = apply_project_ai_results(
                    base_report,
                    summaries,
                    synthesis,
                    model,
                    body_errors,
                )
                report["state"] = STATE_READY
                ai_status = project_ai_status(report)
                ai_error = _ai_error_text(ai_status)
                completed = await uow.project_repository.complete_project_run(
                    run_id,
                    report=report,
                    ai_status=ai_status,
                    ai_error=ai_error,
                    model=model,
                )
                if not completed:
                    raise ConflictError(
                        f"project report run {run_id} is no longer forming",
                    )
                await uow.project_repository.delete_project_retention(
                    self._clock() - timedelta(days=self._retention_days),
                )
        self._logger.info(
            "project_report_completed",
            run_id=run_id,
            ai_status=ai_status,
            projects_total=sum(
                len(block.get("projects") or ())
                for block in (report.get("categories") or {}).values()
                if isinstance(block, Mapping)
            ),
        )
        return {"status": STATE_READY, "run_id": run_id}


class FailProjectReportUseCase:
    """Перевод прогона по проектам в ``error``."""

    def __init__(
        self,
        *,
        uow_factory: AnalyticsUnitOfWorkFactoryPort,
        logger: JsonLoggerPort,
    ) -> None:
        self._uow_factory = uow_factory
        self._logger = logger

    async def execute(self, run_id: str, body: Mapping[str, Any]) -> dict[str, str]:
        """Ставит ``error`` с текстом ошибки."""
        raw_error = body.get("error")
        error_text = str(raw_error or "формирование отчёта не удалось")[:1000]
        async with self._uow_factory.create() as uow:
            async with uow.transaction():
                run = await uow.project_repository.get_project_run(run_id)
                if run is None:
                    raise NotFoundError(f"project report run {run_id} not found")
                await uow.project_repository.fail_project_run(run_id, error_text)
        self._logger.warning(
            "project_report_failed",
            run_id=run_id,
            error=error_text,
        )
        return {"status": STATE_ERROR, "run_id": run_id}


def _run_payload(run: ProjectRun) -> dict[str, Any]:
    """Ответ API по прогону (без фильтрации категорий)."""
    report = run.report if isinstance(run.report, dict) else None
    generated_at = None
    if report is not None:
        raw_generated = report.get("generated_at")
        if isinstance(raw_generated, str):
            generated_at = raw_generated
    return {
        "run_id": run.run_id,
        "state": run.state,
        "ai_status": run.ai_status,
        "category": run.category,
        "limit_per_category": run.limit_per_category,
        "generated_at": generated_at,
        "error": run.error,
        "ai_error": run.ai_error,
        "model": run.model,
        "report": report,
    }


def _parse_query_category(raw: str | None) -> str:
    """Категория запроса ``/latest``: пусто → ``all``; неизвестная → 400."""
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return CATEGORY_ALL
    value = str(raw).strip().lower()
    if value not in REQUEST_CATEGORIES:
        raise ValidationError(CATEGORY_ERROR)
    return value


def _stats_for(
    report_categories: Mapping[str, Any],
    category: str,
) -> dict[str, Any]:
    """``stats`` категории из детерминированного отчёта."""
    raw_block = report_categories.get(category)
    if isinstance(raw_block, Mapping):
        stats = raw_block.get("stats")
        if isinstance(stats, Mapping):
            return dict(stats)
    return {}


def _ai_error_text(ai_status: str) -> str | None:
    """Текст ``ai_error`` по итоговому статусу ИИ."""
    if ai_status == AI_ERROR:
        return "ни одна ИИ-выжимка не удалась"
    if ai_status == AI_SKIPPED:
        return "нет активных проектов для анализа"
    return None


def _clean(value: Any) -> str | None:
    """Строка или None."""
    if value is None:
        return None
    text = str(value).strip()
    return text or None


__all__ = [
    "CompleteProjectReportUseCase",
    "FailProjectReportUseCase",
    "GetProjectSummariesUseCase",
    "QueryProjectReportUseCase",
    "SaveProjectSummaryUseCase",
]
