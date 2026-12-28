"""Тесты сборки отчёта по успешно закрытым сделкам (``closed_report.py``)."""

from __future__ import annotations

from datetime import datetime, timezone

from app.domain.models.analytics import BudgetInfo, Contribution
from app.domain.services.closed_report import (
    STATE_READY,
    apply_ai_results,
    build_closed_deal_package,
    build_closed_report,
)
from app.domain.services.period import parse_period
from tests.doubles_closed import (
    build_closed_addendum,
    build_closed_contract,
    build_closed_deal,
    build_closed_offer,
    build_closed_task,
    build_closed_user,
)

NOW = datetime(2026, 12, 17, 10, 0, tzinfo=timezone.utc)
PERIOD = parse_period("2026-01-01", "2026-12-31", now=NOW)
USERS = {
    "u1": build_closed_user("u1", "Иванов Иван"),
    "u2": build_closed_user("u2", "Петров Пётр"),
}


def _report(**overrides):
    """Базовый отчёт по одной сделке."""
    kwargs = dict(
        period=PERIOD,
        deals=[build_closed_deal("d1", owner_id="u1")],
        tasks_by_deal={
            "d1": [
                build_closed_task("t1", deal_id="d1", performer_ids=("u1",)),
                build_closed_task("t2", deal_id="d1", performer_ids=("u2",)),
            ],
        },
        contracts_by_deal={"d1": [build_closed_contract("c1")]},
        offers_by_deal={"d1": [build_closed_offer("o1")]},
        addendums_by_deal={"d1": [build_closed_addendum("a1")]},
        budgets_by_deal={
            "d1": BudgetInfo(
                amount_cents=50_000_000,
                status="ok",
                source_file_name="budget.xlsx",
                source_sheet="Лист1",
            ),
        },
        users=USERS,
        generated_at=NOW,
    )
    kwargs.update(overrides)
    return build_closed_report(**kwargs)


class TestBuildClosedReport:
    """Структура и цифры отчёта."""

    def test_report_has_contract_shape(self):
        report = _report()
        assert report["report_type"] == "closed_deals"
        assert report["period_from"] == "2026-01-01"
        assert report["period_to"] == "2026-12-31"
        assert report["period_key"] == "2026-01-01_2026-12-31"
        assert report["state"] == STATE_READY
        assert len(report["deals"]) == 1
        assert report["stats"]["deals_total"] == 1
        assert report["stats"]["managers_total"] == 1
        assert report["stats"]["deals_with_tasks"] == 1
        assert report["stats"]["deals_with_budget"] == 1
        assert report["stats"]["amount_total_rub"] == 1_000_000.0
        assert report["stats"]["budget_total_rub"] == 500_000.0

    def test_deal_contains_contributions_and_documents(self):
        deal = _report()["deals"][0]
        assert deal["owner_name"] == "Иванов Иван"
        assert deal["contribution_status"] == "ok"
        assert {item["user_name"]: item["percent"] for item in deal["contributions"]} == {
            "Иванов Иван": 50.0,
            "Петров Пётр": 50.0,
        }
        assert deal["contracts"][0]["kind_label"] == "Исходящий договор"
        assert deal["contracts"][0]["amount_rub"] == 500_000.0
        assert deal["offers"][0]["name"] == "КП o1"
        assert deal["addendums"][0]["number"] == "№2"
        assert deal["budget"]["status"] == "ok"
        assert deal["budget"]["status_label"] == "рассчитан"
        assert deal["budget"]["amount_rub"] == 500_000.0

    def test_deal_without_tasks_has_no_data_contribution(self):
        report = _report(tasks_by_deal={})
        deal = report["deals"][0]
        assert deal["contribution_status"] == "no_data"
        assert deal["contributions"] == []
        assert report["stats"]["deals_with_tasks"] == 0

    def test_deal_without_budget_file(self):
        report = _report(budgets_by_deal={})
        deal = report["deals"][0]
        assert deal["budget"]["status"] == "no_file"
        assert deal["budget"]["status_label"] == "бюджет не приложен"
        assert deal["budget"]["amount_rub"] is None
        assert report["stats"]["budget_missing"] == 1

    def test_empty_budget(self):
        report = _report(
            budgets_by_deal={
                "d1": BudgetInfo(amount_cents=None, status="empty"),
            },
        )
        assert report["deals"][0]["budget"]["status"] == "empty"
        assert report["deals"][0]["budget"]["status_label"] == "бюджет не заполнен"
        assert report["stats"]["budget_unparsed"] == 1

    def test_unparsed_budget(self):
        report = _report(
            budgets_by_deal={
                "d1": BudgetInfo(amount_cents=None, status="unparsed"),
            },
        )
        assert report["deals"][0]["budget"]["status"] == "unparsed"
        assert report["deals"][0]["budget"]["status_label"] == "бюджет не распознан"
        assert report["stats"]["budget_unparsed"] == 1

    def test_managers_grouped_by_owner(self):
        report = _report(
            deals=[
                build_closed_deal("d1", owner_id="u1", amount_cents=100_000_000),
                build_closed_deal("d2", owner_id="u1", amount_cents=200_000_000),
                build_closed_deal("d3", owner_id="u2", amount_cents=50_000_000),
            ],
            tasks_by_deal={},
            contracts_by_deal={},
            offers_by_deal={},
            addendums_by_deal={},
            budgets_by_deal={},
        )
        managers = {item["user_name"]: item for item in report["managers"]}
        assert managers["Иванов Иван"]["deals_count"] == 2
        assert managers["Иванов Иван"]["amount_total_rub"] == 3_000_000.0
        assert managers["Петров Пётр"]["deals_count"] == 1
        assert report["managers"][0]["user_name"] == "Иванов Иван"

    def test_ai_block_pending_by_default(self):
        report = _report()
        deal = report["deals"][0]
        assert deal["ai"]["status"] == "pending"
        assert deal["ai"]["score"] is None
        assert report["stats"]["ai_pending"] == 1


class TestApplyAiResults:
    """Вливание LLM-выжимок и синтеза в отчёт."""

    def test_apply_summaries_and_synthesis(self):
        report = _report()
        result = apply_ai_results(
            report,
            summaries={
                "d1": {
                    "status": "ok",
                    "summary": {
                        "score": 80,
                        "movement": "закрыта",
                        "summary": "успешно",
                        "risks": ["риск"],
                        "next_step": "—",
                    },
                },
            },
            synthesis={
                "overview": "обзор",
                "key_risks": ["риск 1"],
                "recommendations": ["рекомендация"],
            },
            model="llm",
        )
        assert result["overview"] == "обзор"
        assert result["key_risks"] == ["риск 1"]
        assert result["recommendations"] == ["рекомендация"]
        assert result["model"] == "llm"
        assert result["ai_status"] == "ok"
        assert result["deals"][0]["ai"]["status"] == "ok"
        assert result["deals"][0]["ai"]["score"] == 80.0
        assert result["stats"]["ai_ok"] == 1
        # исходный отчёт не мутирован
        assert report["deals"][0]["ai"]["status"] == "pending"

    def test_apply_error_summary(self):
        report = _report()
        result = apply_ai_results(
            report,
            summaries={
                "d1": {
                    "status": "error",
                    "summary": None,
                    "error": "LLM упал",
                },
            },
            synthesis={},
            model=None,
        )
        assert result["deals"][0]["ai"]["status"] == "error"
        assert result["deals"][0]["ai"]["error"] == "LLM упал"
        assert result["ai_status"] == "error"

    def test_apply_no_summaries_is_skipped(self):
        report = _report()
        result = apply_ai_results(
            report,
            summaries={},
            synthesis={},
            model=None,
        )
        assert result["ai_status"] == "skipped"
        assert result["deals"][0]["ai"]["status"] == "pending"


class TestDealPackage:
    """Пакет фактов для LLM по одной сделке."""

    def test_package_contains_only_needed_facts(self):
        deal = build_closed_deal("d1", owner_id="u1")
        package = build_closed_deal_package(
            deal=deal,
            tasks=[build_closed_task("t1", deal_id="d1", performer_ids=("u1",))],
            contracts=[build_closed_contract("c1")],
            offers=[build_closed_offer("o1")],
            addendums=[build_closed_addendum("a1")],
            budget=BudgetInfo(amount_cents=50_000_000, status="ok"),
            companies={},
            users=USERS,
        )
        assert package.deal_id == "d1"
        body = package.package
        assert body["deal_id"] == "d1"
        assert body["amount_rub"] == 1_000_000.0
        assert body["owner_name"] == "Иванов Иван"
        assert body["budget"]["amount_rub"] == 500_000.0
        assert body["contributions"][0]["name"] == "Иванов Иван"
        assert body["contributions"][0]["percent"] == 100.0
        assert body["tasks_total"] == 1
        assert body["tasks"][0]["name"] == "Задача t1"
        assert body["contracts"][0]["amount_rub"] == 500_000.0
        assert body["offers"][0]["name"] == "КП o1"
        assert body["addendums"][0]["number"] == "№2"

    def test_package_excludes_open_tasks_from_list(self):
        deal = build_closed_deal("d1")
        package = build_closed_deal_package(
            deal=deal,
            tasks=[
                build_closed_task("t1", deal_id="d1"),
                build_closed_task("t2", deal_id="d1", state="in_progress"),
            ],
            contracts=[],
            offers=[],
            addendums=[],
            budget=None,
            companies={},
            users=USERS,
        )
        assert package.package["tasks_total"] == 1
        assert len(package.package["tasks"]) == 1
        assert package.package["budget"]["status"] == "no_file"
