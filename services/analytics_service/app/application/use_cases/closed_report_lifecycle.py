"""Use cases жизненного цикла закрытого отчёта.

* ``QueryClosedReportUseCase`` — чтение последнего прогона / по id;
* ``GetClosedSummariesUseCase`` — выжимки и статистика для n8n;
* ``SaveClosedSummaryUseCase`` — сохранение LLM-выжимки по сделке;
* ``CompleteClosedReportUseCase`` — вливание выжимок и синтеза, ``ready``;
* ``FailClosedReportUseCase`` — перевод прогона в ``error``.

Все use case возвращают плоские dict по контракту и не знают про FastAPI.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from typing import Any

from app.domain.errors import ConflictError, NotFoundError
from app.domain.models.analytics import ClosedRun
from app.domain.ports.analytics_ports import (
    AnalyticsUnitOfWorkFactoryPort,
    ClosedStatePort,
    JsonLoggerPort,
)
from app.domain.services.closed_report import (
    STATE_READY,
    ai_status_from_deals,
    apply_ai_results,
)
from app.domain.services.period import parse_period

#: Статус прогона «формируется».
STATE_FORMING = "forming"
#: Статус прогона «ошибка».
STATE_ERROR = "error"


def utc_now() -> datetime:
    """Текущее время UTC."""
    return datetime.now(timezone.utc)


class QueryClosedReportUseCase:
    """Чтение состояния/отчёта закрытого прогона."""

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

    async def latest(
        self,
        raw_from: str | None,
        raw_to: str | None,
        *,
        has_period: bool = False,
    ) -> dict[str, Any]:
        """Последний прогон (или за период); 404, если прогонов нет."""
        period_key: str | None = None
        if has_period:
            period_key = parse_period(raw_from, raw_to, now=self._clock()).key
        async with self._uow_factory.create() as uow:
            run = await uow.closed_repository.get_latest_closed_run(period_key)
        if run is None:
            raise NotFoundError("report not found")
        return _run_payload(run)

    async def by_run(self, run_id: str) -> dict[str, Any]:
        """Прогон по id; 404, если нет."""
        async with self._uow_factory.create() as uow:
            run = await uow.closed_repository.get_closed_run(run_id)
        if run is None:
            raise NotFoundError(f"closed report run {run_id} not found")
        return _run_payload(run)


class GetClosedSummariesUseCase:
    """Выжимки и статистика прогона для n8n (синтез)."""

    def __init__(
        self,
        *,
        uow_factory: AnalyticsUnitOfWorkFactoryPort,
        logger: JsonLoggerPort,
    ) -> None:
        self._uow_factory = uow_factory
        self._logger = logger

    async def execute(self, run_id: str) -> dict[str, Any]:
        """Сделки прогона с выжимками и цифры отчёта."""
        async with self._uow_factory.create() as uow:
            run = await uow.closed_repository.get_closed_run(run_id)
            if run is None:
                raise NotFoundError(f"closed report run {run_id} not found")
            deals = await uow.closed_repository.list_closed_deals(run_id)
        report = run.report if isinstance(run.report, dict) else {}
        report_deals = {
            str(item.get("deal_id") or ""): item
            for item in report.get("deals") or ()
            if isinstance(item, Mapping)
        }
        payload_deals = []
        for deal in deals:
            report_deal = report_deals.get(deal.deal_id) or {}
            payload_deals.append(
                {
                    "deal_id": deal.deal_id,
                    "name": deal.name,
                    "status": deal.summary_status,
                    "summary": deal.summary,
                    "error": deal.summary_error,
                    "ai": report_deal.get("ai"),
                    "amount_rub": report_deal.get("amount_rub"),
                    "budget": report_deal.get("budget"),
                    "contributions": report_deal.get("contributions") or [],
                    "tasks_closed": report_deal.get("tasks_closed", 0),
                },
            )
        return {
            "run_id": run_id,
            "period_from": run.period_from.isoformat(),
            "period_to": run.period_to.isoformat(),
            "deals": payload_deals,
            "stats": report.get("stats") or {},
        }


class SaveClosedSummaryUseCase:
    """Сохранение LLM-выжимки по сделке (внутренний, n8n)."""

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
        deal_id: str,
        body: Mapping[str, Any],
    ) -> dict[str, str]:
        """Сохраняет summary/error; 404/409 по контракту."""
        summary = body.get("summary") if isinstance(body.get("summary"), Mapping) else None
        error_text = body.get("error")
        model = body.get("model")
        if summary is not None:
            summary_status = "ok"
            summary_error = None
        else:
            summary_status = "error"
            summary_error = str(error_text or "неизвестная ошибка анализа")[:1000]
        async with self._uow_factory.create() as uow:
            async with uow.transaction():
                run = await uow.closed_repository.get_closed_run(run_id)
                if run is None:
                    raise NotFoundError(f"closed report run {run_id} not found")
                if run.state != STATE_FORMING:
                    raise ConflictError(
                        f"closed report run {run_id} is {run.state}, not forming",
                    )
                saved = await uow.closed_repository.save_closed_deal_summary(
                    run_id,
                    deal_id,
                    summary=dict(summary) if summary is not None else None,
                    summary_status=summary_status,
                    summary_error=summary_error,
                    summary_model=str(model) if model else None,
                )
        if not saved:
            raise NotFoundError(f"deal {deal_id} not found in run {run_id}")
        self._logger.info(
            "closed_report_summary_saved",
            run_id=run_id,
            deal_id=deal_id,
            status=summary_status,
        )
        return {"status": "ok"}


class CompleteClosedReportUseCase:
    """Завершение закрытого отчёта: выжимки + синтез → ``ready``."""

    def __init__(
        self,
        *,
        uow_factory: AnalyticsUnitOfWorkFactoryPort,
        state: ClosedStatePort,
        logger: JsonLoggerPort,
        retention_days: int,
        clock=utc_now,
    ) -> None:
        self._uow_factory = uow_factory
        self._state = state
        self._logger = logger
        self._retention_days = retention_days
        self._clock = clock

    async def execute(self, run_id: str, body: Mapping[str, Any]) -> dict[str, str]:
        """Вливает выжимки/синтез в report, переводит в ``ready``.

        Raises:
            NotFoundError: прогон не найден.
            ConflictError: прогон не ``forming``.
        """
        synthesis = body.get("synthesis") if isinstance(body.get("synthesis"), Mapping) else {}
        model = _clean(body.get("model"))
        body_errors = body.get("errors") if isinstance(body.get("errors"), list) else []
        async with self._uow_factory.create() as uow:
            async with uow.transaction():
                run = await uow.closed_repository.get_closed_run(run_id)
                if run is None:
                    raise NotFoundError(f"closed report run {run_id} not found")
                if run.state != STATE_FORMING:
                    raise ConflictError(
                        f"closed report run {run_id} is {run.state}, not forming",
                    )
                deals = await uow.closed_repository.list_closed_deals(run_id)
                summaries = {
                    deal.deal_id: {
                        "status": deal.summary_status,
                        "summary": deal.summary,
                        "error": deal.summary_error,
                    }
                    for deal in deals
                }
                base_report = run.report if isinstance(run.report, dict) else {}
                report = apply_ai_results(
                    base_report,
                    summaries=summaries,
                    synthesis=synthesis,
                    model=model,
                    errors=body_errors,
                )
                report["state"] = STATE_READY
                ai_status = ai_status_from_deals(report.get("deals") or [])
                ai_error = None
                if ai_status == "error":
                    ai_error = "ни одна ИИ-выжимка не удалась"
                elif ai_status == "skipped":
                    ai_error = "нет сделок с завершёнными задачами для анализа"
                completed = await uow.closed_repository.complete_closed_run(
                    run_id,
                    report=report,
                    ai_status=ai_status,
                    ai_error=ai_error,
                    model=model,
                )
                if not completed:
                    raise ConflictError(
                        f"closed report run {run_id} is no longer forming",
                    )
                await uow.closed_repository.delete_closed_retention(
                    self._clock() - timedelta(days=self._retention_days),
                )
        await self._state.update_state(
            {
                "state": STATE_READY,
                "period_from": run.period_from.isoformat(),
                "period_to": run.period_to.isoformat(),
                "run_id": run_id,
                "error": "",
                "ai_status": ai_status,
            },
        )
        self._logger.info(
            "closed_report_completed",
            run_id=run_id,
            ai_status=ai_status,
            deals_total=len(report.get("deals") or ()),
        )
        return {"status": STATE_READY, "run_id": run_id}


class FailClosedReportUseCase:
    """Перевод закрытого прогона в ``error``."""

    def __init__(
        self,
        *,
        uow_factory: AnalyticsUnitOfWorkFactoryPort,
        state: ClosedStatePort,
        logger: JsonLoggerPort,
    ) -> None:
        self._uow_factory = uow_factory
        self._state = state
        self._logger = logger

    async def execute(self, run_id: str, body: Mapping[str, Any]) -> dict[str, str]:
        """Ставит ``error`` и обновляет элемент состояния."""
        raw_error = body.get("error")
        error_text = str(raw_error or "формирование отчёта не удалось")[:1000]
        async with self._uow_factory.create() as uow:
            async with uow.transaction():
                run = await uow.closed_repository.get_closed_run(run_id)
                if run is None:
                    raise NotFoundError(f"closed report run {run_id} not found")
                await uow.closed_repository.fail_closed_run(run_id, error_text)
        await self._state.update_state(
            {
                "state": STATE_ERROR,
                "period_from": run.period_from.isoformat(),
                "period_to": run.period_to.isoformat(),
                "run_id": run_id,
                "error": error_text,
                "ai_status": run.ai_status,
            },
        )
        self._logger.warning(
            "closed_report_failed",
            run_id=run_id,
            error=error_text,
        )
        return {"status": STATE_ERROR, "run_id": run_id}


def _run_payload(run: ClosedRun) -> dict[str, Any]:
    """Ответ API по прогону."""
    return {
        "run_id": run.run_id,
        "state": run.state,
        "ai_status": run.ai_status,
        "period_from": run.period_from.isoformat(),
        "period_to": run.period_to.isoformat(),
        "period_key": run.period_key,
        "error": run.error,
        "ai_error": run.ai_error,
        "model": run.model,
        "created_at": run.created_at.isoformat() if run.created_at else None,
        "completed_at": run.completed_at.isoformat() if run.completed_at else None,
        "report": run.report,
    }


def _clean(value: Any) -> str | None:
    """Строка или None."""
    if value is None:
        return None
    text = str(value).strip()
    return text or None


__all__ = [
    "CompleteClosedReportUseCase",
    "FailClosedReportUseCase",
    "GetClosedSummariesUseCase",
    "QueryClosedReportUseCase",
    "SaveClosedSummaryUseCase",
]
