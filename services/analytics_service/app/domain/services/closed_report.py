"""Сборка отчёта по успешно закрытым сделкам и пакетов фактов для LLM.

Отчёт детерминирован: один и тот же набор фактов даёт один и тот же JSON.
LLM-часть (выжимки по сделкам с задачами и общий синтез) накладывается
поверх детерминированной части и не влияет на цифры.

Вклад сотрудников считается только по завершённым задачам (см.
``contributions.py``); КП, договоры и доп. соглашения выводятся как
информация по сделке и в процент вклада не входят.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

from app.domain.constants import DEAL_STATUS_NAMES, TASK_TEMPLATE_NAMES
from app.domain.models.analytics import (
    Addendum,
    BudgetInfo,
    ClosedDealPackage,
    Company,
    Contribution,
    Contract,
    CrmTask,
    Deal,
    Offer,
    User,
)
from app.domain.services.contributions import STATE_CLOSED, build_contributions
from app.domain.services.money import cents_to_rub
from app.domain.services.period import Period
from app.domain.services.timestamps import iso_or_none

#: Статус отчёта «готов».
STATE_READY = "ready"
#: Статус отчёта «ошибка».
STATE_ERROR = "error"
#: Статус отчёта «формируется».
STATE_FORMING = "forming"

#: Код статуса сделки «закрыта успешно».
CLOSED_SUCCESS = "closed_success"

#: Названия статусов бюджета для отчёта.
BUDGET_STATUS_LABELS: dict[str, str] = {
    "ok": "рассчитан",
    "no_file": "бюджет не приложен",
    "empty": "бюджет не заполнен",
    "unparsed": "бюджет не распознан",
}

#: Ограничения текста пакета для LLM.
MAX_NAME_LEN = 300
MAX_TASK_NAME_LEN = 160
MAX_TASKS_FOR_LLM = 15
MAX_TASK_DESC_LEN = 200
MAX_CONTRACTS_FOR_LLM = 15
MAX_OFFERS_FOR_LLM = 10
MAX_COMPANY_LEN = 200


def build_closed_report(
    *,
    period: Period,
    deals: Sequence[Deal],
    tasks_by_deal: Mapping[str, Sequence[CrmTask]],
    contracts_by_deal: Mapping[str, Sequence[Contract]],
    offers_by_deal: Mapping[str, Sequence[Offer]],
    addendums_by_deal: Mapping[str, Sequence[Addendum]],
    budgets_by_deal: Mapping[str, BudgetInfo],
    users: Mapping[str, User],
    summaries: Mapping[str, Mapping[str, Any]] | None = None,
    synthesis: Mapping[str, Any] | None = None,
    model: str | None = None,
    generated_at: datetime,
    errors: Sequence[dict[str, Any]] = (),
) -> dict[str, Any]:
    """Собирает итоговый report JSON по успешно закрытым сделкам.

    Args:
        period: период отчёта (по дате перехода в ``closed_success``).
        deals: сделки в охвате (уже закрытые успешно и попавшие в период).
        tasks_by_deal: задачи по сделкам (все шаблоны и состояния).
        contracts_by_deal: договоры по сделкам.
        offers_by_deal: КП по сделкам.
        addendums_by_deal: доп. соглашения по сделкам.
        budgets_by_deal: разобранный бюджет по сделкам.
        users: пользователи для имён.
        summaries: LLM-выжимки по сделкам: ``{deal_id: {summary | error}}``.
        synthesis: общий ИИ-синтез ``{overview, key_risks, recommendations}``.
        model: модель LLM.
        generated_at: момент сборки отчёта.
        errors: ошибки анализа (пробелы данных).
    Returns:
        Report JSON (контракт ``services/docs/CLOSED_REPORT_CONTRACT.md``).
    """
    summary_map = summaries or {}
    report_deals = [
        _report_deal(
            deal=deal,
            tasks=list(tasks_by_deal.get(deal.deal_id, ())),
            contracts=list(contracts_by_deal.get(deal.deal_id, ())),
            offers=list(offers_by_deal.get(deal.deal_id, ())),
            addendums=list(addendums_by_deal.get(deal.deal_id, ())),
            budget=budgets_by_deal.get(deal.deal_id),
            users=users,
            summary=summary_map.get(deal.deal_id),
        )
        for deal in deals
    ]
    report_deals.sort(key=_deal_sort_key)
    return {
        "report_type": "closed_deals",
        "period_from": period.date_from.isoformat(),
        "period_to": period.date_to.isoformat(),
        "period_key": period.key,
        "generated_at": generated_at.isoformat(),
        "state": STATE_READY,
        "model": model,
        "stats": _stats(report_deals),
        "overview": _text((synthesis or {}).get("overview")),
        "key_risks": _str_list((synthesis or {}).get("key_risks")),
        "recommendations": _str_list((synthesis or {}).get("recommendations")),
        "managers": _managers(report_deals),
        "deals": report_deals,
        "errors": [dict(item) for item in errors],
    }


def build_closed_deal_package(
    *,
    deal: Deal,
    tasks: Sequence[CrmTask],
    contracts: Sequence[Contract],
    offers: Sequence[Offer],
    addendums: Sequence[Addendum],
    budget: BudgetInfo | None,
    companies: Mapping[str, Company],
    users: Mapping[str, User],
) -> ClosedDealPackage:
    """Пакет фактов по одной сделке для LLM-выжимки.

    В LLM отправляются только сделки, по которым есть завершённые задачи;
    пакет компактный и не содержит лишних полей.
    """
    contributions = build_contributions(tasks, users)
    closed_tasks = [task for task in tasks if task.state == STATE_CLOSED]
    package: dict[str, Any] = {
        "deal_id": deal.deal_id,
        "name": _clip(deal.name, MAX_NAME_LEN),
        "status_name": deal.status_name or DEAL_STATUS_NAMES.get(
            deal.status_code, deal.status_code,
        ),
        "amount_rub": cents_to_rub(deal.amount_cents),
        "owner_name": _user_name(deal.owner_id, users),
        "closed_at": iso_or_none(deal.status_changed_at),
        "created_at": iso_or_none(deal.created_at),
        "companies": [
            _clip(companies[company_id].name, MAX_COMPANY_LEN)
            for company_id in deal.company_ids
            if company_id in companies
        ],
        "description": _clip(deal.description or "", 600),
        "budget": _budget_payload(budget),
        "contributions": [
            {
                "name": item.user_name,
                "tasks": item.tasks_count,
                "percent": item.percent,
            }
            for item in contributions
        ],
        "tasks": [
            {
                "name": _clip(task.name, MAX_TASK_NAME_LEN),
                "type": TASK_TEMPLATE_NAMES.get(task.template, task.template),
                "closed_at": iso_or_none(task.updated_at),
                "performer": _user_name(task.performer_id, users),
                "description": _clip(task.description, MAX_TASK_DESC_LEN),
            }
            for task in closed_tasks[:MAX_TASKS_FOR_LLM]
        ],
        "tasks_total": len(closed_tasks),
        "contracts": [
            {
                "kind": contract.kind,
                "name": _clip(contract.name, 200),
                "number": contract.number,
                "status": contract.status_name,
                "amount_rub": cents_to_rub(contract.amount_cents),
                "date": iso_or_none(contract.date),
            }
            for contract in contracts[:MAX_CONTRACTS_FOR_LLM]
        ],
        "offers": [
            {
                "name": _clip(offer.name, 200),
                "status": offer.status_name,
                "created_at": iso_or_none(offer.created_at),
            }
            for offer in offers[:MAX_OFFERS_FOR_LLM]
        ],
        "addendums": [
            {
                "name": _clip(addendum.name, 200),
                "number": addendum.number,
                "status": addendum.status_name,
                "date": iso_or_none(addendum.date),
            }
            for addendum in addendums[:MAX_OFFERS_FOR_LLM]
        ],
    }
    return ClosedDealPackage(deal_id=deal.deal_id, name=deal.name, package=package)


def _report_deal(
    *,
    deal: Deal,
    tasks: list[CrmTask],
    contracts: list[Contract],
    offers: list[Offer],
    addendums: list[Addendum],
    budget: BudgetInfo | None,
    users: Mapping[str, User],
    summary: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Одна сделка отчёта: факты + вклад + документы + LLM-выжимка."""
    contributions = build_contributions(tasks, users)
    summary = summary or {}
    summary_ok = summary.get("status") == "ok" and isinstance(
        summary.get("summary"), Mapping,
    )
    summary_payload = summary.get("summary") if summary_ok else None
    return {
        "deal_id": deal.deal_id,
        "name": deal.name,
        "url": deal.url,
        "status_code": deal.status_code,
        "status_name": deal.status_name
        or DEAL_STATUS_NAMES.get(deal.status_code, deal.status_code),
        "amount_rub": cents_to_rub(deal.amount_cents),
        "owner_id": deal.owner_id,
        "owner_name": _user_name(deal.owner_id, users),
        "closed_at": iso_or_none(deal.status_changed_at),
        "created_at": iso_or_none(deal.created_at),
        "budget": _budget_payload(budget),
        "contribution_status": "ok" if contributions else "no_data",
        "contributions": [
            {
                "user_id": item.user_id,
                "user_name": item.user_name,
                "tasks_count": item.tasks_count,
                "percent": item.percent,
            }
            for item in contributions
        ],
        "tasks_total": len(tasks),
        "tasks_closed": sum(1 for task in tasks if task.state == STATE_CLOSED),
        "offers": [_offer_payload(offer) for offer in offers],
        "contracts": [_contract_payload(contract) for contract in contracts],
        "addendums": [_addendum_payload(addendum) for addendum in addendums],
        "ai": {
            "status": "ok" if summary_ok else ("error" if summary else "pending"),
            "score": _number(summary_payload.get("score")) if summary_ok else None,
            "movement": _text(summary_payload.get("movement")) if summary_ok else "",
            "summary": _text(summary_payload.get("summary")) if summary_ok else "",
            "risks": _str_list(summary_payload.get("risks")) if summary_ok else [],
            "next_step": _text(summary_payload.get("next_step")) if summary_ok else "",
            "error": None if summary_ok else _summary_error(summary),
        },
    }


def _budget_payload(budget: BudgetInfo | None) -> dict[str, Any]:
    """Блок бюджета сделки для отчёта."""
    if budget is None:
        return {
            "status": "no_file",
            "status_label": BUDGET_STATUS_LABELS["no_file"],
            "amount_rub": None,
        }
    payload: dict[str, Any] = {
        "status": budget.status,
        "status_label": BUDGET_STATUS_LABELS.get(budget.status, budget.status),
        "amount_rub": cents_to_rub(budget.amount_cents),
    }
    if budget.source_file_name:
        payload["source_file"] = budget.source_file_name
    if budget.source_sheet:
        payload["source_sheet"] = budget.source_sheet
    return payload


def _offer_payload(offer: Offer) -> dict[str, Any]:
    """КП сделки для отчёта."""
    return {
        "id": offer.offer_id,
        "name": offer.name,
        "status_name": offer.status_name,
        "created_at": iso_or_none(offer.created_at),
    }


def _contract_payload(contract: Contract) -> dict[str, Any]:
    """Договор сделки для отчёта."""
    return {
        "id": contract.contract_id,
        "name": contract.name,
        "kind": contract.kind,
        "kind_label": "Исходящий договор"
        if contract.kind == "outgoing_contract"
        else "Входящий договор",
        "number": contract.number,
        "status_name": contract.status_name,
        "amount_rub": cents_to_rub(contract.amount_cents),
        "date": iso_or_none(contract.date),
    }


def _addendum_payload(addendum: Addendum) -> dict[str, Any]:
    """Доп. соглашение сделки для отчёта."""
    return {
        "id": addendum.addendum_id,
        "name": addendum.name,
        "number": addendum.number,
        "status_name": addendum.status_name,
        "date": iso_or_none(addendum.date),
    }


def _managers(deals: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Группировка сделок по менеджерам (ответственным)."""
    groups: dict[str, dict[str, Any]] = {}
    for deal in deals:
        owner_id = deal.get("owner_id") or ""
        owner_name = deal.get("owner_name") or "Ответственный не указан"
        key = owner_id or owner_name
        group = groups.get(key)
        if group is None:
            group = groups[key] = {
                "user_id": owner_id or None,
                "user_name": owner_name,
                "deals_count": 0,
                "amount_total_rub": 0.0,
                "budget_total_rub": 0.0,
                "deals_with_tasks": 0,
                "deals_with_budget": 0,
                "deal_ids": [],
            }
        group["deals_count"] += 1
        group["deal_ids"].append(deal["deal_id"])
        group["amount_total_rub"] += deal.get("amount_rub") or 0.0
        budget = deal.get("budget") or {}
        group["budget_total_rub"] += budget.get("amount_rub") or 0.0
        if deal.get("contribution_status") == "ok":
            group["deals_with_tasks"] += 1
        if budget.get("status") == "ok":
            group["deals_with_budget"] += 1
    result = list(groups.values())
    for group in result:
        group["amount_total_rub"] = round(group["amount_total_rub"], 2)
        group["budget_total_rub"] = round(group["budget_total_rub"], 2)
    result.sort(key=_manager_sort_key)
    return result


def _stats(deals: list[dict[str, Any]]) -> dict[str, Any]:
    """Сводные цифры отчёта."""
    amount_total = 0.0
    budget_total = 0.0
    deals_with_tasks = 0
    deals_with_budget = 0
    budget_missing = 0
    budget_unparsed = 0
    ai_ok = 0
    ai_error = 0
    ai_pending = 0
    managers: set[str] = set()
    for deal in deals:
        amount_total += deal.get("amount_rub") or 0.0
        budget = deal.get("budget") or {}
        if budget.get("status") == "ok":
            deals_with_budget += 1
            budget_total += budget.get("amount_rub") or 0.0
        elif budget.get("status") == "no_file":
            budget_missing += 1
        else:
            budget_unparsed += 1
        if deal.get("contribution_status") == "ok":
            deals_with_tasks += 1
        ai = deal.get("ai") or {}
        status = ai.get("status")
        if status == "ok":
            ai_ok += 1
        elif status == "error":
            ai_error += 1
        else:
            ai_pending += 1
        if deal.get("owner_id"):
            managers.add(deal["owner_id"])
    return {
        "deals_total": len(deals),
        "managers_total": len(managers),
        "deals_with_tasks": deals_with_tasks,
        "deals_with_budget": deals_with_budget,
        "budget_missing": budget_missing,
        "budget_unparsed": budget_unparsed,
        "amount_total_rub": round(amount_total, 2),
        "budget_total_rub": round(budget_total, 2),
        "ai_ok": ai_ok,
        "ai_error": ai_error,
        "ai_pending": ai_pending,
    }


def apply_ai_results(
    report: Mapping[str, Any],
    *,
    summaries: Mapping[str, Mapping[str, Any]],
    synthesis: Mapping[str, Any],
    model: str | None,
    errors: Sequence[dict[str, Any]] = (),
) -> dict[str, Any]:
    """Вливает LLM-выжимки и синтез в детерминированный отчёт.

    Возвращает новый dict (исходный report не мутируется). Цифры, вклад и
    документы не меняются — меняется только блок ``ai`` у сделок, ``stats.ai_*``,
    ``overview``/``key_risks``/``recommendations`` и ``model``.
    """
    result = dict(report)
    deals = [dict(deal) for deal in report.get("deals") or ()]
    for deal in deals:
        summary = summaries.get(str(deal.get("deal_id") or ""))
        deal["ai"] = _ai_block(summary)
    result["deals"] = deals
    result["stats"] = _stats(deals)
    result["overview"] = _text(synthesis.get("overview"))
    result["key_risks"] = _str_list(synthesis.get("key_risks"))
    result["recommendations"] = _str_list(synthesis.get("recommendations"))
    result["model"] = model or report.get("model")
    result["errors"] = [dict(item) for item in errors] or list(
        report.get("errors") or (),
    )
    result["ai_status"] = ai_status_from_deals(deals)
    return result


def ai_status_from_deals(deals: Sequence[Mapping[str, Any]]) -> str:
    """Итоговый статус ИИ: ``ok``/``error``/``skipped``."""
    statuses = [
        (deal.get("ai") or {}).get("status")
        for deal in deals
        if isinstance(deal.get("ai"), Mapping)
    ]
    if not statuses or all(status == "pending" for status in statuses):
        return "skipped"
    if any(status == "ok" for status in statuses):
        return "ok"
    return "error"

def _ai_block(summary: Mapping[str, Any] | None) -> dict[str, Any]:
    """Блок ``ai`` сделки по сохранённой выжимке."""
    if not summary or summary.get("status") in (None, "pending"):
        return {
            "status": "pending",
            "score": None,
            "movement": "",
            "summary": "",
            "risks": [],
            "next_step": "",
            "error": None,
        }
    ok = summary.get("status") == "ok" and isinstance(
        summary.get("summary"), Mapping,
    )
    payload = summary.get("summary") if ok else None
    return {
        "status": "ok" if ok else "error",
        "score": _number(payload.get("score")) if ok else None,
        "movement": _text(payload.get("movement")) if ok else "",
        "summary": _text(payload.get("summary")) if ok else "",
        "risks": _str_list(payload.get("risks")) if ok else [],
        "next_step": _text(payload.get("next_step")) if ok else "",
        "error": None if ok else _summary_error(summary),
    }




def _deal_sort_key(deal: Mapping[str, Any]) -> tuple[str, float, str]:
    """Сортировка сделок: ответственный, затем дата закрытия (новые выше)."""
    closed = str(deal.get("closed_at") or "")
    amount = float(deal.get("amount_rub") or 0.0)
    return str(deal.get("owner_name") or ""), -amount, closed


def _manager_sort_key(group: Mapping[str, Any]) -> tuple[float, str]:
    """Сортировка менеджеров: сумма сделок по убыванию, затем имя."""
    return -float(group.get("amount_total_rub") or 0.0), str(
        group.get("user_name") or "",
    )


def _user_name(user_id: str | None, users: Mapping[str, User]) -> str | None:
    """Имя пользователя по id или ``None``."""
    if not user_id:
        return None
    user = users.get(user_id)
    return user.name if user is not None else None


def _summary_error(summary: Mapping[str, Any]) -> str | None:
    """Текст ошибки LLM-выжимки."""
    error = summary.get("error")
    if isinstance(error, str) and error.strip():
        return error.strip()
    return None


def _text(value: Any) -> str:
    """Текст поля (не строка → пусто)."""
    return str(value).strip() if isinstance(value, str) else ""


def _str_list(value: Any) -> list[str]:
    """Список строк из произвольного значения."""
    if not isinstance(value, (list, tuple)):
        return []
    return [str(item).strip() for item in value if str(item).strip()]


def _number(value: Any) -> float | None:
    """Число или ``None``."""
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _clip(value: str | None, limit: int) -> str:
    """Обрезка строки до предела."""
    text = str(value or "")
    return text if len(text) <= limit else text[:limit]


__all__ = [
    "BUDGET_STATUS_LABELS",
    "CLOSED_SUCCESS",
    "STATE_ERROR",
    "STATE_FORMING",
    "STATE_READY",
    "build_closed_deal_package",
    "build_closed_report",
]
