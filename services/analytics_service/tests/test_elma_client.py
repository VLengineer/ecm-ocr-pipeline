"""Тесты адаптера ELMA365 на ``httpx.MockTransport`` (без реальной сети)."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

import httpx
import pytest

from app.core.config import Settings
from app.domain.errors import ElmaApiError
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


class TestDeals:
    """Охват сделок: ``filter.tf.status`` = active/deferred."""

    async def test_deals_filter_and_mapping(self):
        captured: list[tuple[str, dict[str, Any]]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            payload = json.loads(request.content)
            captured.append((str(request.url), payload))
            return _response(
                [
                    {
                        "__id": "d1",
                        "__name": "Сделка 1",
                        "status": "active",
                        "__status": {"order": 0, "status": 11},
                        "_owner": ["u1"],
                        "_companies": ["c1"],
                        "dealAmount": {"cents": 400000000, "currency": "RUB"},
                        "priority": "high",
                        "description": "desc",
                        "__createdAt": "2026-11-01T10:00:00.123456789Z",
                        "__updatedAt": "2026-12-10T10:00:00Z",
                    },
                    {
                        "__id": "d2",
                        "__name": "Сделка 2",
                        "status": "deferred",
                        "__status": {"order": 0, "status": 8},
                        "_companies": [],
                        "dealAmount": None,
                    },
                ],
            )

        client = _client(handler)
        deals = await client.fetch_deals()
        await client.aclose()

        url, payload = captured[0]
        assert url == "https://elma.test/pub/v1/app/_clients/_leads/list"
        assert payload["filter"] == {"tf": {"status": ["active", "deferred"]}}
        assert "status" not in payload["filter"]["tf"].get("__status", {})
        assert payload["size"] == 5000
        assert payload["from"] == 0
        assert payload["fields"]["__status"] is True
        assert payload["fields"]["__tasks"] is True

        assert [deal.deal_id for deal in deals] == ["d1", "d2"]
        assert deals[0].status_code == "active"
        assert deals[0].status_name == "Активна"
        assert deals[0].amount_cents == 400000000
        assert deals[0].owner_id == "u1"
        assert deals[0].company_ids == ("c1",)
        assert deals[0].status_id == 11
        assert deals[0].created_at == datetime(2026, 11, 1, 10, 0, 0, 123456, tzinfo=timezone.utc)
        assert deals[0].url.endswith("/_clients/_leads(p:item/_clients/_leads/d1)")
        assert deals[1].status_code == "deferred"
        assert deals[1].status_name == "Отложен"
        assert deals[1].amount_cents is None

    async def test_enum_array_shape_from_live_api(self):
        """Живой Web API отдаёт ENUM массивом объектов [code, name]."""

        def handler(request: httpx.Request) -> httpx.Response:
            return _response(
                [
                    {
                        "__id": "d1",
                        "__name": "Сделка с массивом ENUM",
                        "status": [{"code": "deferred", "name": "Отложен"}],
                        "priority": [{"code": "medium", "name": "Средний"}],
                        "__status": {"order": 0, "status": 11},
                    },
                ],
            )

        client = _client(handler)
        deals = await client.fetch_deals()
        await client.aclose()

        assert deals[0].status_code == "deferred"
        assert deals[0].status_name == "Отложен"
        assert deals[0].priority == "Средний"

    async def test_statuses(self):
        def handler(request: httpx.Request) -> httpx.Response:
            assert request.method == "GET"
            assert request.headers["Authorization"] == "Bearer secret"
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "statusItems": [
                        {"id": 1, "name": "Новые", "code": "new"},
                        {"id": 11, "name": "Коммерческие переговоры", "code": "negotiation"},
                    ],
                    "groupItems": [],
                },
            )

        client = _client(handler)
        statuses = await client.fetch_lead_statuses()
        await client.aclose()
        assert statuses == {1: "Новые", 11: "Коммерческие переговоры"}

    async def test_companies(self):
        def handler(request: httpx.Request) -> httpx.Response:
            payload = json.loads(request.content)
            assert payload["fields"]["_legalName"] is True
            assert payload["fields"]["_inn"] is True
            return _response(
                [
                    {
                        "__id": "c1",
                        "__name": 'ООО "Ромашка"',
                        "_inn": "7701234567",
                        "_legalName": "Общество с ограниченной ответственностью Ромашка",
                        "subjectLegalForm": "ООО",
                        "fullNameIndividualEntity": None,
                        "shortName": "Ромашка",
                    },
                ],
            )

        client = _client(handler)
        companies = await client.fetch_companies()
        await client.aclose()
        assert companies[0].company_id == "c1"
        assert companies[0].inn == "7701234567"
        assert companies[0].legal_name == "Общество с ограниченной ответственностью Ромашка"


class TestTasks:
    """Задачи: closed:true окно, closed:false + state in_progress."""

    async def test_closed_window_request(self):
        captured: list[dict[str, Any]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            captured.append(json.loads(request.content))
            return _response(
                [
                    {
                        "__id": "t1",
                        "__name": "Позвонить",
                        "state": "closed",
                        "dueDate": "2026-12-10T10:00:00.123456789Z",
                        "__item": {"id": "d1", "code": "_leads", "namespace": "_clients"},
                        "template": "Звонок",
                        "templateNsAndCode": "_clients._leads:_call",
                        "performers": ["u1"],
                        "__updatedAt": "2026-12-10T10:00:00Z",
                        "description": "текст",
                    },
                    {
                        "__id": "t2",
                        "__name": "Задача другого приложения",
                        "state": "closed",
                        "__item": {"id": "x1", "code": "incoming_correspondence", "namespace": "chancellery"},
                        "templateNsAndCode": "_clients._leads:_call",
                    },
                ],
            )

        client = _client(handler)
        window_start = datetime(2026, 12, 7, tzinfo=timezone.utc)
        tasks = await client.fetch_tasks(
            "_clients._leads:_call",
            window_start=window_start,
            closed=True,
        )
        await client.aclose()

        payload = captured[0]
        assert payload["closed"] is True
        assert payload["filter"]["tf"]["templateNsAndCode"] == "_clients._leads:_call"
        assert isinstance(payload["filter"]["tf"]["templateNsAndCode"], str)
        assert payload["filter"]["tf"]["__updatedAt"]["min"] == "2026-12-07T00:00:00Z"
        assert payload["filter"]["tf"]["__updatedAt"]["max"] is None
        assert "state" not in payload["filter"]["tf"]
        assert "fields" not in payload
        # Фильтр по шаблону — на стороне ELMA; сервис лишь не привязывает
        # задачу чужого приложения (__item.code != _leads) к сделке.
        assert [task.task_id for task in tasks] == ["t1", "t2"]
        assert tasks[0].deal_id == "d1"
        assert tasks[0].performer_id == "u1"
        assert tasks[0].template == "_clients._leads:_call"
        assert tasks[1].deal_id is None

    async def test_open_request_state_in_progress(self):
        captured: list[dict[str, Any]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            captured.append(json.loads(request.content))
            return _response([])

        client = _client(handler)
        await client.fetch_tasks(
            "_clients._leads:_letter",
            window_start=datetime(2026, 12, 7, tzinfo=timezone.utc),
            closed=False,
        )
        await client.aclose()

        payload = captured[0]
        assert payload["closed"] is False
        assert payload["filter"]["tf"] == {
            "templateNsAndCode": "_clients._leads:_letter",
            "state": "in_progress",
        }

    async def test_closed_window_request_has_upper_bound(self):
        """Окно задач ограничено сверху: max = конец отчётной недели."""
        captured: list[dict[str, Any]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            captured.append(json.loads(request.content))
            return _response([])

        client = _client(handler)
        await client.fetch_tasks(
            "_clients._leads:_call",
            window_start=datetime(2026, 12, 13, 21, tzinfo=timezone.utc),
            window_end=datetime(2026, 12, 20, 21, tzinfo=timezone.utc),
            closed=True,
        )
        await client.aclose()

        updated = captured[0]["filter"]["tf"]["__updatedAt"]
        assert updated["min"] == "2026-12-13T21:00:00Z"
        assert updated["max"] == "2026-12-20T21:00:00Z"


class TestContractsAndOffers:
    """Договоры и КП: связь ``deal`` — массив UUID."""

    async def test_contracts_and_statuses(self):
        def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if url.endswith("/settings/status"):
                return httpx.Response(
                    200,
                    json={"statusItems": [{"id": 5, "name": "Подписан"}]},
                )
            return _response(
                [
                    {
                        "__id": "k1",
                        "__name": "Договор 1",
                        "deal": ["d1", "d2"],
                        "__status": {"order": 0, "status": 5},
                        "contractAmount": {"cents": 100000, "currency": "RUB"},
                        "contractNumber": "123/2026",
                        "contractDate": "2026-12-01T00:00:00Z",
                        "counterparty": ["c1"],
                        "__createdAt": "2026-12-01T00:00:00Z",
                        "__updatedAt": "2026-12-02T00:00:00Z",
                    },
                ],
            )

        client = _client(handler)
        statuses = await client.fetch_contract_statuses("outgoing_contract")
        contracts = await client.fetch_contracts(
            "outgoing_contract",
            "outgoing_contract",
            statuses,
        )
        await client.aclose()
        assert statuses == {5: "Подписан"}
        assert contracts[0].deal_ids == ("d1", "d2")
        assert contracts[0].status_name == "Подписан"
        assert contracts[0].amount_cents == 100000
        assert contracts[0].number == "123/2026"
        assert contracts[0].kind == "outgoing_contract"

    async def test_offers(self):
        def handler(request: httpx.Request) -> httpx.Response:
            return _response(
                [
                    {
                        "__id": "o1",
                        "__name": "КП 1",
                        "deal": ["d1"],
                        "__status": {"order": 0, "status": 3},
                        "subject": "Предмет",
                        "__createdAt": "2026-12-01T00:00:00Z",
                        "__updatedAt": "2026-12-01T00:00:00Z",
                    },
                ],
            )

        client = _client(handler)
        offers = await client.fetch_offers({3: "Отправлено"})
        await client.aclose()
        assert offers[0].offer_id == "o1"
        assert offers[0].deal_ids == ("d1",)
        assert offers[0].status_name == "Отправлено"

    async def test_offer_fields_have_no_absent_project(self):
        """В запросе КП нет поля ``project``: его отсутствие обнуляет выборку ELMA."""
        captured: list[dict[str, Any]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            captured.append(json.loads(request.content))
            return _response([])

        client = _client(handler)
        await client.fetch_offers({})
        await client.aclose()

        fields = captured[0]["fields"]
        assert "project" not in fields
        assert fields["deal"] is True
        assert fields["__name"] is True

    async def test_incoming_contract_does_not_request_absent_amount(self):
        """Входящие договоры не запрашивают ``contractAmount`` — ELMA отдаёт 0 записей."""
        captured: list[dict[str, Any]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            captured.append(json.loads(request.content))
            return _response([])

        client = _client(handler)
        await client.fetch_contracts("incoming_contract", "incoming_contract", {})
        await client.aclose()

        fields = captured[0]["fields"]
        assert "contractAmount" not in fields
        assert fields["deal"] is True
        assert fields["project"] is True
        assert fields["contractDate"] is True

    async def test_outgoing_contract_requests_amount(self):
        """Исходящие договоры по-прежнему запрашивают ``contractAmount``."""
        captured: list[dict[str, Any]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            captured.append(json.loads(request.content))
            return _response([])

        client = _client(handler)
        await client.fetch_contracts("outgoing_contract", "outgoing_contract", {})
        await client.aclose()

        assert captured[0]["fields"]["contractAmount"] is True


class TestPaginationAndErrors:
    """Пагинация ``from`` и ошибки без утечки токена."""

    async def test_pagination(self):
        pages: list[dict[str, Any]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            payload = json.loads(request.content)
            pages.append(payload)
            if payload["from"] == 0:
                return _response(
                    [{"__id": f"u{i}", "__name": f"U{i}"} for i in range(5000)],
                    total=5001,
                )
            return _response([{"__id": "u5000", "__name": "U5000"}], total=5001)

        client = _client(handler)
        users = await client.fetch_users()
        await client.aclose()
        assert len(users) == 5001
        assert [page["from"] for page in pages] == [0, 5000]
        assert pages[0]["size"] == 10000

    async def test_http_error_retries_then_raises(self):
        calls = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            return httpx.Response(503, text="unavailable")

        client = _client(handler)
        with pytest.raises(ElmaApiError) as error:
            await client.fetch_users()
        await client.aclose()
        assert calls == 2
        assert "secret" not in str(error.value)

    async def test_non_retryable_401(self):
        calls = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            return httpx.Response(401, text="unauthorized")

        client = _client(handler)
        with pytest.raises(ElmaApiError):
            await client.fetch_users()
        await client.aclose()
        assert calls == 1


class TestDeletedRecords:
    """Удалённые записи (``__deletedAt``) не попадают в отчёт."""

    async def test_deals_payload_excludes_deleted(self):
        captured: dict[str, Any] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            captured.update(json.loads(request.content))
            return _response(
                [
                    {"__id": "d1", "__name": "Живая сделка", "status": "active"},
                    {
                        "__id": "d2",
                        "__name": ". . Удалённая сделка",
                        "status": "active",
                        "__deletedAt": "2026-11-01T10:00:00Z",
                    },
                ],
                total=2,
            )

        client = _client(handler)
        deals = await client.fetch_deals()
        await client.aclose()

        assert captured["active"] is True
        assert captured["fields"]["__deletedAt"] is True
        assert [deal.deal_id for deal in deals] == ["d1"]

    async def test_all_list_requests_ask_only_active_and_skip_deleted(self):
        """``active: true`` во всех list-запросах + клиентский отсев по ``__deletedAt``."""
        payloads: list[dict[str, Any]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            payload = json.loads(request.content)
            payloads.append(payload)
            return _response(
                [
                    {"__id": "live-1", "__name": "Живой"},
                    {
                        "__id": "deleted-1",
                        "__name": "Удалённый",
                        "__deletedAt": "2026-11-01T10:00:00Z",
                    },
                ],
                total=2,
            )

        client = _client(handler)
        deals = await client.fetch_deals()
        companies = await client.fetch_companies()
        users = await client.fetch_users()
        tasks = await client.fetch_tasks(
            "_clients._leads:_call",
            window_start=datetime(2026, 12, 7, tzinfo=timezone.utc),
            closed=True,
        )
        contracts = await client.fetch_contracts(
            "outgoing_contract",
            "outgoing_contract",
            {},
        )
        offers = await client.fetch_offers({})
        await client.aclose()

        assert len(payloads) == 6
        assert all(payload.get("active") is True for payload in payloads)
        for payload in payloads:
            if "fields" in payload:
                assert payload["fields"]["__deletedAt"] is True

        assert [item.deal_id for item in deals] == ["live-1"]
        assert [item.company_id for item in companies] == ["live-1"]
        assert [item.user_id for item in users] == ["live-1"]
        assert [item.task_id for item in tasks] == ["live-1"]
        assert [item.contract_id for item in contracts] == ["live-1"]
        assert [item.offer_id for item in offers] == ["live-1"]


class TestClosedReportClient:
    """Закрытый отчёт: закрытые сделки, задачи, доп. соглашения, элемент состояния."""

    async def test_closed_deals_filter_by_status_and_date(self):
        captured: list[tuple[str, dict[str, Any]]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            captured.append((str(request.url), json.loads(request.content)))
            return _response(
                [
                    {
                        "__id": "d1",
                        "__name": "Закрытая",
                        "status": [{"code": "closed_success", "name": "Закрыта успешно"}],
                        "__status": {"order": 0, "status": 6},
                        "_owner": ["u1"],
                        "dealAmount": {"cents": 100000, "currency": "RUB"},
                        "__statusChangedAt": "2026-11-20T10:00:00Z",
                        "projectBudget": ["f1", "f2"],
                    },
                    {
                        "__id": "d2",
                        "__name": "Открытая",
                        "status": [{"code": "active", "name": "Активна"}],
                        "__status": {"order": 0, "status": 11},
                    },
                ],
            )

        client = _client(handler)
        deals = await client.fetch_closed_deals(
            "2026-01-01T00:00:00Z",
            "2027-01-01T00:00:00Z",
        )
        await client.aclose()

        url, payload = captured[0]
        assert url == "https://elma.test/pub/v1/app/_clients/_leads/list"
        assert payload["filter"] == {
            "tf": {
                "status": "closed_success",
                "__statusChangedAt": {
                    "min": "2026-01-01T00:00:00Z",
                    "max": "2027-01-01T00:00:00Z",
                },
            },
        }
        assert [deal.deal_id for deal in deals] == ["d1"]
        assert deals[0].status_changed_at is not None
        assert deals[0].project_budget_ids == ("f1", "f2")

    async def test_closed_tasks_request(self):
        captured: list[dict[str, Any]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            captured.append(json.loads(request.content))
            return _response(
                [
                    {
                        "__id": "t1",
                        "__name": "Согласовать бюджет",
                        "state": "closed",
                        "__item": {"id": "d1", "code": "_leads", "namespace": "_clients"},
                        "templateNsAndCode": "_clients._leads:approve_budget",
                        "template": "Согласовать бюджет",
                        "performers": ["u1", "u2"],
                        "__updatedAt": "2026-11-20T10:00:00Z",
                    },
                ],
            )

        client = _client(handler)
        tasks = await client.fetch_closed_tasks("_clients._leads:approve_budget")
        await client.aclose()
        payload = captured[0]
        assert payload["closed"] is True
        assert payload["filter"]["tf"] == {
            "state": "closed",
            "templateNsAndCode": "_clients._leads:approve_budget",
        }
        assert tasks[0].deal_id == "d1"
        assert tasks[0].performer_ids == ("u1", "u2")
        assert tasks[0].template_title == "Согласовать бюджет"
        assert tasks[0].state == "closed"

    async def test_addendums_mapped_with_contracts(self):
        def handler(request: httpx.Request) -> httpx.Response:
            assert "/contract_management/additional_agreements/list" in str(request.url)
            return _response(
                [
                    {
                        "__id": "a1",
                        "__name": "Доп. соглашение",
                        "incomingContract": ["c1"],
                        "outgoingContract": [],
                        "__status": {"order": 0, "status": 2},
                        "additionalAgreementNumber": "№1",
                        "additionalAgreementDate": "2026-11-10T00:00:00Z",
                    },
                ],
            )

        client = _client(handler)
        addendums = await client.fetch_addendums({2: "Подписан"})
        await client.aclose()
        assert addendums[0].addendum_id == "a1"
        assert addendums[0].status_name == "Подписан"
        assert addendums[0].number == "№1"
        assert addendums[0].contract_ids == ("c1",)

    async def test_state_element_creates_then_updates(self):
        calls: list[tuple[str, dict[str, Any]]] = []
        state = {"exists": False}

        def handler(request: httpx.Request) -> httpx.Response:
            payload = json.loads(request.content) if request.content else {}
            calls.append((str(request.url), payload))
            if str(request.url).endswith("/list"):
                items = (
                    [{"__id": "e1", "__externalId": "closed_deals_report_state"}]
                    if state["exists"]
                    else []
                )
                return _response(items)
            if str(request.url).endswith("/create"):
                state["exists"] = True
                return httpx.Response(200, json={"success": True, "item": {"__id": "e1"}})
            return httpx.Response(200, json={"success": True, "item": {"__id": "e1"}})

        client = _client(handler)
        first = await client.ensure_state_element(
            "system_repositories",
            "closed_deals_report",
            "closed_deals_report_state",
            {"state": "forming"},
        )
        second = await client.ensure_state_element(
            "system_repositories",
            "closed_deals_report_state",
            "closed_deals_report_state",
            {"state": "ready"},
        )
        await client.aclose()

        assert first == "e1"
        assert second == "e1"
        create_call = next(c for c in calls if c[0].endswith("/create"))
        assert create_call[1]["context"]["__externalId"] == "closed_deals_report_state"
        update_calls = [c for c in calls if "/e1/update" in c[0]]
        assert update_calls and update_calls[0][1]["context"]["state"] == "ready"

    async def test_download_file_without_auth_header(self):
        def handler(request: httpx.Request) -> httpx.Response:
            assert "Authorization" not in request.headers
            return httpx.Response(200, content=b"xlsx-bytes")

        from app.infrastructure.external.elma_budget_client import ElmaBudgetFileClient

        transport = httpx.MockTransport(handler)
        http_client = httpx.AsyncClient(transport=transport)
        budget = ElmaBudgetFileClient(_settings(), client=http_client)
        payload = await budget.download_file("https://files.example/budget.xlsx")
        await budget.aclose()
        assert payload == b"xlsx-bytes"
