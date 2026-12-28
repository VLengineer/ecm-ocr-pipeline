"""Use case подготовки прогона ``POST /api/v1/analytics/runs``.

Алгоритм:
1. Определить ``week_start`` (по умолчанию понедельник предыдущей недели
   Europe/Moscow, переданный — обязателен понедельник) и окно
   ``[week_start 00:00 МСК, week_start + 7 дней 00:00 МСК)``.
2. Проверить активный run на эту неделю моложе 6 часов → ConflictError (409).
3. Выгрузить ELMA365 (сделки, компании, пользователи, статусы, задачи, договоры/КП).
4. Отфильтровать сделки охвата ``DealScope`` (ТП-физлица исключаются).
5. Собрать пакеты фактов по сделкам.
6. В одной транзакции создать run (``prepared``) и вставить ``analytics_deals``.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from collections.abc import Callable

from app.domain.constants import ACTIVE_RUN_TTL_HOURS
from app.domain.errors import ConflictError
from app.domain.models.analytics import (
    Company,
    Contract,
    CrmTask,
    Deal,
    DealRecord,
    Offer,
    RunInfo,
    User,
)
from app.domain.ports.analytics_ports import (
    AnalyticsUnitOfWorkFactoryPort,
    ElmaAnalyticsPort,
    JsonLoggerPort,
)
from app.domain.services.deal_package import build_deal_package
from app.domain.services.deal_scope import DealScope
from app.domain.services.task_rules import link_tasks_to_deals
from app.domain.services.week_window import (
    parse_week_start,
    to_msk_iso,
    week_window,
)

#: Статус только что подготовленного прогона.
RUN_STATUS_PREPARED = "prepared"

#: Шаблоны CRM-задач (контракт).
CRM_TASK_TEMPLATES: tuple[str, ...] = (
    "_clients._leads:_call",
    "_clients._leads:_letter",
    "_clients._leads:_meeting",
    "_clients._leads:_webinar",
    "_clients._leads:_crm_task_quest",
)

#: Приложения договоров ``contract_management`` и их вид в отчёте.
CONTRACT_APPS: tuple[tuple[str, str], ...] = (
    ("outgoing_contract", "outgoing_contract"),
    ("incoming_contract", "incoming_contract"),
)

#: Код приложения КП.
OFFER_APP = "commercial_offer"


def utc_now() -> datetime:
    """Текущее время UTC."""
    return datetime.now(timezone.utc)


class PrepareRunUseCase:
    """Подготовка прогона: ELMA365 → пакеты фактов → analytics_deals."""

    def __init__(
        self,
        *,
        elma: ElmaAnalyticsPort,
        uow_factory: AnalyticsUnitOfWorkFactoryPort,
        logger: JsonLoggerPort,
        scope: DealScope | None = None,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self._elma = elma
        self._uow_factory = uow_factory
        self._logger = logger
        self._scope = scope or DealScope()
        self._clock = clock

    async def execute(self, raw_week_start: str | None) -> dict[str, object]:
        """Выполняет подготовку; возвращает JSON по контракту."""
        now = self._clock()
        week_start = parse_week_start(raw_week_start, now)
        window_start, window_end = week_window(week_start)

        await self._ensure_no_active_run(week_start, now)

        deals = await self._load_deals()
        statuses = await self._elma.fetch_lead_statuses()
        for deal in deals:
            if deal.status_id is not None:
                deal.status_stage_name = statuses.get(deal.status_id)
        companies = await self._load_companies()
        users = await self._load_users()
        tasks = await self._load_tasks(window_start, window_end)
        contracts = await self._load_contracts()
        offers = await self._load_offers()

        in_scope = self._scope.filter_deals(deals, companies)
        deals_count = len(in_scope)
        linked_tasks = link_tasks_to_deals(tasks, {deal.deal_id for deal in in_scope})
        tasks_by_deal = _tasks_by_deal(linked_tasks)
        contracts_by_deal = _contracts_by_deal(contracts)
        offers_by_deal = _offers_by_deal(offers)
        users_by_id = {user.user_id: user for user in users}
        packages: list[dict[str, object]] = []
        records: list[DealRecord] = []

        for deal in in_scope:
            owner = users_by_id.get(deal.owner_id) if deal.owner_id else None
            package = build_deal_package(
                deal=deal,
                tasks=tasks_by_deal.get(deal.deal_id, []),
                contracts=contracts_by_deal.get(deal.deal_id, []),
                offers=offers_by_deal.get(deal.deal_id, []),
                companies=companies,
                users=users_by_id,
                window_start=window_start,
                window_end=window_end,
                now=now,
                owner_name=owner.name if owner is not None else None,
            )
            packages.append(package)
            records.append(
                DealRecord(
                    deal_id=deal.deal_id,
                    name=deal.name,
                    status_code=deal.status_code,
                    amount_cents=deal.amount_cents,
                    owner_id=deal.owner_id,
                    owner_name=owner.name if owner is not None else None,
                    snapshot=package,
                ),
            )

        run_id = str(uuid.uuid4())
        await self._persist(run_id, week_start, window_start, window_end, records, now)

        self._logger.info(
            "analytics_run_prepared",
            run_id=run_id,
            week_start=week_start.isoformat(),
            deals_total=deals_count,
            deals_fetched=len(deals),
        )
        return {
            "run_id": run_id,
            "week_start": week_start.isoformat(),
            "window_start": to_msk_iso(window_start),
            "window_end": to_msk_iso(window_end),
            "deals_count": deals_count,
            "deals": packages,
        }

    async def _ensure_no_active_run(self, week_start, now: datetime) -> None:
        """409, если на неделю уже есть активный run моложе 6 часов."""
        async with self._uow_factory.create() as uow:
            active = await uow.repository.find_active_run(
                week_start,
                _active_cutoff(now),
            )
        if active is not None:
            raise ConflictError("run already in progress")

    async def _persist(
        self,
        run_id: str,
        week_start,
        window_start: datetime,
        window_end: datetime,
        records: list[DealRecord],
        now: datetime,
    ) -> None:
        """Транзакция: повторная проверка активного run + run + сделки."""
        async with self._uow_factory.create() as uow:
            async with uow.transaction():
                active = await uow.repository.find_active_run(
                    week_start,
                    _active_cutoff(now),
                )
                if active is not None:
                    raise ConflictError("run already in progress")
                await uow.repository.insert_run(
                    run_id=run_id,
                    week_start=week_start,
                    window_start=window_start,
                    window_end=window_end,
                    status=RUN_STATUS_PREPARED,
                )
                await uow.repository.insert_deals(run_id, records)

    async def _load_deals(self) -> list[Deal]:
        """Сделки охвата active/deferred."""
        return list(await self._elma.fetch_deals())

    async def _load_companies(self) -> dict[str, Company]:
        """Компании по id."""
        return {company.company_id: company for company in await self._elma.fetch_companies()}

    async def _load_users(self) -> list[User]:
        """Пользователи."""
        return list(await self._elma.fetch_users())

    async def _load_tasks(
        self,
        window_start: datetime,
        window_end: datetime,
    ) -> list[CrmTask]:
        """Задачи CRM: окно (closed:true) + открытые (closed:false, in_progress)."""
        tasks: list[CrmTask] = []
        for template in CRM_TASK_TEMPLATES:
            tasks.extend(
                await self._elma.fetch_tasks(
                    template,
                    window_start=window_start,
                    window_end=window_end,
                    closed=True,
                ),
            )
            tasks.extend(
                await self._elma.fetch_tasks(
                    template,
                    window_start=window_start,
                    window_end=window_end,
                    closed=False,
                ),
            )
        return tasks

    async def _load_contracts(self) -> list[Contract]:
        """Договоры всех видов с названиями статусов."""
        contracts: list[Contract] = []
        for app_code, kind in CONTRACT_APPS:
            statuses = await self._elma.fetch_contract_statuses(app_code)
            contracts.extend(
                await self._elma.fetch_contracts(app_code, kind, statuses),
            )
        return contracts

    async def _load_offers(self) -> list[Offer]:
        """Коммерческие предложения с названиями статусов."""
        statuses = await self._elma.fetch_contract_statuses(OFFER_APP)
        return list(await self._elma.fetch_offers(statuses))


def _active_cutoff(now: datetime) -> datetime:
    """Порог «моложе 6 часов» для активного run."""
    return now - timedelta(hours=ACTIVE_RUN_TTL_HOURS)


def _tasks_by_deal(linked: dict[str, list[CrmTask]]) -> dict[str, list[CrmTask]]:
    """Словарь сделка → задачи (пустые списки не нужны)."""
    return {deal_id: tasks for deal_id, tasks in linked.items() if tasks}


def _contracts_by_deal(contracts: list[Contract]) -> dict[str, list[Contract]]:
    """Договоры по сделкам (поле ``deal`` — массив UUID)."""
    by_deal: dict[str, list[Contract]] = {}
    for contract in contracts:
        for deal_id in contract.deal_ids:
            by_deal.setdefault(deal_id, []).append(contract)
    return by_deal


def _offers_by_deal(offers: list[Offer]) -> dict[str, list[Offer]]:
    """КП по сделкам."""
    by_deal: dict[str, list[Offer]] = {}
    for offer in offers:
        for deal_id in offer.deal_ids:
            by_deal.setdefault(deal_id, []).append(offer)
    return by_deal
