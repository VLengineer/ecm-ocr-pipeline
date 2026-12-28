"""API-тесты отчёта по успешно закрытым сделкам (без ELMA и БД)."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from app.application.use_cases.closed_report_lifecycle import (
    CompleteClosedReportUseCase,
    FailClosedReportUseCase,
    GetClosedSummariesUseCase,
    QueryClosedReportUseCase,
    SaveClosedSummaryUseCase,
)
from app.application.use_cases.prepare_closed_report import PrepareClosedReportUseCase
from app.application.use_cases.refresh_closed_report import RefreshClosedReportUseCase
from app.core.config import Settings
from app.core.container import Container
from app.presentation.api.deps import SETTINGS_STATE_KEY
from main import create_app
from tests.doubles_closed import (
    FakeBudgetFiles,
    FakeClosedElma,
    FakeClosedUnitOfWorkFactory,
    FakeClosedWebhook,
    FakeState,
    build_closed_addendum,
    build_closed_contract,
    build_closed_deal,
    build_closed_offer,
    build_closed_task,
    build_closed_user,
)
from tests.doubles import RecordingLogger

TOKEN = "test-token"
HEADERS = {"Authorization": f"Bearer {TOKEN}"}
NOW = datetime(2026, 12, 17, 10, 0, tzinfo=timezone.utc)


def _settings() -> Settings:
    return Settings(
        analytics_api_token=TOKEN,
        closed_reports_n8n_webhook_url="http://n8n/closed",
        analytics_retention_days=180,
    )


def _elma() -> FakeClosedElma:
    return FakeClosedElma(
        deals=[
            build_closed_deal(
                "d1",
                owner_id="u1",
                project_budget_ids=("f1",),
            ),
            build_closed_deal("d2", owner_id="u2", amount_cents=200_000_000),
        ],
        tasks=[
            build_closed_task("t1", deal_id="d1", performer_ids=("u1",)),
            build_closed_task("t2", deal_id="d1", performer_ids=("u2",)),
        ],
        contracts=[build_closed_contract("c1")],
        offers=[build_closed_offer("o1")],
        addendums=[build_closed_addendum("a1")],
        users=[build_closed_user("u1"), build_closed_user("u2", "Петров Пётр")],
        statuses={
            "outgoing_contract": {1: "Согласован"},
            "incoming_contract": {},
            "commercial_offer": {1: "Согласован"},
            "additional_agreements": {1: "Подписан"},
        },
    )


def _budget_files() -> FakeBudgetFiles:
    """Файл бюджета: минимальная книга xlsx (сумма статей = 100 000)."""
    from tests.test_budget_xlsx import HEADER, _build_xlsx

    payload = _build_xlsx(
        [("Лист1", [HEADER, ["1", "Работа", "шт", "1", "100000", ""]], True)],
    )
    return FakeBudgetFiles({"f1": payload})


def _container(
    *,
    elma: FakeClosedElma | None = None,
    store: FakeClosedUnitOfWorkFactory | None = None,
    webhook: FakeClosedWebhook | None = None,
    state: FakeState | None = None,
    webhook_url: str = "http://n8n/closed",
) -> Container:
    factory = store or FakeClosedUnitOfWorkFactory()
    factory.store.now = NOW
    elma = elma or _elma()
    logger = RecordingLogger()
    clock = lambda: NOW  # noqa: E731
    state = state or FakeState()
    webhook = webhook or FakeClosedWebhook()
    return Container(
        settings=_settings(),
        engine=None,
        elma=elma,
        webhook=webhook,
        prepare_run=None,
        save_summary=None,
        get_summaries=None,
        complete_run=None,
        fail_run=None,
        query_reports=None,
        refresh=None,
        budget_files=_budget_files(),
        refresh_closed=RefreshClosedReportUseCase(
            uow_factory=factory,
            webhook=webhook or FakeClosedWebhook(),
            state=state,
            logger=logger,
            webhook_url=webhook_url,
            api_token=TOKEN,
            clock=clock,
        ),
        query_closed=QueryClosedReportUseCase(
            uow_factory=factory,
            logger=logger,
            clock=clock,
        ),
        prepare_closed=PrepareClosedReportUseCase(
            elma=elma,
            elma_common=elma,
            budget_files=_budget_files(),
            uow_factory=factory,
            logger=logger,
            clock=clock,
        ),
        closed_summaries=GetClosedSummariesUseCase(
            uow_factory=factory,
            logger=logger,
        ),
        save_closed_summary=SaveClosedSummaryUseCase(
            uow_factory=factory,
            logger=logger,
        ),
        complete_closed=CompleteClosedReportUseCase(
            uow_factory=factory,
            state=state,
            logger=logger,
            retention_days=180,
            clock=clock,
        ),
        fail_closed=FailClosedReportUseCase(
            uow_factory=factory,
            state=state,
            logger=logger,
        ),
    )


@pytest.fixture
def client() -> Iterator[tuple[TestClient, Container, FakeState]]:
    app = create_app(_settings())
    state = FakeState()
    container = _container(state=state)
    app.state.analytics_container = container
    with TestClient(app) as test_client:
        app.state.analytics_container = container
        yield test_client, container, state


class TestClosedRefresh:
    """Запуск формирования."""

    def test_refresh_creates_run_and_triggers_webhook(self, client):
        test_client, container, state = client
        response = test_client.post(
            "/api/v1/closed-reports/refresh",
            json={"period_from": "2026-01-01", "period_to": "2026-12-31"},
            headers=HEADERS,
        )
        assert response.status_code == 200
        body = response.json()
        assert body["state"] == "forming"
        assert body["period_key"] == "2026-01-01_2026-12-31"
        run_id = body["run_id"]
        assert container.webhook.calls[0][2] == run_id
        assert state.updates[-1]["state"] == "forming"
        assert state.updates[-1]["run_id"] == run_id

    def test_refresh_default_period_is_current_year(self, client):
        test_client, _, _ = client
        response = test_client.post(
            "/api/v1/closed-reports/refresh",
            json={},
            headers=HEADERS,
        )
        assert response.status_code == 200
        assert response.json()["period_key"] == "2026-01-01_2026-12-31"

    def test_refresh_invalid_period_400(self, client):
        test_client, _, _ = client
        response = test_client.post(
            "/api/v1/closed-reports/refresh",
            json={"period_from": "2026-12-31", "period_to": "2026-01-01"},
            headers=HEADERS,
        )
        assert response.status_code == 400

    def test_refresh_without_webhook_503(self):
        app = create_app(_settings())
        container = _container(webhook_url="")
        app.state.analytics_container = container
        with TestClient(app) as test_client:
            app.state.analytics_container = container
            response = test_client.post(
                "/api/v1/closed-reports/refresh",
                json={},
                headers=HEADERS,
            )
        assert response.status_code == 503

    def test_second_refresh_replaces_forming(self, client):
        test_client, container, state = client
        first = test_client.post(
            "/api/v1/closed-reports/refresh",
            json={},
            headers=HEADERS,
        ).json()
        second = test_client.post(
            "/api/v1/closed-reports/refresh",
            json={},
            headers=HEADERS,
        ).json()
        old_run = container.refresh_closed._uow_factory.store.runs[first["run_id"]]
        new_run = container.refresh_closed._uow_factory.store.runs[second["run_id"]]
        assert old_run.state == "error"
        assert old_run.error == "заменён новым формированием"
        assert new_run.state == "forming"
        assert state.updates[-1]["run_id"] == second["run_id"]

    def test_latest_404_without_runs(self, client):
        test_client, _, _ = client
        response = test_client.get("/api/v1/closed-reports/latest", headers=HEADERS)
        assert response.status_code == 404
        assert response.json() == {"detail": "report not found"}


class TestClosedFullFlow:
    """refresh → prepare → summary → complete → latest."""

    def test_full_flow(self, client):
        test_client, container, state = client
        run_id = test_client.post(
            "/api/v1/closed-reports/refresh",
            json={"period_from": "2026-01-01", "period_to": "2026-12-31"},
            headers=HEADERS,
        ).json()["run_id"]

        prepared = test_client.post(
            f"/api/v1/closed-reports/runs/{run_id}/prepare",
            headers=HEADERS,
        )
        assert prepared.status_code == 200
        body = prepared.json()
        assert body["deals_count"] == 2
        assert [item["deal_id"] for item in body["deals"]] == ["d1"]

        summaries = test_client.get(
            f"/api/v1/closed-reports/runs/{run_id}/summaries",
            headers=HEADERS,
        )
        assert summaries.status_code == 200
        data = summaries.json()
        assert data["deals"][0]["deal_id"] == "d1"
        assert data["stats"]["deals_total"] == 2
        assert data["stats"]["deals_with_budget"] == 1

        saved = test_client.post(
            f"/api/v1/closed-reports/runs/{run_id}/deals/d1/summary",
            json={
                "summary": {
                    "score": 85,
                    "movement": "закрыта",
                    "summary": "успешно",
                    "risks": [],
                    "next_step": "—",
                },
                "model": "llm",
            },
            headers=HEADERS,
        )
        assert saved.status_code == 200
        assert saved.json() == {"status": "ok"}

        completed = test_client.post(
            f"/api/v1/closed-reports/runs/{run_id}/complete",
            json={
                "synthesis": {
                    "overview": "обзор",
                    "key_risks": ["риск"],
                    "recommendations": ["рекомендация"],
                },
                "model": "llm",
                "errors": [],
            },
            headers=HEADERS,
        )
        assert completed.status_code == 200
        assert completed.json() == {"status": "ready", "run_id": run_id}

        latest = test_client.get("/api/v1/closed-reports/latest", headers=HEADERS)
        assert latest.status_code == 200
        report = latest.json()
        assert report["state"] == "ready"
        assert report["ai_status"] == "ok"
        assert report["report"]["overview"] == "обзор"
        assert report["report"]["stats"]["deals_total"] == 2
        deal = next(d for d in report["report"]["deals"] if d["deal_id"] == "d1")
        assert deal["ai"]["status"] == "ok"
        assert deal["ai"]["score"] == 85.0
        assert deal["budget"]["status"] == "ok"
        assert deal["budget"]["amount_rub"] == 100000.0
        assert deal["contribution_status"] == "ok"
        assert state.updates[-1]["state"] == "ready"

    def test_prepare_conflict_when_not_forming(self, client):
        test_client, _, _ = client
        run_id = test_client.post(
            "/api/v1/closed-reports/refresh",
            json={},
            headers=HEADERS,
        ).json()["run_id"]
        test_client.post(
            f"/api/v1/closed-reports/runs/{run_id}/fail",
            json={"error": "boom"},
            headers=HEADERS,
        )
        response = test_client.post(
            f"/api/v1/closed-reports/runs/{run_id}/prepare",
            headers=HEADERS,
        )
        assert response.status_code == 409

    def test_prepare_unknown_run_404(self, client):
        test_client, _, _ = client
        response = test_client.post(
            "/api/v1/closed-reports/runs/unknown/prepare",
            headers=HEADERS,
        )
        assert response.status_code == 404

    def test_save_summary_unknown_deal_404(self, client):
        test_client, _, _ = client
        run_id = test_client.post(
            "/api/v1/closed-reports/refresh",
            json={},
            headers=HEADERS,
        ).json()["run_id"]
        test_client.post(
            f"/api/v1/closed-reports/runs/{run_id}/prepare",
            headers=HEADERS,
        )
        response = test_client.post(
            f"/api/v1/closed-reports/runs/{run_id}/deals/unknown/summary",
            json={"error": "boom"},
            headers=HEADERS,
        )
        assert response.status_code == 404

    def test_fail_marks_error_and_updates_state(self, client):
        test_client, _, state = client
        run_id = test_client.post(
            "/api/v1/closed-reports/refresh",
            json={},
            headers=HEADERS,
        ).json()["run_id"]
        response = test_client.post(
            f"/api/v1/closed-reports/runs/{run_id}/fail",
            json={"error": "LLM недоступна"},
            headers=HEADERS,
        )
        assert response.status_code == 200
        assert response.json() == {"status": "error", "run_id": run_id}
        latest = test_client.get("/api/v1/closed-reports/latest", headers=HEADERS).json()
        assert latest["state"] == "error"
        assert latest["error"] == "LLM недоступна"
        assert state.updates[-1]["state"] == "error"

    def test_latest_by_period(self, client):
        test_client, _, _ = client
        test_client.post(
            "/api/v1/closed-reports/refresh",
            json={"period_from": "2026-01-01", "period_to": "2026-06-30"},
            headers=HEADERS,
        )
        test_client.post(
            "/api/v1/closed-reports/refresh",
            json={"period_from": "2026-07-01", "period_to": "2026-12-31"},
            headers=HEADERS,
        )
        response = test_client.get(
            "/api/v1/closed-reports/latest",
            params={"period_from": "2026-01-01", "period_to": "2026-06-30"},
            headers=HEADERS,
        )
        assert response.status_code == 200
        assert response.json()["period_key"] == "2026-01-01_2026-06-30"
