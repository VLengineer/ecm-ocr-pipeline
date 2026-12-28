"""API-тесты: подмена контейнера через ``app.state``, без ELMA и БД."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date, datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.application.use_cases.complete_run import CompleteRunUseCase
from app.application.use_cases.fail_run import FailRunUseCase
from app.application.use_cases.get_summaries import GetSummariesUseCase
from app.application.use_cases.prepare_run import PrepareRunUseCase
from app.application.use_cases.query_reports import QueryReportsUseCase
from app.application.use_cases.refresh import RefreshUseCase
from app.application.use_cases.save_summary import SaveSummaryUseCase
from app.core.config import Settings
from app.core.container import Container
from app.domain.models.analytics import Deal, RunInfo
from app.presentation.api.deps import SETTINGS_STATE_KEY
from main import create_app
from tests.doubles import (
    FakeElma,
    FakeUnitOfWorkFactory,
    FakeWebhook,
    RecordingLogger,
    build_company,
    build_deal,
    build_task,
    build_user,
    dt,
)

TOKEN = "test-token"
HEADERS = {"Authorization": f"Bearer {TOKEN}"}
NOW = dt("2026-12-16T12:00:00+00:00")


def _settings() -> Settings:
    return Settings(
        analytics_api_token=TOKEN,
        analytics_n8n_webhook_url="http://n8n/webhook",
        analytics_retention_days=180,
    )


def _container(
    *,
    elma: FakeElma | None = None,
    uow_factory: FakeUnitOfWorkFactory | None = None,
    webhook: FakeWebhook | None = None,
    webhook_url: str = "http://n8n/webhook",
) -> Container:
    factory = uow_factory or FakeUnitOfWorkFactory()
    factory.store.now = NOW
    elma = elma or FakeElma(
        deals=[build_deal()],
        companies=[build_company()],
        users=[build_user()],
        window_tasks=[
            build_task(
                "t-window",
                state="closed",
                updated_at=dt("2026-12-16T00:00:00+03:00"),
            ),
        ],
        open_tasks=[
            build_task(
                "t-open",
                updated_at=dt("2026-12-01T00:00:00+00:00"),
            ),
        ],
    )
    logger = RecordingLogger()
    clock = lambda: NOW  # noqa: E731
    return Container(
        settings=_settings(),
        engine=None,
        elma=elma,
        webhook=webhook or FakeWebhook(),
        prepare_run=PrepareRunUseCase(
            elma=elma,
            uow_factory=factory,
            logger=logger,
            clock=clock,
        ),
        save_summary=SaveSummaryUseCase(uow_factory=factory, logger=logger),
        get_summaries=GetSummariesUseCase(uow_factory=factory, logger=logger),
        complete_run=CompleteRunUseCase(
            uow_factory=factory,
            logger=logger,
            retention_days=180,
            clock=clock,
        ),
        fail_run=FailRunUseCase(uow_factory=factory, logger=logger),
        query_reports=QueryReportsUseCase(uow_factory=factory, logger=logger),
        refresh=RefreshUseCase(
            uow_factory=factory,
            webhook=webhook or FakeWebhook(),
            webhook_url=webhook_url,
            api_token=TOKEN,
            logger=logger,
            clock=clock,
        ),
    )


@pytest.fixture
def client() -> Iterator[tuple[TestClient, Container]]:
    """Клиент с подменённым контейнером (lifespan не собирает реальный)."""
    app = create_app(_settings())
    container = _container()
    app.state.analytics_container = container
    with TestClient(app) as test_client:
        # lifespan мог перезаписать контейнер: возвращаем подменённый.
        app.state.analytics_container = container
        yield test_client, container


class TestHealthAndAuth:
    """Health без авторизации, остальное — с Bearer."""

    def test_health_without_token(self, client):
        test_client, _ = client
        response = test_client.get("/")
        assert response.status_code == 200
        assert response.json() == {"status": "ok", "service": "Analytics Service"}

    def test_unauthorized_without_header(self, client):
        test_client, _ = client
        response = test_client.get("/api/v1/analytics/weeks")
        assert response.status_code == 401
        assert response.json() == {"detail": "Invalid or missing token"}

    def test_unauthorized_with_wrong_token(self, client):
        test_client, _ = client
        response = test_client.get(
            "/api/v1/analytics/weeks",
            headers={"Authorization": "Bearer wrong"},
        )
        assert response.status_code == 401


class TestRunsFlow:
    """Полный цикл: runs → summary → summaries → complete → отчёты."""

    def test_prepare_run_and_stats(self, client):
        test_client, _ = client
        response = test_client.post(
            "/api/v1/analytics/runs",
            json={"week_start": "2026-12-14"},
            headers=HEADERS,
        )
        assert response.status_code == 200
        body = response.json()
        assert body["week_start"] == "2026-12-14"
        assert body["window_start"] == "2026-12-14T00:00:00+03:00"
        assert body["window_end"] == "2026-12-21T00:00:00+03:00"
        assert body["deals_count"] == 1
        deal = body["deals"][0]
        assert deal["deal_id"] == "deal-1"
        assert deal["status_code"] == "active"
        assert deal["status_name"] == "Активна"
        assert len(deal["tasks_window"]) == 1
        assert len(deal["tasks_open"]) == 1

        run_id = body["run_id"]
        summaries = test_client.get(
            f"/api/v1/analytics/runs/{run_id}/summaries",
            headers=HEADERS,
        )
        assert summaries.status_code == 200
        data = summaries.json()
        assert data["stats"]["deals_total"] == 1
        assert data["deals"][0]["summary_status"] == "pending"

    def test_week_start_not_monday_400(self, client):
        test_client, _ = client
        response = test_client.post(
            "/api/v1/analytics/runs",
            json={"week_start": "2026-12-15"},
            headers=HEADERS,
        )
        assert response.status_code == 400

    def test_default_run_on_monday_uses_previous_week(self):
        """Запуск в понедельник 21.12 без week_start отчитывается за 14–20.12."""
        app = create_app(_settings())
        container = _container()
        container.prepare_run._clock = lambda: dt("2026-12-21T01:00:00+00:00")
        app.state.analytics_container = container
        with TestClient(app) as test_client:
            app.state.analytics_container = container
            response = test_client.post(
                "/api/v1/analytics/runs",
                json={},
                headers=HEADERS,
            )
        assert response.status_code == 200
        body = response.json()
        assert body["week_start"] == "2026-12-14"
        assert body["window_start"] == "2026-12-14T00:00:00+03:00"
        assert body["window_end"] == "2026-12-21T00:00:00+03:00"

    def test_active_run_conflict_409(self, client):
        test_client, _ = client
        payload = {"week_start": "2026-12-14"}
        first = test_client.post("/api/v1/analytics/runs", json=payload, headers=HEADERS)
        assert first.status_code == 200
        second = test_client.post("/api/v1/analytics/runs", json=payload, headers=HEADERS)
        assert second.status_code == 409
        assert second.json() == {"detail": "run already in progress"}

    def test_full_flow_and_reports(self, client):
        test_client, _ = client
        run = test_client.post(
            "/api/v1/analytics/runs",
            json={"week_start": "2026-12-14"},
            headers=HEADERS,
        ).json()
        run_id = run["run_id"]

        saved = test_client.post(
            f"/api/v1/analytics/runs/{run_id}/deals/deal-1/summary",
            json={
                "summary": {
                    "score": 72,
                    "risk_level": "medium",
                    "movement": "была встреча",
                    "summary": "в работе",
                    "risks": ["нет КП"],
                    "next_step": "отправить КП",
                },
                "model": "llm",
                "error": None,
            },
            headers=HEADERS,
        )
        assert saved.status_code == 200
        assert saved.json() == {"status": "ok"}

        summaries = test_client.get(
            f"/api/v1/analytics/runs/{run_id}/summaries",
            headers=HEADERS,
        ).json()
        assert summaries["stats"]["analyzed_deals"] == 1
        assert summaries["stats"]["by_risk_level"] == {"high": 0, "medium": 1, "low": 0}
        assert summaries["deals"][0]["summary"]["score"] == 72

        completed = test_client.post(
            f"/api/v1/analytics/runs/{run_id}/complete",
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
        result = completed.json()
        assert result["status"] == "completed"
        assert result["week_start"] == "2026-12-14"
        assert result["report_id"]

        latest = test_client.get("/api/v1/analytics/latest", headers=HEADERS)
        assert latest.status_code == 200
        report = latest.json()
        assert report["overview"] == "обзор"
        assert report["stats"]["deals_total"] == 1
        assert report["deals"][0]["score"] == 72
        assert report["errors"] == []

        by_week = test_client.get(
            "/api/v1/analytics/reports/2026-12-14",
            headers=HEADERS,
        )
        assert by_week.status_code == 200
        assert by_week.json() == report

        weeks = test_client.get("/api/v1/analytics/weeks", headers=HEADERS)
        assert weeks.status_code == 200
        assert weeks.json()["weeks"][0]["week_start"] == "2026-12-14"
        assert weeks.json()["weeks"][0]["status"] == "completed"

        # summary после completed — 409.
        conflict = test_client.post(
            f"/api/v1/analytics/runs/{run_id}/deals/deal-1/summary",
            json={"summary": {"score": 1}, "model": "llm"},
            headers=HEADERS,
        )
        assert conflict.status_code == 409

    def test_summary_error_and_404_deal(self, client):
        test_client, _ = client
        run_id = test_client.post(
            "/api/v1/analytics/runs",
            json={"week_start": "2026-12-14"},
            headers=HEADERS,
        ).json()["run_id"]

        error_saved = test_client.post(
            f"/api/v1/analytics/runs/{run_id}/deals/deal-1/summary",
            json={"error": "LLM timeout", "model": "llm"},
            headers=HEADERS,
        )
        assert error_saved.status_code == 200

        missing = test_client.post(
            f"/api/v1/analytics/runs/{run_id}/deals/unknown/summary",
            json={"summary": {"score": 1}},
            headers=HEADERS,
        )
        assert missing.status_code == 404

        completed = test_client.post(
            f"/api/v1/analytics/runs/{run_id}/complete",
            json={"synthesis": {}, "model": "llm"},
            headers=HEADERS,
        )
        assert completed.status_code == 200
        report = test_client.get("/api/v1/analytics/latest", headers=HEADERS).json()
        assert report["deals"][0]["summary_status"] == "error"
        assert report["deals"][0]["score"] is None
        assert report["errors"] == [
            {"deal_id": "deal-1", "name": "Сделка", "error": "LLM timeout"},
        ]

    def test_fail_run(self, client):
        test_client, _ = client
        run_id = test_client.post(
            "/api/v1/analytics/runs",
            json={"week_start": "2026-12-14"},
            headers=HEADERS,
        ).json()["run_id"]
        failed = test_client.post(
            f"/api/v1/analytics/runs/{run_id}/fail",
            json={"error": "boom"},
            headers=HEADERS,
        )
        assert failed.status_code == 200
        assert failed.json() == {"status": "failed"}

        again = test_client.post(
            f"/api/v1/analytics/runs/{run_id}/complete",
            json={"synthesis": {}},
            headers=HEADERS,
        )
        assert again.status_code == 409

    def test_fail_does_not_touch_completed(self, client):
        test_client, _ = client
        run_id = test_client.post(
            "/api/v1/analytics/runs",
            json={"week_start": "2026-12-14"},
            headers=HEADERS,
        ).json()["run_id"]
        test_client.post(
            f"/api/v1/analytics/runs/{run_id}/complete",
            json={"synthesis": {}},
            headers=HEADERS,
        )
        response = test_client.post(
            f"/api/v1/analytics/runs/{run_id}/fail",
            json={"error": "late"},
            headers=HEADERS,
        )
        assert response.status_code == 409

    def test_reports_not_found(self, client):
        test_client, _ = client
        assert test_client.get("/api/v1/analytics/latest", headers=HEADERS).status_code == 404
        assert (
            test_client.get(
                "/api/v1/analytics/reports/2026-12-14",
                headers=HEADERS,
            ).status_code
            == 404
        )
        assert (
            test_client.get(
                "/api/v1/analytics/reports/not-a-date",
                headers=HEADERS,
            ).status_code
            == 400
        )

    def test_unknown_run_404(self, client):
        test_client, _ = client
        response = test_client.get(
            "/api/v1/analytics/runs/unknown/summaries",
            headers=HEADERS,
        )
        assert response.status_code == 404

    def test_run_not_found_for_complete(self, client):
        test_client, _ = client
        response = test_client.post(
            "/api/v1/analytics/runs/unknown/complete",
            json={"synthesis": {}},
            headers=HEADERS,
        )
        assert response.status_code == 404


class TestRefresh:
    """Ручной запуск через n8n webhook."""

    def test_refresh_triggers_webhook(self):
        app = create_app(_settings())
        container = _container()
        app.state.analytics_container = container
        with TestClient(app) as test_client:
            app.state.analytics_container = container
            response = test_client.post("/api/v1/analytics/refresh", headers=HEADERS)
        assert response.status_code == 200
        assert response.json() == {"status": "triggered"}

    def test_refresh_503_when_webhook_not_configured(self):
        app = create_app(_settings())
        container = _container(webhook_url="")
        app.state.analytics_container = container
        with TestClient(app) as test_client:
            app.state.analytics_container = container
            response = test_client.post("/api/v1/analytics/refresh", headers=HEADERS)
        assert response.status_code == 503

    def test_refresh_409_when_active_run_exists(self):
        app = create_app(_settings())
        container = _container()
        container_refresh = container.refresh
        container_refresh._uow_factory.store.runs["run-1"] = RunInfo(
            run_id="run-1",
            week_start=date(2026, 12, 14),
            window_start=datetime(2026, 12, 7, tzinfo=timezone.utc),
            window_end=datetime(2026, 12, 14, tzinfo=timezone.utc),
            status="in_progress",
            created_at=NOW - timedelta(hours=1),
        )
        app.state.analytics_container = container
        with TestClient(app) as test_client:
            app.state.analytics_container = container
            response = test_client.post("/api/v1/analytics/refresh", headers=HEADERS)
        assert response.status_code == 409


class TestScopeInApi:
    """Фильтр ТП-физлиц на уровне API."""

    def test_tp_individual_excluded_from_run(self):
        deals = [
            build_deal("d-tp-person", name="Технологическое присоединение"),
            build_deal("d-tp-company", name="Технологическое присоединение", company_ids=("legal",)),
            build_deal("d-normal", name="Обычная сделка", company_ids=("legal",)),
        ]
        deals[0] = build_deal(
            "d-tp-person",
            name="Технологическое присоединение",
            company_ids=("person",),
        )
        companies = [
            build_company("person", inn="770123456789", legal_name=None),
            build_company("legal", inn="7701234567", legal_name="ООО"),
        ]
        elma = FakeElma(deals=deals, companies=companies, users=[build_user()])
        app = create_app(_settings())
        container = _container(elma=elma)
        app.state.analytics_container = container
        with TestClient(app) as test_client:
            app.state.analytics_container = container
            response = test_client.post(
                "/api/v1/analytics/runs",
                json={"week_start": "2026-12-14"},
                headers=HEADERS,
            )
        assert response.status_code == 200
        body = response.json()
        assert body["deals_count"] == 2
        assert {deal["deal_id"] for deal in body["deals"]} == {"d-tp-company", "d-normal"}
