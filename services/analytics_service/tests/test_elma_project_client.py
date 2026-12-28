"""Тесты адаптера ELMA365 для отчёта по проектам (``httpx.MockTransport``)."""

from __future__ import annotations

import json
from typing import Any

import httpx

from app.core.config import Settings
from app.domain.models.analytics import VectorDoc
from app.infrastructure.external.elma_client import ElmaAnalyticsClient


def _settings() -> Settings:
    return Settings(
        elma_base_url="https://elma.test",
        elma_token="secret",
        elma_max_retries=2,
        elma_retry_base_delay_sec=0.001,
        elma_retry_max_delay_sec=0.002,
    )


def _client(handler) -> ElmaAnalyticsClient:
    transport = httpx.MockTransport(handler)
    http_client = httpx.AsyncClient(transport=transport)
    return ElmaAnalyticsClient(_settings(), client=http_client)


def _response(items: list[dict], *, total: int | None = None) -> httpx.Response:
    return httpx.Response(
        200,
        json={"success": True, "result": {"result": items, "total": total or len(items)}},
    )


class TestProjectClient:
    """Проекты, планы, элементы, задачи, процессы, документы и вектор."""

    async def test_projects_request_and_mapping(self):
        captured: list[tuple[str, dict[str, Any]]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            captured.append((str(request.url), json.loads(request.content)))
            return _response(
                [
                    {
                        "__id": "p1",
                        "__name": "Проект ТП",
                        "__status": {"order": 0, "status": 2},
                        "_current_stage": {"__id": "s1", "__name": "В работе"},
                        "_project_manager": ["u1"],
                        "companyActivities": ["act-tp"],
                        "counterparty": ["c-ind"],
                        "deal": ["d1"],
                        "_start_date": "2026-07-01T00:00:00Z",
                        "_end_date": "2026-12-31T00:00:00Z",
                        "__createdAt": "2026-06-01T10:00:00Z",
                        "__updatedAt": "2026-12-10T10:00:00Z",
                        "_current_plan": ["plan-1"],
                        "_archived_plans": ["plan-old"],
                        "_drafts": ["plan-draft"],
                        "genericDocuments": ["doc-1"],
                        "incomingContracts": ["in-1"],
                        "outgoingContracts": ["out-1"],
                        "projectBudget": ["f1"],
                        "technologicalConnectionApplication": ["app-1"],
                        "completionPercentage": 42.5,
                    },
                ],
            )

        client = _client(handler)
        projects = await client.fetch_projects()
        await client.aclose()

        url, payload = captured[0]
        assert url == "https://elma.test/pub/v1/app/_project_management/_project/list"
        assert payload["active"] is True
        assert payload["fields"]["_current_stage"] is True
        project = projects[0]
        assert project.project_id == "p1"
        assert project.name == "Проект ТП"
        assert project.status_code == 2
        assert project.stage_name == "В работе"
        assert project.manager_ids == ("u1",)
        assert project.activity_ids == ("act-tp",)
        assert project.counterparty_ids == ("c-ind",)
        assert project.deal_ids == ("d1",)
        assert project.current_plan_ids == ("plan-1",)
        assert project.archived_plan_ids == ("plan-old",)
        assert project.draft_plan_ids == ("plan-draft",)
        assert project.generic_document_ids == ("doc-1",)
        assert project.incoming_contract_ids == ("in-1",)
        assert project.outgoing_contract_ids == ("out-1",)
        assert project.budget_file_ids == ("f1",)
        assert project.tech_connection_application_ids == ("app-1",)
        assert project.completion_percentage == 42.5
        assert project.url.endswith(
            "/_project_management/_project(p:item/_project_management/_project/p1)",
        )

    async def test_plan_elements_do_not_request_fact_dates(self):
        captured: list[dict[str, Any]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            captured.append(json.loads(request.content))
            return _response(
                [
                    {
                        "__id": "el1",
                        "__name": "Этап 1",
                        "_element_type": "phase",
                        "_progress": 50,
                        "_start_date": "2026-10-01T00:00:00Z",
                        "_end_date": "2026-12-31T00:00:00Z",
                        "_project_plan": ["plan-1"],
                        "_responsible": ["u1"],
                        "_parent": [],
                        "_unscheduled": False,
                        "__createdAt": "2026-09-01T00:00:00Z",
                    },
                ],
            )

        client = _client(handler)
        elements = await client.fetch_plan_elements()
        await client.aclose()

        fields = captured[0]["fields"]
        assert "_start_date_fact" not in fields
        assert "_end_date_fact" not in fields
        assert fields["_start_date"] is True
        assert fields["_end_date"] is True
        assert fields["_progress"] is True
        assert captured[0]["active"] is True
        element = elements[0]
        assert element.element_id == "el1"
        assert element.plan_ids == ("plan-1",)
        assert element.progress == 50.0
        assert element.responsible_ids == ("u1",)

    async def test_project_tasks_mapping(self):
        def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            assert url.endswith("/app/_project_management/_project_task/list")
            return _response(
                [
                    {
                        "__id": "t1",
                        "__name": "Задача проекта",
                        "__status": {"order": 0, "status": 2},
                        "_project": ["p1"],
                        "_start_date": "2026-11-01T00:00:00Z",
                        "_end_date": "2026-12-01T00:00:00Z",
                        "_start_date_fact": "2026-11-02T00:00:00Z",
                        "_end_date_fact": None,
                        "_progress": 30,
                        "_responsible": ["u1"],
                        "_type": "task",
                    },
                ],
            )

        client = _client(handler)
        tasks = await client.fetch_project_tasks()
        await client.aclose()

        task = tasks[0]
        assert task.task_id == "t1"
        assert task.project_id == "p1"
        assert task.status_code == 2
        assert task.responsible_ids == ("u1",)
        assert task.start_date_fact is not None

    async def test_process_instances_by_template_active_latest(self):
        captured: list[tuple[str, dict[str, Any]]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            captured.append((str(request.url), json.loads(request.content)))
            return _response(
                [
                    {
                        "__id": "proc-1",
                        "__name": "Процесс ТП",
                        "__state": "exec",
                        "__createdAt": "2026-11-01T10:00:00Z",
                        "__flowHistory": {
                            "flow": [
                                {"name": "Старт", "createdAt": "2026-11-01T10:00:00Z"},
                                {
                                    "name": "Выполнить СМР и ПНР",
                                    "path": "/items/smr",
                                    "createdAt": "2026-12-01T07:45:23Z",
                                },
                                {
                                    "name": "Без даты",
                                    "path": "/items/list",
                                    "createdAt": None,
                                },
                            ],
                        },
                        "__tasks": {
                            "task-1": {
                                "__id": "task-1",
                                "__name": (
                                    "Выполнить СМР и ПНР по проекту "
                                    "26_080_Субботин В.В."
                                ),
                                "path": "/items/smr",
                                "state": "in_progress",
                                "dueDate": "2026-12-20T10:00:00Z",
                                "__createdAt": "2026-12-01T07:45:23Z",
                                "__updatedAt": "2026-12-01T08:00:00Z",
                                "performers": ["u1"],
                            },
                            "task-2": {
                                "__id": "task-2",
                                "__name": "Закрытая",
                                "path": "/items/other",
                                "state": "closed",
                                "__createdAt": "2026-11-02T10:00:00Z",
                                "performers": "u2",
                            },
                        },
                        "_project": ["p1"],
                    },
                ],
            )

        client = _client(handler)
        instances = await client.fetch_process_instances(
            "_project_management._project",
            "tech_connect_process",
        )
        await client.aclose()

        url, payload = captured[0]
        assert url == (
            "https://elma.test/pub/v1/bpm/instance/bytemplate/"
            "_project_management._project/tech_connect_process/list"
        )
        assert payload["size"] == 1000
        instance = instances[0]
        assert instance.instance_id == "proc-1"
        assert instance.kind == "tech_connect_process"
        assert instance.state == "exec"
        assert instance.project_ids == ("p1",)
        assert instance.current_step == "Выполнить СМР и ПНР"
        assert instance.current_step_since is not None
        assert instance.current_step_since.isoformat().startswith("2026-12-01T07:45:23")
        # dict-формат __tasks развёрнут в список обеих задач.
        assert len(instance.open_tasks) == 2
        first = instance.open_tasks[0]
        assert first["task_id"] == "task-1"
        assert first["name"].startswith("Выполнить СМР и ПНР по проекту")
        assert first["step_name"] == "Выполнить СМР и ПНР"
        assert first["state"] == "in_progress"
        assert first["due_date"] == "2026-12-20T10:00:00+00:00"
        assert first["performers"] == ["u1"]
        assert first["created_at"] == "2026-12-01T07:45:23+00:00"
        assert first["updated_at"] == "2026-12-01T08:00:00+00:00"
        assert first["path"] == "/items/smr"
        second = instance.open_tasks[1]
        assert second["task_id"] == "task-2"
        assert second["step_name"] is None  # path не сопоставлен с flow
        assert second["performers"] == ["u2"]  # строка поддержана
        assert second["path"] == "/items/other"
        # Шаг без даты в хвосте истории есть, но current_step не затирает.
        assert instance.history_tail[-1]["name"] == "Без даты"

    async def test_process_gateway_step_does_not_clear_current_step(self):
        """Безымянный ``gateway`` в конце истории не затирает текущий шаг."""
        def handler(request: httpx.Request) -> httpx.Response:
            return _response(
                [
                    {
                        "__id": "proc-2",
                        "__name": "Процесс ТП",
                        "__state": "wait",
                        "__flowHistory": {
                            "flow": [
                                {
                                    "name": "Выполнить СМР и ПНР",
                                    "path": "/items/smr",
                                    "createdAt": "2026-12-01T07:45:23Z",
                                },
                                {
                                    "name": "",
                                    "path": "/items/gw",
                                    "type": "gateway",
                                    "createdAt": "2026-12-02T10:00:00Z",
                                },
                            ],
                        },
                        "__tasks": {},
                        "_project": ["p1"],
                    },
                ],
            )

        client = _client(handler)
        instances = await client.fetch_process_instances(
            "_project_management._project",
            "tech_connect_process",
        )
        await client.aclose()
        instance = instances[0]
        assert instance.current_step == "Выполнить СМР и ПНР"
        assert instance.current_step_since is not None
        assert instance.current_step_since.isoformat().startswith("2026-12-01T07:45:23")
        assert instance.open_tasks == ()

    async def test_parent_mapping_and_approval_document_project(self):
        def handler(request: httpx.Request) -> httpx.Response:
            return _response(
                [
                    {
                        "__id": "child-1",
                        "__name": "Согласование документа (Заявка от Иванова)",
                        "__state": "exec",
                        "project": ["p1"],
                        "__parent": {
                            "id": "app-1",
                            "path": "/items/app",
                            "branch": "00000000-0000-0000-0000-000000000000",
                        },
                        "__flowHistory": {
                            "flow": [
                                {
                                    "name": "Согласовать",
                                    "path": "/items/approve",
                                    "createdAt": "2026-12-05T10:00:00Z",
                                },
                            ],
                        },
                        "__tasks": {
                            "child-task": {
                                "__id": "child-task",
                                "__name": "Согласовать Исходящий договор с Ивановым",
                                "path": "/items/approve",
                                "state": "in_progress",
                                "performers": ["u1"],
                            },
                        },
                    },
                ],
            )

        client = _client(handler)
        instances = await client.fetch_process_instances(
            "technological_connection_1.technologicalConnectionApplication",
            "approvalDocument",
        )
        await client.aclose()
        instance = instances[0]
        assert instance.kind == "approvalDocument"
        assert instance.project_ids == ("p1",)
        assert instance.parent_id == "app-1"
        assert instance.open_tasks[0]["step_name"] == "Согласовать"
        assert instance.open_tasks[0]["performers"] == ["u1"]

    async def test_application_process_uses_project_field(self):
        def handler(request: httpx.Request) -> httpx.Response:
            return _response(
                [
                    {
                        "__id": "app-1",
                        "__name": "Заявка",
                        "__state": "done",
                        "project": ["p1"],
                        "__flowHistory": {"flow": []},
                        "__tasks": [],
                    },
                ],
            )

        client = _client(handler)
        instances = await client.fetch_process_instances(
            "technological_connection_1.technologicalConnectionApplication",
            "technologicalConnect",
        )
        await client.aclose()
        assert instances[0].project_ids == ("p1",)
        assert instances[0].kind == "technologicalConnect"

    async def test_companies_individual_flag(self):
        def handler(request: httpx.Request) -> httpx.Response:
            return _response(
                [
                    {"__id": "c1", "__name": "Физлицо", "subjectLegalForm": True},
                    {"__id": "c2", "__name": "ООО", "subjectLegalForm": "ООО"},
                    {"__id": "c3", "__name": "ООО 2", "subjectLegalForm": False},
                ],
            )

        client = _client(handler)
        companies = await client.fetch_companies()
        await client.aclose()
        assert [item.is_individual for item in companies] == [True, False, False]

    async def test_activities_and_generic_documents_and_letters(self):
        def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if "/company_activities/list" in url:
                return _response(
                    [
                        {"__id": "act-tp", "__name": "Технологическое присоединение"},
                        {"__id": "act-other", "__name": "Электромонтаж"},
                    ],
                )
            if "/generic_document/list" in url:
                return _response(
                    [
                        {
                            "__id": "g1",
                            "__name": "Акт",
                            "project": ["p1"],
                            "deal": ["d1"],
                            "shortTitle": "Акт",
                        },
                    ],
                )
            if "/incoming_correspondence/list" in url:
                return _response(
                    [
                        {
                            "__id": "l1",
                            "__name": "Входящее письмо",
                            "subject": "Тема",
                            "project": [],
                            "deal": ["d1"],
                        },
                        {
                            "__id": "l2",
                            "__name": "Чужое письмо",
                            "subject": "Другая тема",
                            "deal": ["d9"],
                        },
                    ],
                )
            if "/outgoing_correspondence/list" in url:
                return _response([])
            return _response([])

        client = _client(handler)
        activities = await client.fetch_activities()
        documents = await client.fetch_generic_documents()
        letters = await client.fetch_letters(["d1"])
        await client.aclose()
        assert activities == {
            "act-tp": "Технологическое присоединение",
            "act-other": "Электромонтаж",
        }
        assert documents[0].kind == "generic"
        assert documents[0].project_ids == ("p1",)
        assert documents[0].deal_ids == ("d1",)
        assert [item.document_id for item in letters] == ["l1"]
        assert letters[0].kind == "letter"
        assert letters[0].direction == "incoming"

    async def test_document_links_are_mapped_for_project_attribution(self):
        def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if "/generic_document/list" in url:
                return _response(
                    [
                        {
                            "__id": "g1",
                            "__name": "Приложение",
                            "project": [],
                            "deal": [],
                            "incomingContract": ["c1"],
                            "outgoingCorrespondence": ["l1"],
                        },
                    ],
                )
            if "/incoming_correspondence/list" in url:
                return _response(
                    [
                        {
                            "__id": "l2",
                            "__name": "Входящее письмо",
                            "outgoingCorrespondence": ["l1"],
                        },
                    ],
                )
            if "/outgoing_correspondence/list" in url:
                return _response(
                    [
                        {
                            "__id": "l1",
                            "__name": "Исходящее письмо",
                            "project": ["p1"],
                            "incomingCorrespondence": ["l2"],
                            "genericDocument": ["g1"],
                            "relatedDocumentsTable": {
                                "rows": [
                                    {
                                        "anyApp": [
                                            {
                                                "id": "l3",
                                                "code": "incoming_correspondence",
                                                "namespace": "chancellery",
                                            },
                                        ],
                                    },
                                ],
                            },
                        },
                    ],
                )
            if "/additional_agreements/list" in url:
                return _response(
                    [
                        {
                            "__id": "a1",
                            "__name": "Доп. соглашение",
                            "project": ["p1"],
                            "incomingContract": ["c1"],
                            "outgoingContract": [],
                        },
                    ],
                )
            return _response([])

        client = _client(handler)
        generic = await client.fetch_generic_documents()
        incoming = await client.fetch_letters()
        addendums = await client.fetch_addendums({})
        await client.aclose()

        assert set(generic[0].related_ids) == {"c1", "l1"}
        by_id = {item.document_id: item for item in incoming}
        assert set(by_id["l1"].related_ids) >= {"l2", "g1", "l3"}
        assert by_id["l2"].related_ids == ("l1",)
        assert addendums[0].project_ids == ("p1",)
        assert addendums[0].contract_ids == ("c1",)

    async def test_letters_without_deal_filter_return_all(self):
        captured: dict[str, dict[str, Any]] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            captured[url.rsplit("/", 2)[-2]] = json.loads(request.content)
            if "/incoming_correspondence/list" in url:
                return _response([{"__id": "l1", "__name": "Без сделки"}])
            if "/outgoing_correspondence/list" in url:
                return _response([{"__id": "l2", "__name": "Без сделки"}])
            return _response([])

        client = _client(handler)
        letters = await client.fetch_letters()
        await client.aclose()
        assert {item.document_id for item in letters} == {"l1", "l2"}
        incoming_fields = captured["incoming_correspondence"]["fields"]
        outgoing_fields = captured["outgoing_correspondence"]["fields"]
        assert incoming_fields["outgoingCorrespondence"] is True
        assert "incomingCorrespondence" not in incoming_fields
        assert "genericDocument" not in incoming_fields
        assert outgoing_fields["incomingCorrespondence"] is True
        assert outgoing_fields["genericDocument"] is True
        assert "outgoingCorrespondence" not in outgoing_fields

    async def test_vector_repository_query(self):
        """Векторный репозиторий выбирает тексты по id и не падает без таблиц."""
        from sqlalchemy.exc import ProgrammingError

        from app.infrastructure.persistence.project_repository import (
            ProjectVectorRepository,
        )

        executed: list[tuple[str, dict[str, Any]]] = []

        class _Result:
            def __init__(self, rows):
                self._rows = rows

            def mappings(self):
                return self._rows

        class _Connection:
            def __init__(self, rows=None, error=None):
                self._rows = rows or []
                self._error = error

            async def execute(self, statement, params):
                executed.append((str(statement), dict(params)))
                if self._error is not None:
                    raise self._error
                return _Result(self._rows)

        repository = ProjectVectorRepository(
            _Connection(
                rows=[
                    {
                        "document_id": "doc-1",
                        "doc_kind": "outgoing_contract",
                        "name": "Договор 1",
                        "content": "Текст договора",
                    },
                ],
            ),
        )
        docs = await repository.fetch_vector_docs(["doc-1", "doc-2", "doc-1"])
        assert executed[0][1]["document_ids"] == ["doc-1", "doc-2"]
        assert isinstance(docs[0], VectorDoc)
        assert docs[0].document_id == "doc-1"
        assert docs[0].content == "Текст договора"
        assert docs[0].doc_kind == "outgoing_contract"
        assert "document_index_journal" in executed[0][0]
        assert "status = 'indexed'" in executed[0][0]

        broken = ProjectVectorRepository(
            _Connection(
                error=ProgrammingError(
                    "SELECT ...",
                    {},
                    Exception("relation does not exist"),
                ),
            ),
        )
        assert await broken.fetch_vector_docs(["doc-1"]) == []
        assert await repository.fetch_vector_docs([]) == []
