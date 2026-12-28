"""Сборка итогового отчёта недели из snapshot + summary.

Отчёт детерминирован: одна и та же БД даёт один и тот же JSON. Сделки
с ``summary_status='ok'`` идут с полями LLM; ошибочные и незавершённые
(``pending``) — с пустыми полями, ``error`` и в списке ``errors``.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

from app.domain.constants import (
    DEAL_STATUS_NAMES,
    INCOMPLETE_ANALYSIS_ERROR,
    MAX_REPORT_TASK_ITEMS,
)
from app.domain.models.analytics import DealRow, RunInfo
from app.domain.services.money import cents_to_rub
from app.domain.services.statistics import compute_stats
from app.domain.services.timestamps import iso_or_none

#: Ранжирование риска для сортировки сделок отчёта.
_RISK_RANK: dict[str | None, int] = {
    "high": 0,
    "medium": 1,
    "low": 2,
    None: 3,
}

#: Поля summary, которые переносятся в отчёт.
_SUMMARY_TEXT_FIELDS = ("movement", "summary", "next_step")


def build_report(
    run: RunInfo,
    deals: list[DealRow],
    synthesis: dict[str, Any],
    model: str | None,
    body_errors: list[dict[str, Any]] | None,
    generated_at: datetime,
) -> dict[str, Any]:
    """Собирает report JSON по контракту."""
    normalized = [_normalize_deal(deal) for deal in deals]
    stats = compute_stats(normalized)

    report_deals = [_report_deal(deal) for deal in normalized]
    report_deals.sort(key=_deal_sort_key)

    errors = _collect_errors(normalized, body_errors)
    return {
        "week_start": run.week_start.isoformat(),
        "week_end": (run.week_start + timedelta(days=6)).isoformat(),
        "window_start": iso_or_none(run.window_start),
        "window_end": iso_or_none(run.window_end),
        "generated_at": generated_at.isoformat(),
        "model": model or run.model,
        "status": "completed",
        "stats": stats,
        "overview": str(synthesis.get("overview") or ""),
        "key_risks": _str_list(synthesis.get("key_risks")),
        "recommendations": _str_list(synthesis.get("recommendations")),
        "deals": report_deals,
        "errors": errors,
    }


def _normalize_deal(deal: DealRow) -> DealRow:
    """Незавершённая (pending) сделка на complete считается ошибочной."""
    if deal.summary_status == "ok":
        return deal
    if deal.summary_status == "error":
        return deal
    return DealRow(
        deal_id=deal.deal_id,
        name=deal.name,
        status_code=deal.status_code,
        amount_cents=deal.amount_cents,
        owner_id=deal.owner_id,
        owner_name=deal.owner_name,
        snapshot=deal.snapshot,
        summary=None,
        summary_status="error",
        summary_error=deal.summary_error or INCOMPLETE_ANALYSIS_ERROR,
        summary_model=deal.summary_model,
    )


def _report_deal(deal: DealRow) -> dict[str, Any]:
    """Сделка отчёта: snapshot фактов + поля summary (или пустые при ошибке)."""
    snapshot = deal.snapshot if isinstance(deal.snapshot, dict) else {}
    ok = deal.summary_status == "ok" and isinstance(deal.summary, dict)
    summary = deal.summary if ok and isinstance(deal.summary, dict) else {}

    tasks = _tasks_block(snapshot)
    entry: dict[str, Any] = {
        "deal_id": deal.deal_id,
        "name": deal.name or snapshot.get("name") or "",
        "url": snapshot.get("url") or "",
        "status_code": deal.status_code or snapshot.get("status_code"),
        "status_name": snapshot.get("status_name")
        or DEAL_STATUS_NAMES.get(deal.status_code or "", deal.status_code or ""),
        "amount_rub": cents_to_rub(deal.amount_cents),
        "owner_id": deal.owner_id,
        "owner_name": deal.owner_name or snapshot.get("owner_name"),
        "priority": snapshot.get("priority"),
        "companies": _list(snapshot.get("companies")),
        "score": _score(summary.get("score")) if ok else None,
        "risk_level": _risk_level(summary.get("risk_level")) if ok else None,
        "movement": _text(summary.get("movement")) if ok else "",
        "summary": _text(summary.get("summary")) if ok else "",
        "risks": _str_list(summary.get("risks")) if ok else [],
        "next_step": _text(summary.get("next_step")) if ok else "",
        "tasks": tasks,
        "contracts": _list(snapshot.get("contracts")),
        "offers": _list(snapshot.get("offers")),
        "facts": snapshot.get("facts") if isinstance(snapshot.get("facts"), dict) else {},
        "summary_status": "ok" if ok else "error",
        "error": None if ok else (deal.summary_error or INCOMPLETE_ANALYSIS_ERROR),
    }
    return entry


def _tasks_block(snapshot: dict[str, Any]) -> dict[str, Any]:
    """Блок задач сделки: счётчики из facts и до 20 уникальных задач."""
    facts = snapshot.get("facts") if isinstance(snapshot.get("facts"), dict) else {}
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for group in ("tasks_open", "tasks_window"):
        for raw in _list(snapshot.get(group)):
            if not isinstance(raw, dict):
                continue
            task_id = str(raw.get("id") or "")
            if task_id and task_id in seen:
                continue
            if task_id:
                seen.add(task_id)
            items.append(_task_item(raw))
            if len(items) >= MAX_REPORT_TASK_ITEMS:
                break
        if len(items) >= MAX_REPORT_TASK_ITEMS:
            break
    return {
        "open": int(facts.get("open_tasks") or 0),
        "in_window": int(facts.get("tasks_in_window") or 0),
        "overdue": int(facts.get("overdue_tasks") or 0),
        "items": items,
    }


def _task_item(raw: dict[str, Any]) -> dict[str, Any]:
    """Элемент ``deals[].tasks.items`` (контракт: без description)."""
    return {
        "id": raw.get("id"),
        "name": raw.get("name"),
        "template": raw.get("template"),
        "state": raw.get("state"),
        "due_date": raw.get("due_date"),
        "overdue": bool(raw.get("overdue")),
        "performer_name": raw.get("performer_name"),
    }


def _collect_errors(
    deals: list[DealRow],
    body_errors: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    """Ошибки отчёта: все error-сделки из БД плюс присланные без дублей."""
    errors: list[dict[str, Any]] = []
    known_deal_ids: set[str] = set()
    seen_keys: set[tuple[str, str]] = set()

    for deal in deals:
        if deal.summary_status != "error":
            continue
        text = deal.summary_error or INCOMPLETE_ANALYSIS_ERROR
        item = {
            "deal_id": deal.deal_id,
            "name": deal.name or "",
            "error": text,
        }
        errors.append(item)
        known_deal_ids.add(deal.deal_id)
        seen_keys.add((deal.deal_id, text))

    for raw in body_errors or []:
        if not isinstance(raw, dict):
            continue
        deal_id = str(raw.get("deal_id") or "")
        text = str(raw.get("error") or "")
        key = (deal_id, text)
        if key in seen_keys or (deal_id and deal_id in known_deal_ids):
            continue
        seen_keys.add(key)
        errors.append(
            {
                "deal_id": deal_id or None,
                "name": str(raw.get("name") or ""),
                "error": text,
            },
        )
    return errors


def _deal_sort_key(deal: dict[str, Any]) -> tuple[int, int, str]:
    """Сортировка: high → medium → low → без риска, внутри score по убыванию."""
    rank = _RISK_RANK.get(deal.get("risk_level"), 3)
    score = deal.get("score")
    negative_score = -int(score) if isinstance(score, (int, float)) else 1
    return rank, negative_score, str(deal.get("deal_id") or "")


def _score(value: Any) -> int | None:
    """Score 0–100; нечисловое → None."""
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = int(round(float(value)))
    except (TypeError, ValueError):
        return None
    return max(0, min(100, number))


def _risk_level(value: Any) -> str | None:
    """Допустимые уровни риска: high/medium/low."""
    if isinstance(value, str) and value in ("high", "medium", "low"):
        return value
    return None


def _text(value: Any) -> str:
    """Строковое поле summary."""
    if value is None:
        return ""
    return value if isinstance(value, str) else str(value)


def _str_list(value: Any) -> list[str]:
    """Нормализует списки synthesis/summary к ``list[str]``."""
    if not isinstance(value, list):
        return []
    return [str(item) for item in value if item is not None]


def _list(value: Any) -> list[Any]:
    """Список либо пустой список."""
    return value if isinstance(value, list) else []


def summarize_deal(deal: DealRow) -> dict[str, Any]:
    """Строка ``GET /runs/{run_id}/summaries``."""
    ok = deal.summary_status == "ok" and isinstance(deal.summary, dict)
    snapshot = deal.snapshot if isinstance(deal.snapshot, dict) else {}
    return {
        "deal_id": deal.deal_id,
        "name": deal.name or snapshot.get("name"),
        "status_code": deal.status_code or snapshot.get("status_code"),
        "status_name": snapshot.get("status_name")
        or DEAL_STATUS_NAMES.get(deal.status_code or "", deal.status_code or ""),
        "amount_rub": cents_to_rub(deal.amount_cents),
        "owner_id": deal.owner_id,
        "owner_name": deal.owner_name or snapshot.get("owner_name"),
        "summary_status": deal.summary_status,
        "summary": deal.summary if ok else None,
        "summary_error": _summary_error(deal, ok),
    }


def _summary_error(deal: DealRow, ok: bool) -> str | None:
    """Текст ошибки для /summaries: pending — None, error — текст или заглушка."""
    if ok:
        return None
    if deal.summary_status == "error":
        return deal.summary_error or INCOMPLETE_ANALYSIS_ERROR
    return deal.summary_error


def week_end_for(week_start: date) -> date:
    """Воскресенье недели отчёта."""
    return week_start + timedelta(days=6)
