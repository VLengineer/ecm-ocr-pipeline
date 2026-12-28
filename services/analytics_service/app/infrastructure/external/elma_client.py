"""Адаптер ELMA365 для analytics_service (порт ``ElmaAnalyticsPort``).

Особенности API, проверенные на контуре:

* ``list``-запросы — POST JSON, ответ ``{"result": {"result": [...], "total": N}}``
  (поддерживаются также ``result``-массив и голый массив).
* Пагинация ``from``/``size``; ``size`` до 10000, здесь 5000 для сделок/задач/
  договоров и 10000 для пользователей.
* ``filter.tf.__status`` — массив чисел; ``filter.tf.status`` — массив кодов
  перечисления; ``filter.tf.templateNsAndCode`` — ОДНА строка (массив не
  поддерживается); ``closed:false`` возвращает и ``cancel``, поэтому открытые
  задачи всегда фильтруются ``filter.tf.state="in_progress"``.
* **Удалённые записи**: без ``active:true`` ELMA возвращает элементы с
  заполненным ``__deletedAt``. Все list-запросы передают ``active:true``
  и дополнительно отсеивают такие элементы на клиенте.
* Денежные поля — ``{"cents": N, "currency": "RUB"}``.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from typing import Any

import httpx

from app.core.config import Settings
from app.core.utils import sanitize_url
from app.domain.constants import DEAL_STATUS_NAMES
from app.domain.errors import ElmaApiError, ElmaResponseError
from app.domain.models.analytics import (
    Addendum,
    Company,
    Contract,
    CrmTask,
    Deal,
    Offer,
    PlanElement,
    ProcessInstance,
    Project,
    ProjectDocument,
    ProjectPlan,
    ProjectTask,
    User,
)
from app.domain.services.money import parse_money_cents
from app.domain.services.timestamps import parse_elma_datetime

logger = logging.getLogger(__name__)

#: Статусы, считающиеся повторяемыми (сеть, таймаут, 429, 5xx).
RETRYABLE_STATUS_CODES: frozenset[int] = frozenset({408, 425, 429, 500, 502, 503, 504})

#: Максимум страниц одного обхода — защита от вечного цикла.
MAX_PAGES = 200

#: Размер страницы для сделок/задач/договоров/компаний.
PAGE_SIZE = 5000

#: Размер страницы для пользователей (контракт: 10000).
USERS_PAGE_SIZE = 10000

#: Пути приложений ELMA.
LEADS_APP = ("_clients", "_leads")
COMPANIES_APP = ("_clients", "_companies")
OUTGOING_CONTRACT_APP = "outgoing_contract"
INCOMING_CONTRACT_APP = "incoming_contract"
COMMERCIAL_OFFER_APP = "commercial_offer"
CONTRACT_MANAGEMENT_NAMESPACE = "contract_management"

#: Поля сделок (контракт).
DEAL_FIELDS: tuple[str, ...] = (
    "__id",
    "__name",
    "status",
    "__status",
    "_owner",
    "_companies",
    "dealAmount",
    "priority",
    "description",
    "dealStartDate",
    "_lastActivity",
    "__createdAt",
    "__updatedAt",
    "__statusComment",
    "_opportunity",
    "__tasks",
    "__deletedAt",
)

#: Поля компаний (контракт).
COMPANY_FIELDS: tuple[str, ...] = (
    "__id",
    "__name",
    "_inn",
    "_legalName",
    "subjectLegalForm",
    "fullNameIndividualEntity",
    "shortName",
    "__deletedAt",
)

#: Поля пользователей (контракт).
USER_FIELDS: tuple[str, ...] = ("__id", "__name", "email", "__deletedAt")

#: Поля договоров (контракт). ``contractAmount`` запрашивается только у
#: исходящих договоров: у приложения ``incoming_contract`` этого поля нет,
#: и ELMA на его запрос молча отдаёт пустую выборку.
CONTRACT_FIELDS: tuple[str, ...] = (
    "__name",
    "deal",
    "project",
    "genericDocuments",
    "additionalAgreements",
    "__status",
    "__statusChangedAt",
    "contractNumber",
    "contractDate",
    "counterparty",
    "url",
    "__createdAt",
    "__updatedAt",
    "__deletedAt",
)

#: Доп. поле только для исходящих договоров.
OUTGOING_CONTRACT_ONLY_FIELDS: tuple[str, ...] = ("contractAmount",)


def _contract_fields(app_code: str) -> tuple[str, ...]:
    """Поля запроса договоров: ``contractAmount`` есть только у исходящих."""
    if app_code == OUTGOING_CONTRACT_APP:
        return (*CONTRACT_FIELDS, *OUTGOING_CONTRACT_ONLY_FIELDS)
    return CONTRACT_FIELDS

#: Поля коммерческих предложений (контракт). Поля ``project`` у
#: ``commercial_offer`` нет: ELMA на него возвращает ``total: 0``.
OFFER_FIELDS: tuple[str, ...] = (
    "__name",
    "deal",
    "__status",
    "subject",
    "url",
    "__createdAt",
    "__updatedAt",
    "__deletedAt",
)

#: Шаблоны задач CRM (контракт). Извлекаются из ``templateNsAndCode``.
TASK_TEMPLATES: tuple[str, ...] = (
    "_clients._leads:_call",
    "_clients._leads:_letter",
    "_clients._leads:_meeting",
    "_clients._leads:_webinar",
    "_clients._leads:_crm_task_quest",
)

#: Перечисление status сделки — охват active/deferred.
DEAL_SCOPE_STATUSES: tuple[str, ...] = ("active", "deferred")

#: Статус сделки «закрыта успешно» (охват отчёта закрытых сделок).
CLOSED_SUCCESS_STATUS: str = "closed_success"

#: Доп. соглашения (привязка к сделке через договор).
ADDENDUM_APP = "additional_agreements"

#: Шаблоны задач отчёта закрытых сделок: CRM-задачи, согласование бюджета и
#: системные задачи-поручения. Проверено на dev и prod: других шаблонов,
#: привязанных к сделкам, в закрытых успешно задачах нет (кроме проектных,
#: которые к сделке напрямую не относятся через __item.code=_leads — они тоже
#: попадают под _leads и учитываются как задачи сделки, см. контракт).
CLOSED_TASK_TEMPLATES: tuple[str, ...] = (
    "_clients._leads:_call",
    "_clients._leads:_letter",
    "_clients._leads:_meeting",
    "_clients._leads:_webinar",
    "_clients._leads:_crm_task_quest",
    "_clients._leads:approve_budget",
    "system:task",
)

#: Поля сделки отчёта закрытых сделок.
CLOSED_DEAL_FIELDS: tuple[str, ...] = (
    "__id",
    "__name",
    "status",
    "__status",
    "_owner",
    "_companies",
    "dealAmount",
    "priority",
    "description",
    "dealStartDate",
    "_lastActivity",
    "__createdAt",
    "__updatedAt",
    "__statusChangedAt",
    "dealCloseDate",
    "projectBudget",
    "commercialOffers",
    "__tasks",
    "__deletedAt",
)

#: Поля задач отчёта закрытых сделок.
CLOSED_TASK_FIELDS: tuple[str, ...] = (
    "__id",
    "__name",
    "state",
    "performers",
    "__item",
    "template",
    "templateNsAndCode",
    "description",
    "dueDate",
    "__createdAt",
    "__updatedAt",
    "__deletedAt",
)

#: Поля доп. соглашений.
ADDENDUM_FIELDS: tuple[str, ...] = (
    "__name",
    "incomingContract",
    "outgoingContract",
    "project",
    "genericDocument",
    "__status",
    "__statusChangedAt",
    "additionalAgreementNumber",
    "additionalAgreementDate",
    "url",
    "__createdAt",
    "__updatedAt",
    "__deletedAt",
)

# ── Отчёт по проектам ──

#: Раздел проектов в ELMA.
PROJECT_NAMESPACE = "_project_management"
PROJECT_APP = "_project"
PROJECT_PLAN_APP = "_project_plan"
PROJECT_PLAN_ELEMENT_APP = "_project_plan_element"
PROJECT_TASK_APP = "_project_task"
ACTIVITIES_NAMESPACE = "_system_catalogs"
ACTIVITIES_APP = "company_activities"
GENERIC_DOCUMENT_APP = "generic_document"
LETTERS_NAMESPACE = "chancellery"
INCOMING_LETTER_APP = "incoming_correspondence"
OUTGOING_LETTER_APP = "outgoing_correspondence"

#: Поля проекта (контракт).
PROJECT_FIELDS: tuple[str, ...] = (
    "__id",
    "__name",
    "__status",
    "_current_stage",
    "_project_manager",
    "companyActivities",
    "counterparty",
    "_project_template",
    "deal",
    "_start_date",
    "_end_date",
    "completionPercentage",
    "shortProjectName",
    "__createdAt",
    "__updatedAt",
    "__deletedAt",
    "_current_plan",
    "_archived_plans",
    "_drafts",
    "genericDocuments",
    "incomingContracts",
    "outgoingContracts",
    "projectBudget",
    "technologicalConnectionApplication",
    "projectName1c",
)

#: Поля плана проекта (контракт).
PROJECT_PLAN_FIELDS: tuple[str, ...] = (
    "__id",
    "__name",
    "__status",
    "_project",
    "project",
    "__createdAt",
    "__updatedAt",
    "__deletedAt",
)

#: Поля элемента плана (контракт).
#:
#: ВАЖНО: полей ``_start_date_fact``/``_end_date_fact`` у элементов плана не
#: существует — их запрос обнуляет выборку (проверено на контуре).
PROJECT_PLAN_ELEMENT_FIELDS: tuple[str, ...] = (
    "__id",
    "__name",
    "_element_type",
    "_progress",
    "_start_date",
    "_end_date",
    "_start_date_estimated",
    "_end_date_estimated",
    "_project_plan",
    "_project_task",
    "_responsible",
    "_parent",
    "_duration",
    "_constraint_type",
    "_unscheduled",
    "__createdAt",
    "__updatedAt",
    "__deletedAt",
)

#: Поля проектной задачи (контракт).
PROJECT_TASK_FIELDS: tuple[str, ...] = (
    "__id",
    "__name",
    "__status",
    "_project",
    "_project_ref",
    "_start_date",
    "_end_date",
    "_start_date_fact",
    "_end_date_fact",
    "_progress",
    "_responsible",
    "_parent_task",
    "_subtasks",
    "_type",
    "__createdAt",
    "__updatedAt",
    "__deletedAt",
)

#: Поля экземпляра процесса (контракт).
PROCESS_INSTANCE_FIELDS: tuple[str, ...] = (
    "__id",
    "__name",
    "__state",
    "__createdAt",
    "__updatedAt",
    "__tasks",
    "__branches",
    "__flowHistory",
    "project",
    "_project",
    "__parent",
    "__deletedAt",
)

#: Поля общих документов (контракт).
GENERIC_DOCUMENT_FIELDS: tuple[str, ...] = (
    "__id",
    "__name",
    "shortTitle",
    "project",
    "deal",
    "incomingContract",
    "outgoingContract",
    "incomingCorrespondence",
    "outgoingCorrespondence",
    "__file",
    "__status",
    "__createdAt",
    "__deletedAt",
    "url",
)

#: Общие поля писем канцелярии (контракт).
LETTER_FIELDS: tuple[str, ...] = (
    "__id",
    "__name",
    "subject",
    "deal",
    "project",
    "relatedDocumentsTable",
    "__status",
    "__createdAt",
    "__deletedAt",
    "url",
)

#: Доп. поля входящего письма: обратных ссылок на входящие и
#: ``genericDocument`` у приложения нет — ELMA на них отдаёт ``total: 0``.
INCOMING_LETTER_ONLY_FIELDS: tuple[str, ...] = ("outgoingCorrespondence",)

#: Доп. поля исходящего письма: обратной ссылки на исходящие нет.
OUTGOING_LETTER_ONLY_FIELDS: tuple[str, ...] = (
    "incomingCorrespondence",
    "genericDocument",
)


def _letter_fields(app_code: str) -> tuple[str, ...]:
    """Поля запроса писем по приложению (лишнее поле обнуляет выборку)."""
    if app_code == INCOMING_LETTER_APP:
        return (*LETTER_FIELDS, *INCOMING_LETTER_ONLY_FIELDS)
    return (*LETTER_FIELDS, *OUTGOING_LETTER_ONLY_FIELDS)

#: Размер страницы для процессов ``bytemplate``.
PROCESS_PAGE_SIZE = 1000

#: Предел вложенной истории процесса (``__flowHistory.flow``).
PROCESS_HISTORY_TAIL = 15


class ElmaAnalyticsClient:
    """HTTP-клиент ELMA365 с пагинацией, таймаутом и ретраями."""

    def __init__(
        self,
        settings: Settings,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._base_url = settings.elma_api_base
        self._token = settings.elma_token
        self._max_retries = settings.elma_max_retries
        self._retry_base_delay = settings.elma_retry_base_delay_sec
        self._retry_max_delay = settings.elma_retry_max_delay_sec
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(
            timeout=httpx.Timeout(settings.elma_request_timeout_sec),
            follow_redirects=False,
        )

    async def aclose(self) -> None:
        """Закрывает собственный HTTP-клиент."""
        if self._owns_client and not self._client.is_closed:
            await self._client.aclose()

    # ──────────────────────────────────────────────
    # Порт: сделки
    # ──────────────────────────────────────────────

    async def fetch_deals(self) -> Sequence[Deal]:
        """Сделки охвата: ``filter.tf.status = ["active","deferred"]``."""
        raw_items = await self._fetch_all(
            f"/app/{LEADS_APP[0]}/{LEADS_APP[1]}/list",
            size=PAGE_SIZE,
            fields=DEAL_FIELDS,
            extra={
                "filter": {"tf": {"status": list(DEAL_SCOPE_STATUSES)}},
                "sortExpressions": [
                    {"ascending": True, "field": "__createdAt"},
                ],
            },
        )
        ui_base = self._ui_base_url()
        return [_to_deal(item, ui_base=ui_base) for item in raw_items if _extract_id(item)]

    def _ui_base_url(self) -> str:
        """Базовый URL UI ELMA365 (без ``/pub/v1``) для ссылок на сделки."""
        base = self._base_url
        return base[: -len("/pub/v1")] if base.endswith("/pub/v1") else base

    async def fetch_lead_statuses(self) -> dict[int, str]:
        """Статусы сделок ``settings/status``: id → name."""
        return await self._fetch_statuses(f"/app/{LEADS_APP[0]}/{LEADS_APP[1]}")

    # ──────────────────────────────────────────────
    # Порт: справочники
    # ──────────────────────────────────────────────

    async def fetch_companies(self) -> Sequence[Company]:
        """Компании ``_clients/_companies``."""
        raw_items = await self._fetch_all(
            f"/app/{COMPANIES_APP[0]}/{COMPANIES_APP[1]}/list",
            size=PAGE_SIZE,
            fields=COMPANY_FIELDS,
        )
        return [_to_company(item) for item in raw_items if _extract_id(item)]

    async def fetch_users(self) -> Sequence[User]:
        """Пользователи ELMA365."""
        raw_items = await self._fetch_all(
            "/user/list",
            size=USERS_PAGE_SIZE,
            fields=USER_FIELDS,
        )
        return [_to_user(item) for item in raw_items if _extract_id(item)]

    # ──────────────────────────────────────────────
    # Порт: задачи
    # ──────────────────────────────────────────────

    async def fetch_tasks(
        self,
        template_ns_and_code: str,
        *,
        window_start: datetime,
        window_end: datetime | None = None,
        closed: bool,
    ) -> Sequence[CrmTask]:
        """Задачи одного шаблона CRM.

        closed=True — ``closed:true``, ``window_start <= filter.tf.__updatedAt <
        window_end`` (без ``window_end`` — без верхней границы), ``state`` —
        любое из closed|in_progress|cancel (сервис помечает state).
        closed=False — ``closed:false``, ``filter.tf.state="in_progress"``.
        """
        predicates: dict[str, Any] = {
            "templateNsAndCode": template_ns_and_code,
        }
        if closed:
            predicates["__updatedAt"] = {
                "min": _elma_utc(window_start),
                "max": _elma_utc(window_end) if window_end is not None else None,
            }
        else:
            predicates["state"] = "in_progress"

        raw_items = await self._fetch_all(
            "/tasks/list",
            size=PAGE_SIZE,
            closed=closed,
            extra={
                "filter": {"tf": predicates},
                "sortExpressions": [
                    {"ascending": True, "field": "__updatedAt"},
                ],
            },
        )
        return [_to_task(item) for item in raw_items if _extract_id(item)]

    # ──────────────────────────────────────────────
    # Порт: договоры и КП
    # ──────────────────────────────────────────────

    async def fetch_contracts(
        self,
        app_code: str,
        kind: str,
        statuses: Mapping[int, str],
    ) -> Sequence[Contract]:
        """Договоры приложения ``contract_management/<app_code>``."""
        raw_items = await self._fetch_all(
            f"/app/{CONTRACT_MANAGEMENT_NAMESPACE}/{app_code}/list",
            size=PAGE_SIZE,
            fields=_contract_fields(app_code),
        )
        return [
            _to_contract(item, kind=kind, statuses=statuses)
            for item in raw_items
            if _extract_id(item)
        ]

    async def fetch_offers(self, statuses: Mapping[int, str]) -> Sequence[Offer]:
        """Коммерческие предложения."""
        raw_items = await self._fetch_all(
            f"/app/{CONTRACT_MANAGEMENT_NAMESPACE}/{COMMERCIAL_OFFER_APP}/list",
            size=PAGE_SIZE,
            fields=OFFER_FIELDS,
        )
        return [
            _to_offer(item, statuses=statuses)
            for item in raw_items
            if _extract_id(item)
        ]

    async def fetch_contract_statuses(self, app_code: str) -> dict[int, str]:
        """Статусы приложения ``contract_management/<app_code>``."""
        return await self._fetch_statuses(
            f"/app/{CONTRACT_MANAGEMENT_NAMESPACE}/{app_code}",
        )

    # ──────────────────────────────────────────────
    # Закрытый отчёт: сделки, задачи, доп. соглашения, элемент состояния
    # ──────────────────────────────────────────────

    async def fetch_closed_deals(self, period_start_iso: str, period_end_iso: str) -> Sequence[Deal]:
        """Успешно закрытые сделки за период по дате смены статуса.

        Args:
            period_start_iso: начало периода (UTC, ``YYYY-MM-DDTHH:MM:SSZ``).
            period_end_iso: конец периода (UTC, исключительно).
        """
        raw_items = await self._fetch_all(
            f"/app/{LEADS_APP[0]}/{LEADS_APP[1]}/list",
            size=PAGE_SIZE,
            fields=CLOSED_DEAL_FIELDS,
            extra={
                "filter": {
                    "tf": {
                        "status": CLOSED_SUCCESS_STATUS,
                        "__statusChangedAt": {
                            "min": period_start_iso,
                            "max": period_end_iso,
                        },
                    },
                },
                "sortExpressions": [
                    {"ascending": True, "field": "__statusChangedAt"},
                ],
            },
        )
        ui_base = self._ui_base_url()
        deals = [
            _to_deal(item, ui_base=ui_base)
            for item in raw_items
            if _extract_id(item)
        ]
        return [deal for deal in deals if deal.status_code == CLOSED_SUCCESS_STATUS]

    async def fetch_closed_tasks(self, template_ns_and_code: str) -> Sequence[CrmTask]:
        """Завершённые задачи одного шаблона (все сделки, фильтр по сделкам — в use case)."""
        raw_items = await self._fetch_all(
            "/tasks/list",
            size=PAGE_SIZE,
            closed=True,
            fields=CLOSED_TASK_FIELDS,
            extra={
                "filter": {
                    "tf": {
                        "state": "closed",
                        "templateNsAndCode": template_ns_and_code,
                    },
                },
            },
        )
        return [_to_task(item) for item in raw_items if _extract_id(item)]

    async def fetch_addendums(self, statuses: Mapping[int, str]) -> Sequence[Addendum]:
        """Доп. соглашения ``contract_management/additional_agreements``."""
        raw_items = await self._fetch_all(
            f"/app/{CONTRACT_MANAGEMENT_NAMESPACE}/{ADDENDUM_APP}/list",
            size=PAGE_SIZE,
            fields=ADDENDUM_FIELDS,
        )
        return [
            _to_addendum(item, statuses=statuses)
            for item in raw_items
            if _extract_id(item)
        ]

    async def fetch_state_element(self, namespace: str, app_code: str, external_id: str) -> Mapping[str, Any] | None:
        """Единственный элемент состояния в системном приложении (или None)."""
        raw_items = await self._fetch_all(
            f"/app/{namespace}/{app_code}/list",
            size=10,
            active=True,
            fields={"__id": True, "__externalId": True, "state": True, "period_from": True,
                    "period_to": True, "run_id": True, "error": True, "ai_status": True},
            extra={"filter": {"tf": {"__externalId": external_id}}},
        )
        for item in raw_items:
            if item.get("__externalId") == external_id:
                return item
        return None

    async def ensure_state_element(self, namespace: str, app_code: str, external_id: str, context: Mapping[str, Any]) -> str:
        """Создаёт или обновляет элемент состояния; возвращает его id.

        Raises:
            ElmaApiError: запись не удалась (сервис ловит и продолжает работу).
        """
        existing = await self.fetch_state_element(namespace, app_code, external_id)
        if existing is not None:
            element_id = str(existing.get("__id") or "")
            await self._request_json(
                "POST",
                f"{self._base_url}/app/{namespace}/{app_code}/{element_id}/update",
                {"context": dict(context)},
            )
            return element_id
        data = await self._request_json(
            "POST",
            f"{self._base_url}/app/{namespace}/{app_code}/create",
            {"context": {"__externalId": external_id, "__name": "Состояние отчёта по закрытым сделкам", **dict(context)}},
        )
        item = data.get("item") if isinstance(data, dict) else None
        if not isinstance(item, Mapping):
            raise ElmaResponseError("ELMA не вернула элемент состояния после create")
        return str(item.get("__id") or "")

    async def fetch_file_meta(self, file_id: str) -> Mapping[str, Any] | None:
        """Метаданные файла ``GET /disk/file/{id}``."""
        data = await self._request_json("GET", f"{self._base_url}/disk/file/{file_id}")
        file_meta = data.get("file") if isinstance(data, dict) else None
        return file_meta if isinstance(file_meta, Mapping) else None

    async def fetch_file_link(self, file_id: str) -> str:
        """Presigned-ссылка на скачивание ``GET /disk/file/{id}/get-link``."""
        data = await self._request_json("GET", f"{self._base_url}/disk/file/{file_id}/get-link")
        link = data.get("Link") if isinstance(data, dict) else None
        if not isinstance(link, str) or not link:
            raise ElmaResponseError(f"ELMA не вернула ссылку на файл {file_id}")
        return link

    async def download_file(self, url: str) -> bytes:
        """Скачивает файл по presigned-ссылке (без заголовка Authorization).

        Raises:
            ElmaApiError: сеть, таймаут или не-2xx ответ.
        """
        try:
            response = await self._client.get(url)
        except httpx.HTTPError as error:
            raise ElmaApiError(
                f"скачивание файла не удалось ({sanitize_url(url)}): {error}",
            ) from error
        if not response.is_success:
            raise ElmaApiError(
                f"файл вернул HTTP {response.status_code}",
                status_code=response.status_code,
            )
        return response.content

    # ──────────────────────────────────────────────
    # Отчёт по проектам: проекты, планы, задачи, процессы, документы
    # ──────────────────────────────────────────────

    async def fetch_projects(self) -> Sequence[Project]:
        """Проекты ``_project_management/_project`` (``active:true``)."""
        raw_items = await self._fetch_all(
            f"/app/{PROJECT_NAMESPACE}/{PROJECT_APP}/list",
            size=PAGE_SIZE,
            fields=PROJECT_FIELDS,
            extra={
                "sortExpressions": [
                    {"ascending": True, "field": "__createdAt"},
                ],
            },
        )
        ui_base = self._ui_base_url()
        return [
            _to_project(item, ui_base=ui_base)
            for item in raw_items
            if _extract_id(item)
        ]

    async def fetch_project_plans(self) -> Sequence[ProjectPlan]:
        """Планы проектов ``_project_management/_project_plan``."""
        raw_items = await self._fetch_all(
            f"/app/{PROJECT_NAMESPACE}/{PROJECT_PLAN_APP}/list",
            size=PAGE_SIZE,
            fields=PROJECT_PLAN_FIELDS,
        )
        return [
            _to_project_plan(item)
            for item in raw_items
            if _extract_id(item)
        ]

    async def fetch_plan_elements(self) -> Sequence[PlanElement]:
        """Элементы планов ``_project_management/_project_plan_element``.

        Поля ``_start_date_fact``/``_end_date_fact`` НЕ запрашиваются:
        у элементов плана их нет, запрос обнуляет выборку.
        """
        raw_items = await self._fetch_all(
            f"/app/{PROJECT_NAMESPACE}/{PROJECT_PLAN_ELEMENT_APP}/list",
            size=PAGE_SIZE,
            fields=PROJECT_PLAN_ELEMENT_FIELDS,
        )
        return [
            _to_plan_element(item)
            for item in raw_items
            if _extract_id(item)
        ]

    async def fetch_project_tasks(self) -> Sequence[ProjectTask]:
        """Проектные задачи ``_project_management/_project_task``."""
        raw_items = await self._fetch_all(
            f"/app/{PROJECT_NAMESPACE}/{PROJECT_TASK_APP}/list",
            size=PAGE_SIZE,
            fields=PROJECT_TASK_FIELDS,
        )
        return [
            _to_project_task(item)
            for item in raw_items
            if _extract_id(item)
        ]

    async def fetch_activities(self) -> Mapping[str, str]:
        """Виды деятельности ``_system_catalogs/company_activities``: id → name."""
        raw_items = await self._fetch_all(
            f"/app/{ACTIVITIES_NAMESPACE}/{ACTIVITIES_APP}/list",
            size=PAGE_SIZE,
            fields=("__id", "__name", "__deletedAt"),
        )
        activities: dict[str, str] = {}
        for item in raw_items:
            activity_id = _extract_id(item)
            if activity_id is None:
                continue
            activities[activity_id] = str(item.get("__name") or activity_id)
        return activities

    async def fetch_process_instances(
        self,
        namespace: str,
        code: str,
    ) -> Sequence[ProcessInstance]:
        """Экземпляры процесса по шаблону (``bytemplate``).

        Возвращаются все состояния (включая ``done``/``cancel``): активные
        выбирает домен. ``kind`` экземпляра — ``code`` шаблона.
        """
        # Внимание (проверено на живом ELMA 2026-12-17): у экземпляров процесса
        # поле ``fields`` ломает выборку — ``__flowHistory`` и ``project``
        # (у заявки) / ``_project`` (у процесса ТП) не существуют как
        # запрашиваемые поля и ELMA молча отдаёт total=0. Поэтому список
        # экземпляров запрашивается целиком, без ``fields``.
        raw_items = await self._fetch_all(
            f"/bpm/instance/bytemplate/{namespace}/{code}/list",
            size=PROCESS_PAGE_SIZE,
            fields=None,
            active=True,
        )
        return [
            _to_process_instance(item, kind=code)
            for item in raw_items
            if _extract_id(item)
        ]

    async def fetch_generic_documents(self) -> Sequence[ProjectDocument]:
        """Общие документы ``contract_management/generic_document``."""
        raw_items = await self._fetch_all(
            f"/app/{CONTRACT_MANAGEMENT_NAMESPACE}/{GENERIC_DOCUMENT_APP}/list",
            size=PAGE_SIZE,
            fields=GENERIC_DOCUMENT_FIELDS,
        )
        return [
            _to_generic_document(item)
            for item in raw_items
            if _extract_id(item)
        ]

    async def fetch_letters(
        self,
        deal_ids: Sequence[str] | None = None,
    ) -> Sequence[ProjectDocument]:
        """Письма ``chancellery/incoming|outgoing_correspondence``.

        Если заданы ``deal_ids``, фильтрует письма привязанных сделок
        (в ELMA поле ``deal`` — массив id сделок).
        """
        deal_filter = {str(item) for item in (deal_ids or ()) if item}
        letters: list[ProjectDocument] = []
        for app_code, direction in (
            (INCOMING_LETTER_APP, "incoming"),
            (OUTGOING_LETTER_APP, "outgoing"),
        ):
            raw_items = await self._fetch_all(
                f"/app/{LETTERS_NAMESPACE}/{app_code}/list",
                size=PAGE_SIZE,
                fields=_letter_fields(app_code),
            )
            for item in raw_items:
                if _extract_id(item) is None:
                    continue
                document = _to_letter(item, direction=direction)
                if deal_filter and not (set(document.deal_ids) & deal_filter):
                    continue
                letters.append(document)
        return letters

    # ──────────────────────────────────────────────
    # Служебные запросы
    # ──────────────────────────────────────────────

    async def _fetch_statuses(self, app_path: str) -> dict[int, str]:
        """GET ``settings/status`` → id → name."""
        url = f"{self._base_url}{app_path}/settings/status"
        data = await self._request_json("GET", url)
        items = data.get("statusItems") if isinstance(data, dict) else None
        if not isinstance(items, list):
            return {}
        statuses: dict[int, str] = {}
        for item in items:
            if not isinstance(item, Mapping):
                continue
            raw_id = item.get("id")
            name = item.get("name")
            if isinstance(raw_id, int):
                statuses[raw_id] = str(name or raw_id)
            elif isinstance(raw_id, str) and raw_id.isdigit():
                statuses[int(raw_id)] = str(name or raw_id)
        return statuses

    async def _fetch_all(
        self,
        path: str,
        *,
        size: int,
        fields: Sequence[str] | None = None,
        closed: bool | None = None,
        active: bool = True,
        extra: Mapping[str, Any] | None = None,
    ) -> list[Mapping[str, Any]]:
        """Постраничный обход ``list`` с дедупликацией по ``__id``.

        ``active=True`` (по умолчанию) просит ELMA не отдавать удалённые
        записи; дополнительно они отсеиваются по ``__deletedAt``.
        """
        url = f"{self._base_url}{path}"
        collected: list[Mapping[str, Any]] = []
        seen: set[str] = set()
        offset = 0

        for _ in range(MAX_PAGES):
            payload = self._build_payload(
                size=size,
                offset=offset,
                fields=fields,
                closed=closed,
                active=active,
                extra=extra,
            )
            page, total = await self._request_page(url, payload)
            fresh = _fresh_items(page, seen)
            collected.extend(fresh)
            if _is_last_page(len(page), size, total, len(collected)):
                return _without_deleted(collected)
            if not fresh:
                # ELMA отдала тот же блок: сдвигаем курсор, чтобы не зациклиться.
                logger.warning(
                    "ELMA365 вернула страницу без новых id: path=%s, offset=%s",
                    path,
                    offset,
                )
                offset += size
                continue
            offset += len(page)

        raise ElmaApiError(f"обход {path} превысил {MAX_PAGES} страниц")

    @staticmethod
    def _build_payload(
        *,
        size: int,
        offset: int,
        fields: Sequence[str] | None,
        closed: bool | None,
        active: bool,
        extra: Mapping[str, Any] | None,
    ) -> dict[str, Any]:
        """Тело запроса ``list``."""
        payload: dict[str, Any] = {
            "from": offset,
            "size": size,
            "active": active,
        }
        if fields is not None:
            payload["fields"] = {field: True for field in fields}
        if closed is not None:
            payload["closed"] = closed
        if extra:
            payload.update(dict(extra))
        return payload

    async def _request_page(
        self,
        url: str,
        payload: dict[str, Any],
    ) -> tuple[list[Mapping[str, Any]], int | None]:
        """POST ``list`` с ретраями; возвращает элементы страницы и ``total``."""
        data = await self._request_json("POST", url, payload)
        items = _extract_items(data)
        if items is None:
            raise ElmaResponseError(
                f"неизвестная структура ответа ELMA365: {_describe(data)}",
            )
        return items, _extract_total(data)

    async def _request_json(
        self,
        method: str,
        url: str,
        payload: dict[str, Any] | None = None,
    ) -> Any:
        """HTTP-запрос с ретраями на сетевых ошибках, 429 и 5xx."""
        headers = {
            "Authorization": f"Bearer {self._token}",
            "Content-Type": "application/json",
        }
        last_error: Exception | None = None
        for attempt in range(1, self._max_retries + 1):
            try:
                if method == "GET":
                    response = await self._client.get(url, headers=headers)
                else:
                    response = await self._client.post(
                        url,
                        headers=headers,
                        json=payload,
                    )
                self._raise_for_status(response, url)
                return self._parse_json(response)
            except ElmaResponseError:
                raise
            except httpx.HTTPError as error:
                last_error = error
                self._log_retry(url, attempt, error)
            except ElmaApiError as error:
                if error.status_code not in RETRYABLE_STATUS_CODES:
                    raise
                last_error = error
                self._log_retry(url, attempt, error)
            if attempt < self._max_retries:
                await self._sleep_backoff(attempt)
        raise ElmaApiError(
            f"ELMA365 {sanitize_url(url)} не ответила за {self._max_retries} попыток: "
            f"{last_error}",
        )

    @staticmethod
    def _raise_for_status(response: httpx.Response, url: str) -> None:
        """HTTP-ошибка → ElmaApiError без токена и query в тексте."""
        if response.is_success:
            return
        raise ElmaApiError(
            f"ELMA365 вернула HTTP {response.status_code} "
            f"для {sanitize_url(url)}: {response.text[:300]}",
            status_code=response.status_code,
        )

    @staticmethod
    def _parse_json(response: httpx.Response) -> Any:
        """JSON-ответ; не-JSON → ElmaResponseError."""
        try:
            return response.json()
        except ValueError as error:
            raise ElmaResponseError(f"ответ ELMA365 не является JSON: {error}") from error

    async def _sleep_backoff(self, attempt: int) -> None:
        """Экспоненциальный backoff с потолком."""
        delay = min(
            self._retry_base_delay * (2 ** (attempt - 1)),
            self._retry_max_delay,
        )
        await asyncio.sleep(delay)

    @staticmethod
    def _log_retry(url: str, attempt: int, error: Exception) -> None:
        """Логирует неудачную попытку без секретов."""
        logger.warning(
            "ELMA365 попытка %s не удалась: url=%s, error_type=%s, error=%s",
            attempt,
            sanitize_url(url),
            type(error).__name__,
            error,
        )


# ──────────────────────────────────────────────
# Мапперы сырых ответов в доменные модели
# ──────────────────────────────────────────────


def _to_deal(item: Mapping[str, Any], *, ui_base: str = "") -> Deal:
    """Сырой элемент сделки → ``Deal``."""
    raw_status = item.get("__status")
    status_id = (
        raw_status.get("status")
        if isinstance(raw_status, Mapping)
        else None
    )
    status_id_int = status_id if isinstance(status_id, int) else None
    status_code = _enum_code(item.get("status"))
    companies = _id_list(item.get("_companies"))
    owner = _first_id(item.get("_owner"))
    return Deal(
        deal_id=_extract_id(item) or "",
        name=str(item.get("__name") or ""),
        url=_deal_url(item, ui_base),
        status_code=status_code,
        status_name=DEAL_STATUS_NAMES.get(status_code, status_code),
        amount_cents=parse_money_cents(item.get("dealAmount")),
        owner_id=owner,
        priority=_enum_name(item.get("priority")) or None,
        company_ids=tuple(companies),
        description=_str_or_none(item.get("description")),
        created_at=parse_elma_datetime(item.get("__createdAt")),
        updated_at=parse_elma_datetime(item.get("__updatedAt")),
        last_activity_at=parse_elma_datetime(item.get("_lastActivity")),
        status_id=status_id_int,
        status_changed_at=parse_elma_datetime(item.get("__statusChangedAt")),
        project_budget_ids=tuple(_id_list(item.get("projectBudget"))),
    )


def _enum_code(value: Any) -> str:
    """Код значения ENUM-поля ELMA.

    Публичный Web API отдаёт ENUM как массив объектов
    ``[{"code": "active", "name": "Активна"}]``; для обратной совместимости
    и тестов принимаем также строку/объект.
    """
    first = _first_enum_entry(value)
    if isinstance(first, Mapping):
        code = first.get("code")
        if isinstance(code, str):
            return code.strip()
    if isinstance(first, str):
        return first.strip()
    return ""


def _enum_name(value: Any) -> str:
    """Человекочитаемое имя значения ENUM-поля ELMA."""
    first = _first_enum_entry(value)
    if isinstance(first, Mapping):
        name = first.get("name") or first.get("code")
        if isinstance(name, str):
            return name.strip()
    if isinstance(first, str):
        return first.strip()
    return ""


def _first_enum_entry(value: Any) -> Any:
    """Первое значение ENUM-поля: массив → первый элемент, иначе как есть."""
    if isinstance(value, list):
        return value[0] if value else None
    return value


def _deal_url(item: Mapping[str, Any], ui_base: str) -> str:
    """Ссылка на карточку сделки в UI ELMA365."""
    raw = item.get("url")
    if isinstance(raw, str) and raw:
        return raw
    deal_id = _extract_id(item)
    if not deal_id or not ui_base:
        return ""
    return (
        f"{ui_base}/_clients/_leads"
        f"(p:item/_clients/_leads/{deal_id})"
    )


def _to_company(item: Mapping[str, Any]) -> Company:
    """Сырой элемент компании → ``Company``.

    Физлицо определяется полем ``subjectLegalForm``: ELMA возвращает
    ``true``/``false`` (иногда строкой) — приводим к bool.
    """
    legal_form = _str_or_none(item.get("subjectLegalForm"))
    return Company(
        company_id=_extract_id(item) or "",
        name=str(item.get("__name") or ""),
        inn=_str_or_none(item.get("_inn")),
        legal_name=_str_or_none(item.get("_legalName")),
        legal_form=legal_form,
        full_name_individual=_str_or_none(item.get("fullNameIndividualEntity")),
        short_name=_str_or_none(item.get("shortName")),
        is_individual=_as_bool(item.get("subjectLegalForm")),
    )


def _to_user(item: Mapping[str, Any]) -> User:
    """Сырой элемент пользователя → ``User``."""
    return User(
        user_id=_extract_id(item) or "",
        name=str(item.get("__name") or item.get("email") or ""),
        email=_str_or_none(item.get("email")),
    )


def _to_task(item: Mapping[str, Any]) -> CrmTask:
    """Сырой элемент задачи → ``CrmTask``.

    Привязка к сделке — ``__item.id`` только для ``__item.code == "_leads"``
    (namespace ``_clients``). Иначе задача не относится к сделке.
    """
    deal_id = _task_deal_id(item)
    performers = _id_list(item.get("performers"))
    template_ns_and_code = _task_template(item)
    raw_template = item.get("template")
    return CrmTask(
        task_id=_extract_id(item) or "",
        name=str(item.get("__name") or ""),
        template=template_ns_and_code,
        state=str(item.get("state") or ""),
        due_date=parse_elma_datetime(item.get("dueDate")),
        performer_id=performers[0] if performers else None,
        updated_at=parse_elma_datetime(item.get("__updatedAt")),
        description=str(item.get("description") or ""),
        deal_id=deal_id,
        performer_ids=tuple(performers),
        template_title=_str_or_none(raw_template),
        created_at=parse_elma_datetime(item.get("__createdAt")),
    )


def _to_contract(
    item: Mapping[str, Any],
    *,
    kind: str,
    statuses: Mapping[int, str],
) -> Contract:
    """Сырой элемент договора → ``Contract``."""
    related_ids = _id_list(item.get("genericDocuments")) + _id_list(
        item.get("additionalAgreements"),
    )
    return Contract(
        contract_id=_extract_id(item) or "",
        name=str(item.get("__name") or ""),
        kind=kind,
        status_name=_status_name(item.get("__status"), statuses),
        amount_cents=parse_money_cents(item.get("contractAmount")),
        number=_str_or_none(item.get("contractNumber")),
        date=parse_elma_datetime(item.get("contractDate")),
        deal_ids=tuple(_id_list(item.get("deal"))),
        project_ids=tuple(_id_list(item.get("project"))),
        related_ids=tuple(dict.fromkeys(related_ids)),
        url=_str_or_none(item.get("url")),
    )


def _to_offer(
    item: Mapping[str, Any],
    *,
    statuses: Mapping[int, str],
) -> Offer:
    """Сырой элемент КП → ``Offer``."""
    return Offer(
        offer_id=_extract_id(item) or "",
        name=str(item.get("__name") or item.get("subject") or ""),
        status_name=_status_name(item.get("__status"), statuses),
        created_at=parse_elma_datetime(item.get("__createdAt")),
        deal_ids=tuple(_id_list(item.get("deal"))),
        project_ids=tuple(_id_list(item.get("project"))),
        url=_str_or_none(item.get("url")),
    )


def _to_addendum(
    item: Mapping[str, Any],
    *,
    statuses: Mapping[int, str],
) -> Addendum:
    """Сырой элемент доп. соглашения → ``Addendum``."""
    contract_ids = _id_list(item.get("incomingContract")) + _id_list(
        item.get("outgoingContract"),
    )
    related_ids = contract_ids + _id_list(item.get("genericDocument"))
    return Addendum(
        addendum_id=_extract_id(item) or "",
        name=str(item.get("__name") or ""),
        status_name=_status_name(item.get("__status"), statuses),
        number=_str_or_none(item.get("additionalAgreementNumber")),
        date=parse_elma_datetime(item.get("additionalAgreementDate")),
        contract_ids=tuple(dict.fromkeys(contract_ids)),
        project_ids=tuple(_id_list(item.get("project"))),
        related_ids=tuple(dict.fromkeys(related_ids)),
        url=_str_or_none(item.get("url")),
    )


# ──────────────────────────────────────────────
# Мапперы отчёта по проектам
# ──────────────────────────────────────────────


def _to_project(item: Mapping[str, Any], *, ui_base: str = "") -> Project:
    """Сырой элемент проекта → ``Project``."""
    raw_status = item.get("__status")
    status_code = _status_id(raw_status)
    status_name = _status_name_from_raw(raw_status) or ""
    stage_id, stage_name = _stage_fields(item.get("_current_stage"))
    activity_ids, activity_names = _activity_fields(item.get("companyActivities"))
    return Project(
        project_id=_extract_id(item) or "",
        name=str(item.get("__name") or item.get("shortProjectName") or ""),
        url=_project_url(item, ui_base),
        status_code=status_code,
        status_name=status_name,
        stage_id=stage_id,
        stage_name=stage_name,
        manager_ids=tuple(_id_list(item.get("_project_manager"))),
        activity_ids=activity_ids,
        activity_names=activity_names,
        counterparty_ids=tuple(_id_list(item.get("counterparty"))),
        created_at=parse_elma_datetime(item.get("__createdAt")),
        start_date=parse_elma_datetime(item.get("_start_date")),
        end_date=parse_elma_datetime(item.get("_end_date")),
        updated_at=parse_elma_datetime(item.get("__updatedAt")),
        current_plan_ids=tuple(_id_list(item.get("_current_plan"))),
        archived_plan_ids=tuple(_id_list(item.get("_archived_plans"))),
        draft_plan_ids=tuple(_id_list(item.get("_drafts"))),
        deal_ids=tuple(_id_list(item.get("deal"))),
        generic_document_ids=tuple(_id_list(item.get("genericDocuments"))),
        incoming_contract_ids=tuple(_id_list(item.get("incomingContracts"))),
        outgoing_contract_ids=tuple(_id_list(item.get("outgoingContracts"))),
        budget_file_ids=tuple(_id_list(item.get("projectBudget"))),
        tech_connection_application_ids=tuple(
            _id_list(item.get("technologicalConnectionApplication")),
        ),
        completion_percentage=_number_or_none(item.get("completionPercentage")),
    )


def _project_url(item: Mapping[str, Any], ui_base: str) -> str:
    """Ссылка на карточку проекта в UI ELMA365."""
    raw = item.get("url")
    if isinstance(raw, str) and raw:
        return raw
    project_id = _extract_id(item)
    if not project_id or not ui_base:
        return ""
    return (
        f"{ui_base}/{PROJECT_NAMESPACE}/{PROJECT_APP}"
        f"(p:item/{PROJECT_NAMESPACE}/{PROJECT_APP}/{project_id})"
    )


def _to_project_plan(item: Mapping[str, Any]) -> ProjectPlan:
    """Сырой элемент плана проекта → ``ProjectPlan``."""
    raw_status = item.get("__status")
    project_ids = _id_list(item.get("_project")) + _id_list(item.get("project"))
    return ProjectPlan(
        plan_id=_extract_id(item) or "",
        name=str(item.get("__name") or ""),
        project_ids=tuple(dict.fromkeys(project_ids)),
        status_code=_status_id(raw_status),
        created_at=parse_elma_datetime(item.get("__createdAt")),
        updated_at=parse_elma_datetime(item.get("__updatedAt")),
    )


def _to_plan_element(item: Mapping[str, Any]) -> PlanElement:
    """Сырой элемент плана → ``PlanElement``."""
    parent_id = _first_id(item.get("_parent"))
    return PlanElement(
        element_id=_extract_id(item) or "",
        name=str(item.get("__name") or ""),
        plan_ids=tuple(_id_list(item.get("_project_plan"))),
        element_type=_enum_text(item.get("_element_type")),
        progress=_number_or_none(item.get("_progress")),
        start_date=parse_elma_datetime(item.get("_start_date")),
        end_date=parse_elma_datetime(item.get("_end_date")),
        start_date_estimated=parse_elma_datetime(item.get("_start_date_estimated")),
        end_date_estimated=parse_elma_datetime(item.get("_end_date_estimated")),
        task_ids=tuple(_id_list(item.get("_project_task"))),
        responsible_ids=tuple(_id_list(item.get("_responsible"))),
        parent_id=parent_id,
        duration=_number_or_none(item.get("_duration")),
        unscheduled=_as_bool(item.get("_unscheduled")),
        created_at=parse_elma_datetime(item.get("__createdAt")),
        updated_at=parse_elma_datetime(item.get("__updatedAt")),
    )


def _to_project_task(item: Mapping[str, Any]) -> ProjectTask:
    """Сырая проектная задача → ``ProjectTask``."""
    raw_status = item.get("__status")
    return ProjectTask(
        task_id=_extract_id(item) or "",
        name=str(item.get("__name") or ""),
        project_id=_first_id(item.get("_project")) or _first_id(item.get("_project_ref")),
        status_code=_status_id(raw_status),
        status_name=_status_name_from_raw(raw_status) or "",
        start_date=parse_elma_datetime(item.get("_start_date")),
        end_date=parse_elma_datetime(item.get("_end_date")),
        start_date_fact=parse_elma_datetime(item.get("_start_date_fact")),
        end_date_fact=parse_elma_datetime(item.get("_end_date_fact")),
        progress=_number_or_none(item.get("_progress")),
        responsible_ids=tuple(_id_list(item.get("_responsible"))),
        parent_task_id=_first_id(item.get("_parent_task")),
        task_type=_enum_text(item.get("_type")),
        created_at=parse_elma_datetime(item.get("__createdAt")),
        updated_at=parse_elma_datetime(item.get("__updatedAt")),
    )


def _to_process_instance(
    item: Mapping[str, Any],
    *,
    kind: str,
) -> ProcessInstance:
    """Сырой экземпляр процесса → ``ProcessInstance``.

    ``__tasks`` у ELMA — словарь ``{"<task_id>": {...}}`` (бывает и массив),
    поэтому задачи нормализуются к списку. Шаг задачи сопоставляется с
    ``__flowHistory.flow`` по ``path``: короткое имя шага и есть короткое имя
    задачи (проверено на тесте и проде — несопоставленных нет).

    ``current_step``/``current_step_since`` — последний шаг с непустым
    именем И датой: последний элемент истории часто служебный ``gateway``
    с пустым ``name``, он не должен затирать именованный шаг. Шаг с именем,
    но без ``createdAt``, в историю попадает (``history_tail``), но текущий
    шаг не меняет — иначе пропадает дата начала текущего шага.
    """
    history = _flow_history(item.get("__flowHistory"))
    flow_by_path: dict[str, str] = {}
    for step in history:
        path = step.get("path")
        name = _history_name(step)
        if isinstance(path, str) and path and name:
            flow_by_path[path] = name
    current_step: str | None = None
    current_step_since = None
    for step in history:
        name = _history_name(step)
        if not name:
            continue
        created_at = parse_elma_datetime(step.get("createdAt"))
        if created_at is None:
            continue
        current_step = name
        current_step_since = created_at
    tail = tuple(
        {
            "type": _history_type(step),
            "name": _history_name(step),
            "created_at": parse_elma_datetime(step.get("createdAt")),
        }
        for step in history[-PROCESS_HISTORY_TAIL:]
    )
    project_ids = _id_list(item.get("project")) + _id_list(item.get("_project"))
    return ProcessInstance(
        instance_id=_extract_id(item) or "",
        kind=kind,
        state=str(item.get("__state") or ""),
        name=str(item.get("__name") or ""),
        project_ids=tuple(dict.fromkeys(project_ids)),
        created_at=parse_elma_datetime(item.get("__createdAt")),
        updated_at=parse_elma_datetime(item.get("__updatedAt")),
        current_step=current_step,
        current_step_since=current_step_since,
        history_tail=tail,
        open_tasks=tuple(
            _process_tasks(item.get("__tasks"), flow_by_path=flow_by_path),
        ),
        parent_id=_first_id(item.get("__parent")),
    )


def _flow_history(value: Any) -> list[Mapping[str, Any]]:
    """Список шагов из ``__flowHistory`` (объект с ``flow`` или массив)."""
    if isinstance(value, list):
        return [item for item in value if isinstance(item, Mapping)]
    if isinstance(value, Mapping):
        for key in ("flow", "items", "history"):
            nested = value.get(key)
            if isinstance(nested, list):
                return [item for item in nested if isinstance(item, Mapping)]
    return []


def _history_name(step: Mapping[str, Any]) -> str | None:
    """Имя шага истории процесса."""
    for key in ("name", "title", "stepName"):
        raw = step.get(key)
        if isinstance(raw, str) and raw.strip():
            return raw.strip()
    return None


def _history_type(step: Mapping[str, Any]) -> str | None:
    """Тип шага истории процесса."""
    raw = step.get("type")
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    if isinstance(raw, Mapping):
        for key in ("code", "name"):
            value = raw.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        return None
    actor = step.get("actor") or step.get("user")
    if isinstance(actor, (str, Mapping)) and actor:
        return "user"
    return None


def _process_tasks(
    value: Any,
    *,
    flow_by_path: Mapping[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Задачи экземпляра процесса (``__tasks``).

    ``__tasks`` в ELMA — словарь ``{"<task_id>": {...}}``; поддерживается и
    массив (обратная совместимость и тесты). Каждая задача нормализуется в
    dict с полями ``task_id/name/step_name/state/due_date/performers/
    created_at/updated_at/path``; пустые/битые поля дают ``None``/``[]`` и не
    роняют маппинг всего экземпляра.

    Args:
        value: сырое значение ``__tasks``.
        flow_by_path: ``path`` шага → короткое имя шага из ``__flowHistory``.
    """
    if isinstance(value, Mapping):
        raw_items: Sequence[Any] = list(value.values())
    elif isinstance(value, list):
        raw_items = value
    else:
        return []
    steps = flow_by_path or {}
    tasks: list[dict[str, Any]] = []
    for raw in raw_items:
        if not isinstance(raw, Mapping):
            continue
        name = raw.get("__name") or raw.get("name") or raw.get("title")
        state = raw.get("state")
        if isinstance(state, Mapping):
            state = state.get("code") or state.get("name")
        due = (
            raw.get("due_date")
            or raw.get("dueDate")
            or raw.get("deadline")
            or raw.get("endDate")
            or raw.get("__duedate")
        )
        due_dt = parse_elma_datetime(due)
        created_at = parse_elma_datetime(raw.get("__createdAt") or raw.get("created_at"))
        updated_at = parse_elma_datetime(raw.get("__updatedAt") or raw.get("updated_at"))
        raw_path = raw.get("path")
        path = raw_path.strip() if isinstance(raw_path, str) and raw_path.strip() else None
        task_id = _extract_id(raw)
        if task_id is None:
            raw_id = raw.get("id") or raw.get("task_id")
            task_id = raw_id.strip() if isinstance(raw_id, str) and raw_id.strip() else None
        step_name = steps.get(path) if path else None
        tasks.append(
            {
                "task_id": task_id,
                "name": str(name).strip() if name else "",
                "step_name": step_name,
                "state": str(state).strip() if state else "",
                "due_date": due_dt.isoformat() if due_dt is not None else None,
                "performers": _performer_ids(raw.get("performers")),
                "created_at": created_at.isoformat() if created_at is not None else None,
                "updated_at": updated_at.isoformat() if updated_at is not None else None,
                "path": path,
            },
        )
    return tasks


def _performer_ids(value: Any) -> list[str]:
    """Исполнители задачи: id из массива/строки/объекта (пустое → ``[]``)."""
    if isinstance(value, str):
        return [value] if value else []
    if isinstance(value, Mapping):
        raw_id = value.get("__id") or value.get("id")
        return [raw_id] if isinstance(raw_id, str) and raw_id else []
    if isinstance(value, list):
        return _id_list(value)
    return []


def _to_generic_document(item: Mapping[str, Any]) -> ProjectDocument:
    """Сырой общий документ → ``ProjectDocument``."""
    related_ids = (
        _id_list(item.get("incomingContract"))
        + _id_list(item.get("outgoingContract"))
        + _id_list(item.get("incomingCorrespondence"))
        + _id_list(item.get("outgoingCorrespondence"))
    )
    return ProjectDocument(
        document_id=_extract_id(item) or "",
        name=str(item.get("__name") or item.get("shortTitle") or ""),
        kind="generic",
        status_name=_status_label(item.get("__status")),
        created_at=parse_elma_datetime(item.get("__createdAt")),
        date=parse_elma_datetime(item.get("__createdAt")),
        project_ids=tuple(_id_list(item.get("project"))),
        deal_ids=tuple(_id_list(item.get("deal"))),
        related_ids=tuple(dict.fromkeys(related_ids)),
        url=_str_or_none(item.get("url")),
    )


def _to_letter(
    item: Mapping[str, Any],
    *,
    direction: str,
) -> ProjectDocument:
    """Сырое письмо канцелярии → ``ProjectDocument``."""
    related_ids = (
        _id_list(item.get("outgoingCorrespondence"))
        + _id_list(item.get("incomingCorrespondence"))
        + _id_list(item.get("genericDocument"))
        + _related_table_ids(item.get("relatedDocumentsTable"))
    )
    return ProjectDocument(
        document_id=_extract_id(item) or "",
        name=str(item.get("__name") or item.get("subject") or ""),
        kind="letter",
        direction=direction,
        status_name=_status_label(item.get("__status")),
        subject=_str_or_none(item.get("subject")),
        created_at=parse_elma_datetime(item.get("__createdAt")),
        date=parse_elma_datetime(item.get("__createdAt")),
        project_ids=tuple(_id_list(item.get("project"))),
        deal_ids=tuple(_id_list(item.get("deal"))),
        related_ids=tuple(dict.fromkeys(related_ids)),
        url=_str_or_none(item.get("url")),
    )


def _related_table_ids(value: Any) -> list[str]:
    """id связанных документов из ``relatedDocumentsTable`` (best-effort)."""
    if not isinstance(value, Mapping):
        return []
    rows = value.get("rows")
    if not isinstance(rows, list):
        return []
    result: list[str] = []
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        for app in row.get("anyApp") or ():
            if isinstance(app, Mapping):
                raw_id = app.get("id")
                if isinstance(raw_id, str) and raw_id:
                    result.append(raw_id)
    return result


def _status_id(raw_status: Any) -> int | None:
    """Числовой статус из ``__status`` (``status``/``id``/``order``)."""
    if isinstance(raw_status, Mapping):
        for key in ("status", "id", "order"):
            value = raw_status.get(key)
            if isinstance(value, int) and not isinstance(value, bool):
                return value
            if isinstance(value, str) and value.strip().isdigit():
                return int(value.strip())
        return None
    if isinstance(raw_status, int) and not isinstance(raw_status, bool):
        return raw_status
    if isinstance(raw_status, str) and raw_status.strip().isdigit():
        return int(raw_status.strip())
    return None


def _status_name_from_raw(raw_status: Any) -> str | None:
    """Имя статуса из ``__status``, если ELMA его отдала."""
    if not isinstance(raw_status, Mapping):
        return None
    for key in ("name", "title", "label", "statusName"):
        value = raw_status.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _status_label(value: Any) -> str | None:
    """Человекочитаемое значение статуса/перечисления документа."""
    if isinstance(value, Mapping):
        for key in ("name", "title", "label"):
            raw = value.get(key)
            if isinstance(raw, str) and raw.strip():
                return raw.strip()
        return None
    if isinstance(value, list):
        first = _first_enum_entry(value)
        return _status_label(first)
    if isinstance(value, str):
        return value.strip() or None
    return None


def _stage_fields(value: Any) -> tuple[str | None, str | None]:
    """Стадия проекта ``_current_stage``: (id, name)."""
    first = _first_enum_entry(value)
    if isinstance(first, Mapping):
        raw_id = first.get("__id") or first.get("id")
        raw_name = first.get("__name") or first.get("name") or first.get("title")
        stage_id = str(raw_id) if isinstance(raw_id, str) and raw_id else None
        stage_name = (
            str(raw_name).strip()
            if isinstance(raw_name, str) and raw_name.strip()
            else None
        )
        return stage_id, stage_name
    if isinstance(first, str) and first.strip():
        return first.strip(), None
    return None, None


def _activity_fields(value: Any) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Вид деятельности проекта: (ids, names)."""
    ids: list[str] = []
    names: list[str] = []
    items = value if isinstance(value, list) else [value]
    for item in items:
        if isinstance(item, str) and item.strip():
            ids.append(item.strip())
        elif isinstance(item, Mapping):
            raw_id = item.get("__id") or item.get("id")
            if isinstance(raw_id, str) and raw_id.strip():
                ids.append(raw_id.strip())
            raw_name = item.get("__name") or item.get("name") or item.get("title")
            if isinstance(raw_name, str) and raw_name.strip():
                names.append(raw_name.strip())
    return tuple(ids), tuple(names)


def _enum_text(value: Any) -> str | None:
    """Текст значения перечисления/ссылки (для типа элемента, типа задачи)."""
    if isinstance(value, Mapping):
        for key in ("code", "name", "__name", "title", "id"):
            raw = value.get(key)
            if isinstance(raw, str) and raw.strip():
                return raw.strip()
        return None
    if isinstance(value, list):
        first = _first_enum_entry(value)
        return _enum_text(first)
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _number_or_none(value: Any) -> float | None:
    """Число (int/float/строка) либо None."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        text = value.strip().replace(",", ".")
        if not text:
            return None
        try:
            return float(text)
        except ValueError:
            return None
    if isinstance(value, Mapping):
        for key in ("value", "percent", "progress"):
            if key in value:
                return _number_or_none(value[key])
    return None


def _as_bool(value: Any) -> bool:
    """Приводит значение ELMA к bool (``true``, ``"true"``, ``1``)."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        return value.strip().casefold() in {"true", "1", "yes", "да"}
    if isinstance(value, Mapping):
        for key in ("value", "code", "name"):
            if key in value:
                return _as_bool(value[key])
    return False


def _task_deal_id(item: Mapping[str, Any]) -> str | None:
    """ID сделки из ``__item`` (только code ``_leads``)."""
    raw_item = item.get("__item")
    if not isinstance(raw_item, Mapping):
        return None
    if raw_item.get("code") != LEADS_APP[1]:
        return None
    raw_id = raw_item.get("id")
    if isinstance(raw_id, str) and raw_id:
        return raw_id
    return None


def _task_template(item: Mapping[str, Any]) -> str:
    """Код шаблона из ``templateNsAndCode``."""
    raw = item.get("templateNsAndCode")
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    return str(item.get("template") or "")


def _status_name(raw_status: Any, statuses: Mapping[int, str]) -> str | None:
    """Название статуса по ``__status.status`` (id из statusItems)."""
    if not isinstance(raw_status, Mapping):
        return None
    status_id = raw_status.get("status")
    if isinstance(status_id, int):
        return statuses.get(status_id)
    if isinstance(status_id, str) and status_id.isdigit():
        return statuses.get(int(status_id))
    return None


def _id_list(value: Any) -> list[str]:
    """Нормализует ссылочное поле-массив к ``list[str]``."""
    if not isinstance(value, list):
        return []
    result: list[str] = []
    for item in value:
        if isinstance(item, str) and item:
            result.append(item)
        elif isinstance(item, Mapping):
            raw_id = item.get("__id") or item.get("id")
            if isinstance(raw_id, str) and raw_id:
                result.append(raw_id)
    return result


def _first_id(value: Any) -> str | None:
    """Первый id из ссылочного поля.

    Поддерживает строку, массив и одиночный объект-ссылку: ``__parent`` у
    экземпляров процесса — это ``{"id": "...", "path": "...", "branch": "..."}``,
    а не массив, поэтому ``_id_list`` для него пуст.
    """
    if isinstance(value, str) and value:
        return value
    if isinstance(value, Mapping):
        raw_id = value.get("__id") or value.get("id")
        if isinstance(raw_id, str) and raw_id:
            return raw_id
        return None
    ids = _id_list(value)
    return ids[0] if ids else None


def _str_or_none(value: Any) -> str | None:
    """Строка либо None (пустая строка → None)."""
    if value is None:
        return None
    if isinstance(value, str):
        return value.strip() or None
    return str(value)


def _extract_id(item: Mapping[str, Any]) -> str | None:
    """``__id`` элемента, если оно строкой."""
    raw_id = item.get("__id")
    if isinstance(raw_id, str) and raw_id:
        return raw_id
    return None


def _without_deleted(
    items: list[Mapping[str, Any]],
) -> list[Mapping[str, Any]]:
    """Элементы без проставленного ``__deletedAt`` (не удалённые в ELMA)."""
    return [item for item in items if not item.get("__deletedAt")]


def _fresh_items(
    items: list[Mapping[str, Any]],
    seen: set[str],
) -> list[Mapping[str, Any]]:
    """Элементы с новыми ``__id`` (дедупликация обхода)."""
    fresh: list[Mapping[str, Any]] = []
    for item in items:
        item_id = _extract_id(item)
        if item_id is None or item_id in seen:
            continue
        seen.add(item_id)
        fresh.append(item)
    return fresh


def _elma_utc(moment: datetime) -> str:
    """Дата-время ELMA365 в формате RFC 3339 с ``Z``."""
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _extract_total(data: Any) -> int | None:
    """``result.total`` из ответа ELMA365, если он есть."""
    if not isinstance(data, dict):
        return None
    result = data.get("result")
    if isinstance(result, dict):
        total = result.get("total")
        if isinstance(total, int):
            return total
    total = data.get("total")
    if isinstance(total, int):
        return total
    return None


def _is_last_page(
    page_len: int,
    size: int,
    total: int | None,
    collected: int,
) -> bool:
    """Закончилась ли выдача.

    Ориентируемся и на размер страницы, и на ``total``: ELMA может вернуть
    меньше запрошенного ``size``, но при этом сообщить ``total`` больше
    собранного (ограничение выдачи). Тогда обход продолжается.
    """
    if total is not None:
        if collected >= total:
            return True
        if page_len == 0:
            return True
        return page_len < size and collected >= total
    return page_len < size


def _extract_items(data: Any) -> list[Mapping[str, Any]] | None:
    """Извлекает массив из известных форм ответа ELMA365."""
    if isinstance(data, list):
        return _as_mapping_list(data)
    if not isinstance(data, dict):
        return None
    result = data.get("result")
    if isinstance(result, dict):
        return _as_mapping_list(result.get("result"))
    if isinstance(result, list):
        return _as_mapping_list(result)
    for key in ("items", "documents"):
        nested = data.get(key)
        if isinstance(nested, list):
            return _as_mapping_list(nested)
    return None


def _as_mapping_list(value: Any) -> list[Mapping[str, Any]] | None:
    """Список словарей, если значение — список."""
    if not isinstance(value, list):
        return None
    return [item for item in value if isinstance(item, Mapping)]


def _describe(data: Any) -> str:
    """Краткое описание структуры ответа для ошибки."""
    if isinstance(data, dict):
        return f"ключи {sorted(data.keys())}"
    return type(data).__name__
