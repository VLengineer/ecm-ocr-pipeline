"""API-тесты отчёта по проектам (без ELMA и БД)."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from app.application.use_cases.prepare_project_report import (
    PrepareProjectReportUseCase,
)
from app.application.use_cases.project_report_lifecycle import (
    CompleteProjectReportUseCase,
    FailProjectReportUseCase,
    GetProjectSummariesUseCase,
    QueryProjectReportUseCase,
    SaveProjectSummaryUseCase,
)
from app.application.use_cases.refresh_project_report import (
    RefreshProjectReportUseCase,
)
from app.core.config import Settings
from app.core.container import Container
from app.domain.models.analytics import Contract
from main import create_app
from tests.doubles import RecordingLogger
from tests.doubles_project import (
    FakeProjectElma,
    FakeProjectUnitOfWorkFactory,
    FakeProjectWebhook,
    build_company,
    build_element,
    build_generic_document,
    build_plan,
    build_process,
    build_project,
    build_project_task,
    build_user,
    build_vector_doc,
)

TOKEN = "test-token"
HEADERS = {"Authorization": f"Bearer {TOKEN}"}
NOW = datetime(2026, 12, 17, 10, 0, tzinfo=timezone.utc)
ACTIVITIES = {
    "act-tp": "Технологическое присоединение",
    "act-other": "Электромонтажные работы",
}


def _settings() -> Settings:
    return Settings(
        analytics_api_token=TOKEN,
        project_reports_n8n_webhook_url="http://n8n/projects",
        analytics_retention_days=180,
    )


def _elma() -> FakeProjectElma:
    return FakeProjectElma(
        projects=[
            build_project(
                "p1",
                name="ТП Проект 1",
                activity_ids=("act-tp",),
                counterparty_ids=("c-ind",),
                current_plan_ids=("plan-1",),
                deal_ids=("d1",),
                generic_document_ids=("doc-1",),
                tech_application_ids=("app-1",),
                created_at=datetime(2026, 10, 1, tzinfo=timezone.utc),
            ),
            build_project(
                "p2",
                name="ТП Проект 2",
                activity_ids=("act-tp",),
                counterparty_ids=("c-ind",),
                created_at=datetime(2026, 9, 1, tzinfo=timezone.utc),
            ),
            build_project(
                "p3",
                name="ТП Завершённый",
                status_code=3,
                activity_ids=("act-tp",),
                counterparty_ids=("c-ind",),
                created_at=datetime(2026, 8, 1, tzinfo=timezone.utc),
            ),
            build_project(
                "p4",
                name="Остальной проект",
                activity_ids=("act-other",),
                counterparty_ids=("c-legal",),
                created_at=datetime(2026, 7, 1, tzinfo=timezone.utc),
            ),
            build_project(
                "p5",
                name="Проект в ведении сделки",
                status_code=6,
                activity_ids=("act-tp",),
                counterparty_ids=("c-ind",),
            ),
        ],
        companies=[
            build_company("c-ind", name="Иванов Иван Иванович", is_individual=True),
            build_company("c-legal", name="ООО Ромашка", is_individual=False),
        ],
        users=[build_user("u1", "Петров Пётр")],
        activities=ACTIVITIES,
        plans=[build_plan("plan-1", "p1")],
        plan_elements=[
            build_element(
                "el-1",
                plan_id="plan-1",
                start_date=datetime(2026, 10, 1, tzinfo=timezone.utc),
                end_date=datetime(2026, 12, 10, tzinfo=timezone.utc),
            ),
        ],
        tasks=[build_project_task("t1", project_id="p1", status_code=2)],
        processes=[
            build_process(
                "proc-1",
                project_ids=("p1",),
                current_step_since=datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc),
            ),
        ],
        documents=[
            build_generic_document("doc-1", project_ids=("p1",)),
        ],
        vector_docs=[build_vector_doc("doc-1", content="Текст акта")],
    )


def _container(
    *,
    elma: FakeProjectElma | None = None,
    factory: FakeProjectUnitOfWorkFactory | None = None,
    webhook: FakeProjectWebhook | None = None,
    webhook_url: str = "http://n8n/projects",
) -> Container:
    factory = factory or FakeProjectUnitOfWorkFactory()
    factory.store.now = NOW
    elma = elma or _elma()
    for document in elma.vector_docs:
        factory.store.vector_docs[document.document_id] = document
    logger = RecordingLogger()
    clock = lambda: NOW  # noqa: E731
    webhook = webhook or FakeProjectWebhook()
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
        refresh_project=RefreshProjectReportUseCase(
            uow_factory=factory,
            webhook=webhook,
            logger=logger,
            webhook_url=webhook_url,
            api_token=TOKEN,
            clock=clock,
        ),
        query_project=QueryProjectReportUseCase(
            uow_factory=factory,
            logger=logger,
            clock=clock,
        ),
        prepare_project=PrepareProjectReportUseCase(
            elma=elma,
            elma_common=elma,
            uow_factory=factory,
            logger=logger,
            clock=clock,
        ),
        project_summaries=GetProjectSummariesUseCase(
            uow_factory=factory,
            logger=logger,
        ),
        save_project_summary=SaveProjectSummaryUseCase(
            uow_factory=factory,
            logger=logger,
        ),
        complete_project=CompleteProjectReportUseCase(
            uow_factory=factory,
            logger=logger,
            retention_days=180,
            clock=clock,
        ),
        fail_project=FailProjectReportUseCase(
            uow_factory=factory,
            logger=logger,
        ),
    )


@pytest.fixture
def client() -> Iterator[tuple[TestClient, Container, FakeProjectUnitOfWorkFactory]]:
    app = create_app(_settings())
    factory = FakeProjectUnitOfWorkFactory()
    container = _container(factory=factory)
    app.state.analytics_container = container
    with TestClient(app) as test_client:
        app.state.analytics_container = container
        yield test_client, container, factory


class TestProjectRefresh:
    """Запуск формирования отчёта по проектам."""

    def test_refresh_default_category_all(self, client):
        test_client, container, factory = client
        response = test_client.post(
            "/api/v1/project-reports/refresh",
            json={},
            headers=HEADERS,
        )
        assert response.status_code == 200
        body = response.json()
        assert body["state"] == "forming"
        assert body["category"] == "all"
        assert body["limit_per_category"] == 0
        assert container.webhook.calls[0][2] == body["run_id"]
        run = factory.store.runs[body["run_id"]]
        assert run.category == "all"
        assert run.state == "forming"

    def test_refresh_category_and_limit(self, client):
        test_client, _, factory = client
        response = test_client.post(
            "/api/v1/project-reports/refresh",
            json={"category": "tc", "limit": 5},
            headers=HEADERS,
        )
        assert response.status_code == 200
        body = response.json()
        assert body["category"] == "tc"
        assert body["limit_per_category"] == 5
        assert factory.store.runs[body["run_id"]].limit_per_category == 5

    def test_refresh_invalid_category_400(self, client):
        test_client, _, _ = client
        response = test_client.post(
            "/api/v1/project-reports/refresh",
            json={"category": "unknown"},
            headers=HEADERS,
        )
        assert response.status_code == 400

    def test_refresh_negative_limit_400(self, client):
        test_client, _, _ = client
        response = test_client.post(
            "/api/v1/project-reports/refresh",
            json={"category": "all", "limit": -1},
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
                "/api/v1/project-reports/refresh",
                json={},
                headers=HEADERS,
            )
        assert response.status_code == 503

    def test_second_refresh_replaces_forming(self, client):
        test_client, _, factory = client
        first = test_client.post(
            "/api/v1/project-reports/refresh",
            json={},
            headers=HEADERS,
        ).json()
        second = test_client.post(
            "/api/v1/project-reports/refresh",
            json={},
            headers=HEADERS,
        ).json()
        assert factory.store.runs[first["run_id"]].state == "error"
        assert factory.store.runs[first["run_id"]].error == "заменён новым формированием"
        assert factory.store.runs[second["run_id"]].state == "forming"

    def test_latest_404_without_runs(self, client):
        test_client, _, _ = client
        response = test_client.get("/api/v1/project-reports/latest", headers=HEADERS)
        assert response.status_code == 404
        assert response.json() == {"detail": "report not found"}

    def test_latest_invalid_category_400(self, client):
        test_client, _, _ = client
        response = test_client.get(
            "/api/v1/project-reports/latest",
            params={"category": "bad"},
            headers=HEADERS,
        )
        assert response.status_code == 400


class TestProjectFullFlow:
    """refresh → prepare → summary → complete → latest."""

    def test_full_flow_all(self, client):
        test_client, _, factory = client
        run_id = test_client.post(
            "/api/v1/project-reports/refresh",
            json={"category": "all"},
            headers=HEADERS,
        ).json()["run_id"]

        prepared = test_client.post(
            f"/api/v1/project-reports/runs/{run_id}/prepare",
            headers=HEADERS,
        )
        assert prepared.status_code == 200
        body = prepared.json()
        assert body["projects_count"] == 4
        assert body["completed_count"] == 1
        packages = {item["project_id"]: item for item in body["projects"]}
        assert set(packages) == {"p1", "p2", "p4"}
        assert packages["p1"]["category"] == "tc"
        assert packages["p4"]["category"] == "other"
        assert packages["p1"]["package"]["plan"]["present"] is True
        assert packages["p2"]["package"]["plan"]["present"] is False
        # Проект статуса 6 в охват не попал.
        assert "p5" not in packages

        summaries = test_client.get(
            f"/api/v1/project-reports/runs/{run_id}/summaries",
            headers=HEADERS,
        )
        assert summaries.status_code == 200
        data = summaries.json()
        assert set(data["categories"]) == {"tc", "other"}
        tc = data["categories"]["tc"]
        assert {item["project_id"] for item in tc["projects"]} == {"p1", "p2"}
        assert tc["stats"]["projects_total"] == 3
        assert tc["stats"]["active"] == 2
        assert tc["stats"]["completed"] == 1

        saved = test_client.post(
            f"/api/v1/project-reports/runs/{run_id}/projects/p1/summary",
            json={
                "summary": {
                    "stage": "сбор документов",
                    "stage_assessment": "идёт 16 дней",
                    "summary": "проект в работе",
                    "risks": ["нет договора"],
                    "recommendations": ["запросить договор"],
                },
                "model": "gemma4:12b",
            },
            headers=HEADERS,
        )
        assert saved.status_code == 200
        assert saved.json() == {"status": "ok"}

        completed = test_client.post(
            f"/api/v1/project-reports/runs/{run_id}/complete",
            json={
                "synthesis": {
                    "tc": {
                        "overview": "обзор ТП",
                        "key_risks": ["риск ТП"],
                        "recommendations": ["рекомендация ТП"],
                    },
                    "other": {
                        "overview": "обзор остальных",
                        "key_risks": [],
                        "recommendations": [],
                    },
                },
                "model": "gemma4:12b",
                "errors": [],
            },
            headers=HEADERS,
        )
        assert completed.status_code == 200
        assert completed.json() == {"status": "ready", "run_id": run_id}

        latest = test_client.get(
            "/api/v1/project-reports/latest",
            params={"category": "tc"},
            headers=HEADERS,
        )
        assert latest.status_code == 200
        payload = latest.json()
        assert payload["state"] == "ready"
        assert payload["category"] == "tc"
        assert set(payload["report"]["categories"]) == {"tc"}
        tc_block = payload["report"]["categories"]["tc"]
        assert tc_block["overview"] == "обзор ТП"
        project = next(
            item for item in tc_block["projects"] if item["project_id"] == "p1"
        )
        assert project["ai"]["status"] == "ok"
        assert project["ai"]["stage"] == "сбор документов"
        assert project["ai"]["risks"] == ["нет договора"]
        # p2 остался без выжимки.
        p2 = next(item for item in tc_block["projects"] if item["project_id"] == "p2")
        assert p2["ai"]["status"] == "pending"

        full_latest = test_client.get(
            "/api/v1/project-reports/latest",
            headers=HEADERS,
        )
        assert full_latest.status_code == 200
        assert set(full_latest.json()["report"]["categories"]) == {"tc", "other"}

        by_run = test_client.get(
            f"/api/v1/project-reports/runs/{run_id}",
            headers=HEADERS,
        )
        assert by_run.status_code == 200
        assert by_run.json()["run_id"] == run_id

    def test_prepare_category_tc_and_limit(self, client):
        test_client, container, _ = client
        run_id = test_client.post(
            "/api/v1/project-reports/refresh",
            json={"category": "tc", "limit": 2},
            headers=HEADERS,
        ).json()["run_id"]
        response = test_client.post(
            f"/api/v1/project-reports/runs/{run_id}/prepare",
            headers=HEADERS,
        )
        assert response.status_code == 200
        body = response.json()
        # limit=2 на категорию tc: в срез попадают p1, p2 (новые первыми).
        assert body["projects_count"] == 2
        assert body["completed_count"] == 0
        assert {item["project_id"] for item in body["projects"]} == {"p1", "p2"}
        # Для tc грузятся три шаблона процессов (включая approvalDocument).
        assert [code for _, code in container.elma.process_calls] == [
            "technologicalConnect",
            "tech_connect_process",
            "approvalDocument",
        ]
        packages = {item["project_id"]: item for item in body["projects"]}
        # p2 без процесса: в пакете LLM прежняя пометка, в отчёте — полный note.
        assert packages["p2"]["package"]["process"] == {
            "present": False,
            "note": "Процесс ТП не найден",
        }
        assert packages["p1"]["package"]["process"]["present"] is True

    def test_prepare_loads_three_process_templates_for_tc(self, client):
        """Для категории ``tc`` грузятся заявка, процесс ТП и approvalDocument."""
        test_client, container, _ = client
        elma = container.elma
        run_id = test_client.post(
            "/api/v1/project-reports/refresh",
            json={"category": "tc"},
            headers=HEADERS,
        ).json()["run_id"]
        response = test_client.post(
            f"/api/v1/project-reports/runs/{run_id}/prepare",
            headers=HEADERS,
        )
        assert response.status_code == 200
        assert elma.process_calls == [
            (
                "technological_connection_1.technologicalConnectionApplication",
                "technologicalConnect",
            ),
            ("_project_management._project", "tech_connect_process"),
            (
                "technological_connection_1.technologicalConnectionApplication",
                "approvalDocument",
            ),
        ]

    def test_prepare_loads_no_processes_for_other(self, client):
        """Для категории ``other`` процессы ТП не загружаются."""
        test_client, container, _ = client
        elma = container.elma
        run_id = test_client.post(
            "/api/v1/project-reports/refresh",
            json={"category": "other"},
            headers=HEADERS,
        ).json()["run_id"]
        response = test_client.post(
            f"/api/v1/project-reports/runs/{run_id}/prepare",
            headers=HEADERS,
        )
        assert response.status_code == 200
        assert elma.process_calls == []

    def test_prepare_groups_documents_by_project_not_shared_deal(self, client):
        """Документы проекта берутся по привязкам проекта, не по общей сделке."""
        test_client, container, factory = client
        elma = FakeProjectElma(
            projects=[
                build_project(
                    "p1",
                    activity_ids=("act-tp",),
                    counterparty_ids=("c-ind",),
                    deal_ids=("shared",),
                    incoming_contract_ids=("in-1",),
                    generic_document_ids=("g1",),
                    created_at=datetime(2026, 10, 1, tzinfo=timezone.utc),
                ),
                build_project(
                    "p2",
                    activity_ids=("act-tp",),
                    counterparty_ids=("c-ind",),
                    deal_ids=("shared",),
                    created_at=datetime(2026, 9, 1, tzinfo=timezone.utc),
                ),
            ],
            companies=[
                build_company("c-ind", name="Иванов Иван Иванович", is_individual=True),
            ],
            users=[build_user("u1", "Петров Пётр")],
            activities=ACTIVITIES,
            documents=[
                build_generic_document("g1", project_ids=("p1",)),
                # Документ с той же сделкой, но без привязки к проекту p2.
                build_generic_document("g-shared", deal_ids=("shared",)),
            ],
            contracts=[
                Contract(
                    contract_id="in-1",
                    name="Входящий договор",
                    kind="incoming_contract",
                    deal_ids=("shared",),
                    project_ids=("p1",),
                ),
            ],
            letters=[
                build_generic_document(
                    "l1",
                    kind="letter",
                    direction="outgoing",
                    project_ids=("p1",),
                ),
                build_generic_document(
                    "l2",
                    kind="letter",
                    direction="incoming",
                    related_ids=("l1",),
                ),
            ],
        )
        container.elma = elma
        container.prepare_project = PrepareProjectReportUseCase(
            elma=elma,
            elma_common=elma,
            uow_factory=factory,
            logger=container.prepare_project._logger,
            clock=lambda: NOW,
        )
        run_id = test_client.post(
            "/api/v1/project-reports/refresh",
            json={"category": "tc"},
            headers=HEADERS,
        ).json()["run_id"]
        response = test_client.post(
            f"/api/v1/project-reports/runs/{run_id}/prepare",
            headers=HEADERS,
        )
        assert response.status_code == 200
        latest = test_client.get(
            "/api/v1/project-reports/latest",
            params={"category": "tc"},
            headers=HEADERS,
        ).json()
        by_id = {
            item["project_id"]: item
            for item in latest["report"]["categories"]["tc"]["projects"]
        }
        p1_docs = by_id["p1"]["documents"]
        p2_docs = by_id["p2"]["documents"]
        assert {item["id"] for item in p1_docs["generic"]} == {"g1"}
        assert {item["id"] for item in p1_docs["incoming_contracts"]} == {"in-1"}
        assert {item["id"] for item in p1_docs["letters"]} == {"l1", "l2"}
        assert p2_docs["total"] == 0
        assert p2_docs["generic"] == []
        # Письма запрашивались без фильтра по сделке.
        assert elma.letter_calls == [None]

    def test_prepare_category_other_limit(self, client):
        test_client, _, _ = client
        run_id = test_client.post(
            "/api/v1/project-reports/refresh",
            json={"category": "other", "limit": 1},
            headers=HEADERS,
        ).json()["run_id"]
        response = test_client.post(
            f"/api/v1/project-reports/runs/{run_id}/prepare",
            headers=HEADERS,
        )
        assert response.status_code == 200
        body = response.json()
        assert body["projects_count"] == 1
        assert [item["project_id"] for item in body["projects"]] == ["p4"]

    def test_latest_category_falls_back_to_all_run(self, client):
        test_client, _, _ = client
        run_id = test_client.post(
            "/api/v1/project-reports/refresh",
            json={"category": "all"},
            headers=HEADERS,
        ).json()["run_id"]
        test_client.post(
            f"/api/v1/project-reports/runs/{run_id}/prepare",
            headers=HEADERS,
        )
        latest = test_client.get(
            "/api/v1/project-reports/latest",
            params={"category": "other"},
            headers=HEADERS,
        )
        assert latest.status_code == 200
        body = latest.json()
        assert body["run_id"] == run_id
        assert set(body["report"]["categories"]) == {"other"}

    def test_prepare_conflict_when_not_forming(self, client):
        test_client, _, _ = client
        run_id = test_client.post(
            "/api/v1/project-reports/refresh",
            json={},
            headers=HEADERS,
        ).json()["run_id"]
        test_client.post(
            f"/api/v1/project-reports/runs/{run_id}/fail",
            json={"error": "boom"},
            headers=HEADERS,
        )
        response = test_client.post(
            f"/api/v1/project-reports/runs/{run_id}/prepare",
            headers=HEADERS,
        )
        assert response.status_code == 409

    def test_prepare_unknown_run_404(self, client):
        test_client, _, _ = client
        response = test_client.post(
            "/api/v1/project-reports/runs/unknown/prepare",
            headers=HEADERS,
        )
        assert response.status_code == 404

    def test_save_summary_unknown_project_404(self, client):
        test_client, _, _ = client
        run_id = test_client.post(
            "/api/v1/project-reports/refresh",
            json={},
            headers=HEADERS,
        ).json()["run_id"]
        test_client.post(
            f"/api/v1/project-reports/runs/{run_id}/prepare",
            headers=HEADERS,
        )
        response = test_client.post(
            f"/api/v1/project-reports/runs/{run_id}/projects/unknown/summary",
            json={"error": "boom"},
            headers=HEADERS,
        )
        assert response.status_code == 404

    def test_save_summary_conflict_when_not_forming(self, client):
        test_client, _, _ = client
        run_id = test_client.post(
            "/api/v1/project-reports/refresh",
            json={},
            headers=HEADERS,
        ).json()["run_id"]
        test_client.post(
            f"/api/v1/project-reports/runs/{run_id}/prepare",
            headers=HEADERS,
        )
        test_client.post(
            f"/api/v1/project-reports/runs/{run_id}/fail",
            json={"error": "boom"},
            headers=HEADERS,
        )
        response = test_client.post(
            f"/api/v1/project-reports/runs/{run_id}/projects/p1/summary",
            json={"summary": {"stage": "x"}},
            headers=HEADERS,
        )
        assert response.status_code == 409

    def test_complete_conflict_when_not_forming(self, client):
        test_client, _, _ = client
        run_id = test_client.post(
            "/api/v1/project-reports/refresh",
            json={},
            headers=HEADERS,
        ).json()["run_id"]
        test_client.post(
            f"/api/v1/project-reports/runs/{run_id}/fail",
            json={"error": "boom"},
            headers=HEADERS,
        )
        response = test_client.post(
            f"/api/v1/project-reports/runs/{run_id}/complete",
            json={"synthesis": {}},
            headers=HEADERS,
        )
        assert response.status_code == 409

    def test_fail_marks_error(self, client):
        test_client, _, _ = client
        run_id = test_client.post(
            "/api/v1/project-reports/refresh",
            json={},
            headers=HEADERS,
        ).json()["run_id"]
        response = test_client.post(
            f"/api/v1/project-reports/runs/{run_id}/fail",
            json={"error": "LLM недоступна"},
            headers=HEADERS,
        )
        assert response.status_code == 200
        assert response.json() == {"status": "error", "run_id": run_id}
        latest = test_client.get(
            "/api/v1/project-reports/latest",
            headers=HEADERS,
        ).json()
        assert latest["state"] == "error"
        assert latest["error"] == "LLM недоступна"

    def test_requires_bearer_token(self, client):
        test_client, _, _ = client
        response = test_client.get("/api/v1/project-reports/latest")
        assert response.status_code == 401
