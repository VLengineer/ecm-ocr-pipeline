"""Сборка пакета фактов по сделке (snapshot для ``analytics_deals``).

Пакет самодостаточен: по нему LLM делает выжимку, а complete собирает отчёт
без повторного обращения к ELMA365.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime

from app.domain.constants import DEAL_STATUS_NAMES, OPEN_LEAD_STATUS_IDS
from app.domain.models.analytics import (
    Company,
    Contract,
    CrmTask,
    Deal,
    Offer,
    User,
)
from app.domain.services.money import cents_to_rub
from app.domain.services.task_rules import (
    is_open,
    is_overdue,
    select_open_tasks,
    select_window_tasks,
    task_payload,
    truncate_description,
)
from app.domain.services.timestamps import iso_or_none

#: Значения перечисления status, означающие «закрыта неуспешно/успешно».
_CLOSED_ENUM_VALUES = frozenset({"closed_failure", "closed_success"})


def build_deal_package(
    deal: Deal,
    tasks: list[CrmTask],
    contracts: list[Contract],
    offers: list[Offer],
    companies: Mapping[str, Company],
    users: Mapping[str, User],
    window_start: datetime,
    window_end: datetime,
    now: datetime,
    owner_name: str | None,
) -> dict[str, object]:
    """Собирает JSON-пакет фактов по одной сделке (контракт API runs)."""
    window_tasks = select_window_tasks(tasks, window_start, window_end)
    open_tasks = select_open_tasks(tasks, now)
    open_count = sum(1 for task in tasks if is_open(task))
    overdue_count = sum(1 for task in tasks if is_overdue(task, now))
    window_count = sum(
        1
        for task in tasks
        if task.updated_at is not None
        and window_start <= task.updated_at < window_end
        and task.state in {"closed", "in_progress", "cancel"}
    )

    package: dict[str, object] = {
        "deal_id": deal.deal_id,
        "name": deal.name,
        "url": deal.url,
        "status_code": deal.status_code,
        "status_name": deal.status_name or DEAL_STATUS_NAMES.get(deal.status_code, deal.status_code),
        "status_stage_name": deal.status_stage_name,
        "amount_rub": cents_to_rub(deal.amount_cents),
        "owner_id": deal.owner_id,
        "owner_name": owner_name,
        "priority": deal.priority,
        "companies": _company_names(deal, companies),
        "description": truncate_description(deal.description),
        "created_at": iso_or_none(deal.created_at),
        "updated_at": iso_or_none(deal.updated_at),
        "last_activity_at": iso_or_none(deal.last_activity_at),
        "data_quality": _data_quality(deal),
        "tasks_window": [
            task_payload(task, users, now) for task in window_tasks
        ],
        "tasks_open": [task_payload(task, users, now) for task in open_tasks],
        "contracts": [_contract_payload(contract) for contract in contracts],
        "offers": [_offer_payload(offer) for offer in offers],
        "facts": {
            "open_tasks": open_count,
            "overdue_tasks": overdue_count,
            "tasks_in_window": window_count,
            "has_contract": bool(contracts),
            "has_offer": bool(offers),
        },
    }
    return package


def _company_names(deal: Deal, companies: Mapping[str, Company]) -> list[str]:
    """Названия компаний сделки в порядке ссылок ``_companies``."""
    names: list[str] = []
    for company_id in deal.company_ids:
        company = companies.get(company_id)
        if company is not None:
            names.append(company.name)
    return names


def _data_quality(deal: Deal) -> list[str]:
    """Замечания к качеству данных сделки (например, enum vs __status)."""
    notes: list[str] = []
    if (
        deal.status_code in _CLOSED_ENUM_VALUES
        and deal.status_id in OPEN_LEAD_STATUS_IDS
    ):
        notes.append(
            f"status enum={deal.status_code} при открытом __status",
        )
    return notes


def _contract_payload(contract: Contract) -> dict[str, object]:
    """Пакет договора для отчёта."""
    return {
        "id": contract.contract_id,
        "name": contract.name,
        "kind": contract.kind,
        "status_name": contract.status_name,
        "amount_rub": cents_to_rub(contract.amount_cents),
        "number": contract.number,
        "date": iso_or_none(contract.date),
    }


def _offer_payload(offer: Offer) -> dict[str, object]:
    """Пакет коммерческого предложения."""
    return {
        "id": offer.offer_id,
        "name": offer.name,
        "status_name": offer.status_name,
        "created_at": iso_or_none(offer.created_at),
    }
