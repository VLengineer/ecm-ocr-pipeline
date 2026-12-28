"""Use case сохранения summary по сделке.

``POST /runs/{run_id}/deals/{deal_id}/summary``.
"""

from __future__ import annotations

from typing import Any

from app.application.use_cases.run_guard import ensure_run_active, require_run
from app.domain.errors import NotFoundError, ValidationError
from app.domain.ports.analytics_ports import (
    AnalyticsUnitOfWorkFactoryPort,
    JsonLoggerPort,
)

#: Допустимые уровни риска (контракт summary).
VALID_RISK_LEVELS: frozenset[str] = frozenset({"low", "medium", "high"})


class SaveSummaryUseCase:
    """Сохраняет ответ LLM по сделке (``summary_status=ok`` либо ``error``)."""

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
        body: dict[str, Any],
    ) -> dict[str, str]:
        """Проверяет run и сохраняет summary/error.

        Raises:
            NotFoundError: run или сделка не найдены.
            ConflictError: run уже completed/failed.
            ValidationError: не передан ни summary, ни error.
        """
        summary, error_text = self._extract(body)
        async with self._uow_factory.create() as uow:
            async with uow.transaction():
                run = require_run(await uow.repository.get_run(run_id), run_id)
                ensure_run_active(run, "save summary")
                if run.status == "prepared":
                    await uow.repository.update_run_status(run_id, "in_progress")

                if error_text is not None:
                    saved = await uow.repository.save_summary(
                        run_id=run_id,
                        deal_id=deal_id,
                        summary=None,
                        summary_status="error",
                        summary_error=error_text,
                        summary_model=_model(body),
                    )
                else:
                    saved = await uow.repository.save_summary(
                        run_id=run_id,
                        deal_id=deal_id,
                        summary=summary,
                        summary_status="ok",
                        summary_error=None,
                        summary_model=_model(body),
                    )
                if not saved:
                    raise NotFoundError(f"deal {deal_id} not found in run {run_id}")

        self._logger.info(
            "analytics_summary_saved",
            run_id=run_id,
            deal_id=deal_id,
            summary_status="error" if error_text is not None else "ok",
        )
        return {"status": "ok"}

    @staticmethod
    def _extract(body: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
        """Определяет режим: summary (ok) или error (текст)."""
        error_text = body.get("error")
        if error_text:
            return None, str(error_text)
        summary = body.get("summary")
        if summary is None:
            raise ValidationError("summary or error is required")
        if not isinstance(summary, dict):
            raise ValidationError("summary must be an object")
        normalized = _normalize_summary(summary)
        return normalized, None


def _normalize_summary(summary: dict[str, Any]) -> dict[str, Any]:
    """Нормализует summary: score 0–100, risk_level из допустимых, risks — список."""
    raw_score = summary.get("score")
    score: int | None = None
    if isinstance(raw_score, (int, float)) and not isinstance(raw_score, bool):
        score = max(0, min(100, int(round(raw_score))))
    risk_level = summary.get("risk_level")
    if isinstance(risk_level, str) and risk_level.lower() in VALID_RISK_LEVELS:
        risk_level = risk_level.lower()
    elif isinstance(risk_level, str) and risk_level.strip():
        # Неизвестный уровень не теряем, но нормализуем к lower.
        risk_level = risk_level.strip().lower()
    else:
        risk_level = None

    risks = summary.get("risks")
    if isinstance(risks, list):
        normalized_risks = [str(item) for item in risks if item is not None]
    elif isinstance(risks, str) and risks:
        normalized_risks = [risks]
    else:
        normalized_risks = []

    return {
        "score": score,
        "risk_level": risk_level,
        "movement": _text(summary.get("movement")),
        "summary": _text(summary.get("summary")),
        "risks": normalized_risks,
        "next_step": _text(summary.get("next_step")),
    }


def _text(value: Any) -> str:
    """Строковое поле либо пустая строка."""
    if value is None:
        return ""
    return value if isinstance(value, str) else str(value)


def _model(body: dict[str, Any]) -> str | None:
    """Имя модели из тела запроса."""
    value = body.get("model")
    if value is None:
        return None
    text = str(value).strip()
    return text or None
