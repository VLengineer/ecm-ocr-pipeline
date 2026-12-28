"""Тесты сборки пакета сделки, статистики и отчёта."""

from __future__ import annotations

from datetime import timedelta

from app.domain.models.analytics import (
    Contract,
    DealRow,
    Offer,
    RunInfo,
)
from app.domain.services.deal_package import build_deal_package
from app.domain.services.report_builder import build_report, summarize_deal
from app.domain.services.statistics import compute_stats
from tests.doubles import build_company, build_deal, build_task, build_user, dt

WINDOW_START = dt("2026-12-14T00:00:00+03:00")
WINDOW_END = dt("2026-12-21T00:00:00+03:00")
WEEK_START = dt("2026-12-14T00:00:00+03:00")
NOW = dt("2026-12-21T12:00:00+03:00")


def _package(**overrides):
    deal = overrides.get("deal") or build_deal()
    tasks = overrides.get("tasks") or []
    contracts = overrides.get("contracts") or []
    offers = overrides.get("offers") or []
    return build_deal_package(
        deal=deal,
        tasks=tasks,
        contracts=contracts,
        offers=offers,
        companies={"company-1": build_company()},
        users={"user-1": build_user()},
        window_start=WINDOW_START,
        window_end=WINDOW_END,
        now=NOW,
        owner_name="Иван Иванов",
    )


def _row(
    deal_id: str = "deal-1",
    *,
    status_code: str = "active",
    amount_cents: int = 1_000_000,
    summary_status: str = "ok",
    summary: dict | None = None,
    snapshot: dict | None = None,
    owner_id: str = "user-1",
    owner_name: str = "Иван Иванов",
) -> DealRow:
    return DealRow(
        deal_id=deal_id,
        name=f"Сделка {deal_id}",
        status_code=status_code,
        amount_cents=amount_cents,
        owner_id=owner_id,
        owner_name=owner_name,
        snapshot=snapshot or {"facts": {}, "tasks_open": [], "tasks_window": []},
        summary=summary
        if summary is not None
        else {
            "score": 70,
            "risk_level": "medium",
            "movement": "движение",
            "summary": "сводка",
            "risks": ["риск"],
            "next_step": "шаг",
        },
        summary_status=summary_status,
        summary_error="сбой LLM" if summary_status == "error" else None,
    )


class TestDealPackage:
    """Пакет фактов по сделке."""

    def test_package_fields_and_facts(self):
        """Поля контракта и счётчики facts."""
        contract = Contract(
            contract_id="c1",
            name="Договор 1",
            kind="outgoing_contract",
            status_name="Подписан",
            amount_cents=500_000,
            number="123",
            date=NOW,
            deal_ids=("deal-1",),
        )
        offer = Offer(
            offer_id="o1",
            name="КП 1",
            status_name="Отправлено",
            created_at=NOW,
            deal_ids=("deal-1",),
        )
        tasks = [
            build_task(
                "open-overdue",
                due_date=NOW - timedelta(days=1),
                updated_at=WINDOW_START - timedelta(days=20),
            ),
            build_task("window", state="closed", updated_at=WINDOW_START + timedelta(hours=1)),
        ]
        package = _package(tasks=tasks, contracts=[contract], offers=[offer])
        assert package["deal_id"] == "deal-1"
        assert package["status_code"] == "active"
        assert package["status_name"] == "Активна"
        assert package["amount_rub"] == 10000.0
        assert package["owner_name"] == "Иван Иванов"
        assert package["companies"] == ["ООО Ромашка"]
        assert package["facts"] == {
            "open_tasks": 1,
            "overdue_tasks": 1,
            "tasks_in_window": 1,
            "has_contract": True,
            "has_offer": True,
        }
        assert [task["id"] for task in package["tasks_window"]] == ["window"]
        assert [task["id"] for task in package["tasks_open"]] == ["open-overdue"]
        assert package["tasks_open"][0]["overdue"] is True
        assert package["contracts"][0]["amount_rub"] == 5000.0
        assert package["offers"][0]["id"] == "o1"

    def test_data_quality_flag(self):
        """enum closed_failure при открытом __status даёт замечание."""
        deal = build_deal(status_code="closed_failure", status_id=11)
        package = _package(deal=deal)
        assert package["data_quality"] == [
            "status enum=closed_failure при открытом __status",
        ]

    def test_package_tasks_limited(self):
        """Задач в пакете не больше 15+15."""
        tasks = [
            build_task(f"t{i}", updated_at=WINDOW_START + timedelta(minutes=i))
            for i in range(30)
        ]
        package = _package(tasks=tasks)
        assert len(package["tasks_window"]) == 15
        assert len(package["tasks_open"]) == 15
        assert package["facts"]["open_tasks"] == 30


class TestStats:
    """Детерминированная статистика."""

    def test_stats_counts(self):
        """Основные счётчики по сделкам прогона."""
        deals = [
            _row(
                "d1",
                status_code="active",
                amount_cents=1_000_000,
                summary={"score": 80, "risk_level": "low"},
                snapshot={
                    "facts": {
                        "open_tasks": 2,
                        "overdue_tasks": 1,
                        "tasks_in_window": 3,
                        "has_contract": True,
                        "has_offer": False,
                    },
                    "contracts": [{"id": "c"}],
                    "offers": [],
                },
                summary_status="ok",
            ),
            _row(
                "d2",
                status_code="deferred",
                amount_cents=500_000,
                summary={"score": 20, "risk_level": "high"},
                snapshot={
                    "facts": {
                        "open_tasks": 0,
                        "overdue_tasks": 0,
                        "tasks_in_window": 0,
                        "has_contract": False,
                        "has_offer": True,
                    },
                    "contracts": [],
                    "offers": [{"id": "o"}],
                },
                summary_status="ok",
            ),
            _row(
                "d3",
                status_code="deferred",
                amount_cents=None,
                summary=None,
                summary_status="error",
                owner_id="user-2",
                owner_name="Пётр",
            ),
        ]
        stats = compute_stats(deals)
        assert stats["deals_total"] == 3
        assert stats["analyzed_deals"] == 2
        assert stats["failed_deals"] == 1
        assert stats["deals_with_tasks"] == 1
        assert stats["open_tasks"] == 2
        assert stats["overdue_tasks"] == 1
        assert stats["tasks_in_window"] == 3
        assert stats["contracts_linked"] == 1
        assert stats["offers_linked"] == 1
        assert stats["amount_total_rub"] == 15000.0
        assert stats["by_status"] == [
            {"code": "deferred", "name": "Отложен", "count": 2},
            {"code": "active", "name": "Активна", "count": 1},
        ]
        assert stats["by_risk_level"] == {"high": 1, "medium": 0, "low": 1}

    def test_by_manager(self):
        """by_manager: deals, amount_rub, high_risk."""
        deals = [
            _row("d1", owner_id="u1", owner_name="Иван", summary={"score": 10, "risk_level": "high"}),
            _row("d2", owner_id="u1", owner_name="Иван", summary={"score": 80, "risk_level": "low"}),
            _row("d3", owner_id="u2", owner_name="Пётр", summary_status="error", summary=None),
        ]
        rows = {row["owner_id"]: row for row in compute_stats(deals)["by_manager"]}
        assert rows["u1"] == {
            "owner_id": "u1",
            "owner_name": "Иван",
            "deals": 2,
            "amount_rub": 20000.0,
            "high_risk": 1,
        }
        assert rows["u2"]["deals"] == 1
        assert rows["u2"]["high_risk"] == 0

    def test_empty(self):
        """Пустой прогон не падает и отдаёт нули."""
        stats = compute_stats([])
        assert stats["deals_total"] == 0
        assert stats["by_risk_level"] == {"high": 0, "medium": 0, "low": 0}
        assert stats["amount_total_rub"] == 0.0


class TestReport:
    """Итоговый report JSON."""

    def _run(self) -> RunInfo:
        return RunInfo(
            run_id="run-1",
            week_start=WEEK_START.date(),
            window_start=WEEK_START - timedelta(days=7),
            window_end=WEEK_START,
            status="in_progress",
            model="llm-model",
        )

    def test_report_structure_and_errors_from_db(self):
        """errors собираются из БД; pending считается error; присланные — без дублей."""
        deals = [
            _row(
                "d-high",
                summary={"score": 10, "risk_level": "high", "movement": "m"},
                snapshot={
                    "name": "Высокий риск",
                    "url": "u1",
                    "status_name": "Активна",
                    "facts": {"open_tasks": 1, "overdue_tasks": 1, "tasks_in_window": 1},
                    "tasks_open": [
                        {"id": "t1", "name": "Задача", "template": "Звонок", "state": "in_progress", "overdue": True},
                    ],
                    "tasks_window": [{"id": "t1", "name": "Задача", "template": "Звонок", "state": "in_progress"}],
                    "contracts": [],
                    "offers": [],
                },
            ),
            _row(
                "d-low",
                summary={"score": 90, "risk_level": "low"},
            ),
            _row("d-medium", summary={"score": 60, "risk_level": "medium"}),
            _row("d-error", summary_status="error", summary=None),
            _row("d-pending", summary_status="pending", summary=None),
        ]
        report = build_report(
            run=self._run(),
            deals=deals,
            synthesis={
                "overview": "Обзор",
                "key_risks": ["риск 1"],
                "recommendations": ["шаг 1"],
            },
            model="llm-model",
            body_errors=[
                {"deal_id": "d-error", "name": "Сделка d-error", "error": "сбой LLM"},
                {"deal_id": "extra", "name": "External", "error": "внешняя"},
            ],
            generated_at=NOW,
        )
        assert report["status"] == "completed"
        assert report["week_start"] == "2026-12-14"
        assert report["week_end"] == "2026-12-20"
        assert report["overview"] == "Обзор"
        assert report["key_risks"] == ["риск 1"]
        assert report["recommendations"] == ["шаг 1"]
        assert report["stats"]["deals_total"] == 5

        order = [deal["deal_id"] for deal in report["deals"]]
        assert order[:3] == ["d-high", "d-medium", "d-low"]
        assert set(order) == {"d-high", "d-medium", "d-low", "d-error", "d-pending"}

        error_deal = next(deal for deal in report["deals"] if deal["deal_id"] == "d-error")
        assert error_deal["summary_status"] == "error"
        assert error_deal["score"] is None
        assert error_deal["movement"] == ""
        assert error_deal["summary"] == ""
        assert error_deal["risks"] == []
        assert error_deal["next_step"] == ""
        assert error_deal["error"] == "сбой LLM"

        pending_deal = next(deal for deal in report["deals"] if deal["deal_id"] == "d-pending")
        assert pending_deal["summary_status"] == "error"
        assert pending_deal["error"] == "анализ не завершён"

        errors = {(item["deal_id"], item["error"]) for item in report["errors"]}
        assert ("d-error", "сбой LLM") in errors
        assert ("d-pending", "анализ не завершён") in errors
        assert ("extra", "внешняя") in errors
        # Дубль присланной ошибки по d-error не появляется.
        assert len(report["errors"]) == 3

    def test_report_tasks_items_capped_at_20(self):
        """В tasks.items не больше 20 уникальных задач."""
        open_items = [
            {"id": f"o{i}", "name": f"o{i}", "template": "Звонок", "state": "in_progress", "overdue": False}
            for i in range(15)
        ]
        window_items = [
            {"id": f"w{i}", "name": f"w{i}", "template": "Письмо", "state": "closed", "overdue": False}
            for i in range(15)
        ]
        window_items.append(open_items[0])  # дубль задачи
        row = _row(
            snapshot={
                "facts": {"open_tasks": 15, "overdue_tasks": 0, "tasks_in_window": 16},
                "tasks_open": open_items,
                "tasks_window": window_items,
            },
        )
        report = build_report(
            run=self._run(),
            deals=[row],
            synthesis={},
            model=None,
            body_errors=[],
            generated_at=NOW,
        )
        tasks = report["deals"][0]["tasks"]
        assert len(tasks["items"]) == 20
        assert tasks["open"] == 15
        assert tasks["in_window"] == 16
        assert tasks["overdue"] == 0
        assert [item["id"] for item in tasks["items"]] == [
            *(f"o{i}" for i in range(15)),
            *(f"w{i}" for i in range(5)),
        ]

    def test_report_without_errors_field(self):
        """Отчёт корректен и без поля errors (None)."""
        report = build_report(
            run=self._run(),
            deals=[_row()],
            synthesis={},
            model=None,
            body_errors=None,
            generated_at=NOW,
        )
        assert report["errors"] == []
        assert report["deals"][0]["summary_status"] == "ok"
        assert report["deals"][0]["score"] == 70

    def test_summarize_deal(self):
        """Строка /summaries."""
        row = _row()
        item = summarize_deal(row)
        assert item["deal_id"] == "deal-1"
        assert item["status_code"] == "active"
        assert item["status_name"] == "Активна"
        assert item["amount_rub"] == 10000.0
        assert item["summary_status"] == "ok"
        assert item["summary"]["score"] == 70
        assert item["summary_error"] is None

        error_row = _row(summary_status="error", summary=None)
        error_item = summarize_deal(error_row)
        assert error_item["summary"] is None
        assert error_item["summary_error"] == "сбой LLM"
