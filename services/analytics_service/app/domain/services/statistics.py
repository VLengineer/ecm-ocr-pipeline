"""Детерминированная агрегация статистики по сделкам прогона.

Используется и в ``GET /runs/{run_id}/summaries``, и в итоговом отчёте
(``report.stats``), что гарантирует одинаковые цифры в обоих местах.
"""

from __future__ import annotations

from collections import defaultdict

from app.domain.constants import DEAL_STATUS_NAMES
from app.domain.models.analytics import DealRow
from app.domain.services.money import cents_to_rub

#: Уровни риска в порядке вывода.
RISK_LEVELS: tuple[str, ...] = ("high", "medium", "low")


def compute_stats(deals: list[DealRow]) -> dict[str, object]:
    """Считает ``stats`` по сделкам прогона.

    * ``deals_total`` — число сделок охвата (все строки прогона);
    * ``analyzed_deals`` — summary_status ok;
    * ``failed_deals`` — summary_status error (включая незавершённые);
    * ``by_risk_level`` — только ok-сделки с валидным risk_level.
    """
    analyzed = [deal for deal in deals if deal.summary_status == "ok"]
    failed = [deal for deal in deals if deal.summary_status == "error"]

    open_tasks = 0
    overdue_tasks = 0
    tasks_in_window = 0
    deals_with_tasks = 0
    contracts_linked = 0
    offers_linked = 0
    total_cents = 0

    for deal in deals:
        facts = _facts(deal)
        open_count = int(facts.get("open_tasks") or 0)
        open_tasks += open_count
        overdue_tasks += int(facts.get("overdue_tasks") or 0)
        tasks_in_window += int(facts.get("tasks_in_window") or 0)
        if open_count > 0:
            deals_with_tasks += 1
        if facts.get("has_contract") or deal.snapshot.get("contracts"):
            contracts_linked += 1
        if facts.get("has_offer") or deal.snapshot.get("offers"):
            offers_linked += 1
        total_cents += int(deal.amount_cents or 0)

    return {
        "deals_total": len(deals),
        "analyzed_deals": len(analyzed),
        "failed_deals": len(failed),
        "deals_with_tasks": deals_with_tasks,
        "open_tasks": open_tasks,
        "overdue_tasks": overdue_tasks,
        "tasks_in_window": tasks_in_window,
        "contracts_linked": contracts_linked,
        "offers_linked": offers_linked,
        "amount_total_rub": cents_to_rub(total_cents) or 0.0,
        "by_status": _by_status(deals),
        "by_manager": _by_manager(deals),
        "by_risk_level": _by_risk_level(analyzed),
    }


def _facts(deal: DealRow) -> dict[str, object]:
    """Блок ``facts`` из snapshot сделки."""
    facts = deal.snapshot.get("facts") if deal.snapshot else None
    return facts if isinstance(facts, dict) else {}


def _by_status(deals: list[DealRow]) -> list[dict[str, object]]:
    """Число сделок по ``status_code`` (active/deferred), новые первыми."""
    counts: dict[str, int] = defaultdict(int)
    for deal in deals:
        code = deal.status_code or "unknown"
        counts[code] += 1
    rows = [
        {
            "code": code,
            "name": DEAL_STATUS_NAMES.get(code, code),
            "count": count,
        }
        for code, count in counts.items()
    ]
    rows.sort(key=lambda item: (-int(item["count"]), str(item["code"])))
    return rows


def _by_manager(deals: list[DealRow]) -> list[dict[str, object]]:
    """Агрегация по менеджеру: сделки, сумма, число high-рисков."""
    groups: dict[str, dict[str, object]] = {}
    for deal in deals:
        owner_id = deal.owner_id or ""
        group = groups.setdefault(
            owner_id,
            {
                "owner_id": owner_id or None,
                "owner_name": deal.owner_name,
                "deals": 0,
                "amount_cents": 0,
                "high_risk": 0,
            },
        )
        group["deals"] = int(group["deals"]) + 1
        group["amount_cents"] = int(group["amount_cents"]) + int(deal.amount_cents or 0)
        if _risk_level(deal) == "high" and deal.summary_status == "ok":
            group["high_risk"] = int(group["high_risk"]) + 1
    rows = [
        {
            "owner_id": group["owner_id"],
            "owner_name": group["owner_name"],
            "deals": group["deals"],
            "amount_rub": cents_to_rub(int(group["amount_cents"])) or 0.0,
            "high_risk": group["high_risk"],
        }
        for group in groups.values()
    ]
    rows.sort(key=lambda item: (-int(item["deals"]), str(item["owner_id"] or "")))
    return rows


def _by_risk_level(analyzed: list[DealRow]) -> dict[str, int]:
    """Число ok-сделок по уровню риска; всегда три ключа."""
    result = {level: 0 for level in RISK_LEVELS}
    for deal in analyzed:
        level = _risk_level(deal)
        if level in result:
            result[level] += 1
    return result


def _risk_level(deal: DealRow) -> str | None:
    """Уровень риска из summary сделки."""
    summary = deal.summary if isinstance(deal.summary, dict) else None
    if not summary:
        return None
    value = summary.get("risk_level")
    return value if isinstance(value, str) else None
