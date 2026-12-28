"""Use case подготовки закрытого отчёта ``POST /runs/{run_id}/prepare``.

Выгружает из ELMA365 всё необходимое, собирает детерминированный отчёт
(сделки, вклад по задачам, бюджет из xlsx, КП/договоры/доп. соглашения) и
пакеты фактов для LLM по сделкам с завершёнными задачами. Отчёт сохраняется
в прогоне (state остаётся ``forming``), пакеты — в ``analytics_closed_deals``.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timezone

from app.domain.errors import ConflictError, NotFoundError
from app.domain.models.analytics import (
    Addendum,
    BudgetInfo,
    ClosedDealPackage,
    Company,
    Contract,
    CrmTask,
    Deal,
    Offer,
    User,
)
from app.domain.ports.analytics_ports import (
    AnalyticsUnitOfWorkFactoryPort,
    ClosedBudgetFilePort,
    ElmaAnalyticsPort,
    ElmaClosedReportPort,
    JsonLoggerPort,
)
from app.domain.services.budget_xlsx import STATUS_EMPTY, STATUS_OK, parse_budget_xlsx
from app.domain.services.closed_report import (
    STATE_FORMING,
    build_closed_deal_package,
    build_closed_report,
)
from app.domain.services.contributions import STATE_CLOSED
from app.domain.services.period import Period

#: Приложения договоров ``contract_management`` и их вид в отчёте.
CONTRACT_APPS: tuple[tuple[str, str], ...] = (
    ("outgoing_contract", "outgoing_contract"),
    ("incoming_contract", "incoming_contract"),
)

#: Код приложения КП.
OFFER_APP = "commercial_offer"

#: Код приложения доп. соглашений.
ADDENDUM_APP = "additional_agreements"

#: Шаблоны задач, учитываемые в отчёте (CRM-задачи, согласование бюджета,
#: системные задачи-поручения).
TASK_TEMPLATES: tuple[str, ...] = (
    "_clients._leads:_call",
    "_clients._leads:_letter",
    "_clients._leads:_meeting",
    "_clients._leads:_webinar",
    "_clients._leads:_crm_task_quest",
    "_clients._leads:approve_budget",
    "system:task",
)

#: Статус бюджета, когда файла нет.
BUDGET_NO_FILE = "no_file"
#: Статус бюджета, когда файл не распознан (битый/не тот формат).
BUDGET_UNPARSED = "unparsed"


def utc_now() -> datetime:
    """Текущее время UTC."""
    return datetime.now(timezone.utc)


class PrepareClosedReportUseCase:
    """Готовит детерминированную часть отчёта и пакеты для LLM."""

    def __init__(
        self,
        *,
        elma: ElmaClosedReportPort,
        elma_common: ElmaAnalyticsPort,
        budget_files: ClosedBudgetFilePort,
        uow_factory: AnalyticsUnitOfWorkFactoryPort,
        logger: JsonLoggerPort,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self._elma = elma
        self._elma_common = elma_common
        self._budget_files = budget_files
        self._uow_factory = uow_factory
        self._logger = logger
        self._clock = clock

    async def execute(self, run_id: str) -> dict[str, object]:
        """Собирает отчёт по прогону; 404/409 по контракту."""
        run = await self._load_run(run_id)
        period = Period(date_from=run.period_from, date_to=run.period_to)

        deals = await self._elma.fetch_closed_deals(
            _utc_iso(period.start_utc),
            _utc_iso(period.end_utc),
        )
        deal_ids = {deal.deal_id for deal in deals}
        users = await self._elma_common.fetch_users()
        companies = await self._elma_common.fetch_companies()
        tasks = await self._load_tasks(deal_ids)
        contracts, addendums = await self._load_documents(deal_ids)
        offers = await self._load_offers(deal_ids)
        budgets = await self._load_budgets(deals)

        tasks_by_deal = _group_tasks(tasks, deal_ids)
        contracts_by_deal = _group_contracts(contracts, deal_ids)
        offers_by_deal = _group_offers(offers, deal_ids)
        addendums_by_deal = _group_addendums(addendums, contracts_by_deal)
        users_by_id = {user.user_id: user for user in users}
        companies_by_id = {company.company_id: company for company in companies}

        report = build_closed_report(
            period=period,
            deals=deals,
            tasks_by_deal=tasks_by_deal,
            contracts_by_deal=contracts_by_deal,
            offers_by_deal=offers_by_deal,
            addendums_by_deal=addendums_by_deal,
            budgets_by_deal=budgets,
            users=users_by_id,
            generated_at=self._clock(),
        )
        packages = _build_packages(
            deals=deals,
            tasks_by_deal=tasks_by_deal,
            contracts_by_deal=contracts_by_deal,
            offers_by_deal=offers_by_deal,
            addendums_by_deal=addendums_by_deal,
            budgets=budgets,
            companies=companies_by_id,
            users=users_by_id,
        )

        async with self._uow_factory.create() as uow:
            async with uow.transaction():
                await uow.closed_repository.update_closed_run_report(run_id, report)
                await uow.closed_repository.insert_closed_deals(run_id, packages)

        self._logger.info(
            "closed_report_prepared",
            run_id=run_id,
            deals_total=len(deals),
            packages_total=len(packages),
            period_from=period.date_from.isoformat(),
            period_to=period.date_to.isoformat(),
        )
        return {
            "run_id": run_id,
            "period_from": period.date_from.isoformat(),
            "period_to": period.date_to.isoformat(),
            "deals_count": len(deals),
            "deals": [
                {
                    "deal_id": package.deal_id,
                    "name": package.name,
                    "package": package.package,
                }
                for package in packages
            ],
        }

    async def _load_run(self, run_id: str):
        async with self._uow_factory.create() as uow:
            run = await uow.closed_repository.get_closed_run(run_id)
        if run is None:
            raise NotFoundError(f"closed report run {run_id} not found")
        if run.state != STATE_FORMING:
            raise ConflictError(
                f"closed report run {run_id} is {run.state}, not forming",
            )
        return run

    async def _load_tasks(self, deal_ids: set[str]) -> list[CrmTask]:
        """Завершённые задачи по шаблонам, привязанные к сделкам периода."""
        tasks: list[CrmTask] = []
        seen: set[str] = set()
        for template in TASK_TEMPLATES:
            for task in await self._elma.fetch_closed_tasks(template):
                if task.task_id in seen:
                    continue
                if task.state != STATE_CLOSED:
                    continue
                if task.deal_id not in deal_ids:
                    continue
                seen.add(task.task_id)
                tasks.append(task)
        return tasks

    async def _load_documents(
        self,
        deal_ids: set[str],
    ) -> tuple[list[Contract], list[Addendum]]:
        """Договоры и доп. соглашения, связанные со сделками периода."""
        contracts: list[Contract] = []
        for app_code, kind in CONTRACT_APPS:
            statuses = await self._elma_common.fetch_contract_statuses(app_code)
            for contract in await self._elma_common.fetch_contracts(
                app_code,
                kind,
                statuses,
            ):
                if set(contract.deal_ids) & deal_ids:
                    contracts.append(contract)
        addendum_statuses = await self._elma_common.fetch_contract_statuses(
            ADDENDUM_APP,
        )
        contract_ids = {contract.contract_id for contract in contracts}
        addendums = [
            addendum
            for addendum in await self._elma.fetch_addendums(addendum_statuses)
            if set(addendum.contract_ids) & contract_ids
        ]
        return contracts, addendums

    async def _load_offers(self, deal_ids: set[str]) -> list[Offer]:
        """КП, связанные со сделками периода."""
        statuses = await self._elma_common.fetch_contract_statuses(OFFER_APP)
        return [
            offer
            for offer in await self._elma_common.fetch_offers(statuses)
            if set(offer.deal_ids) & deal_ids
        ]

    async def _load_budgets(self, deals: Sequence[Deal]) -> dict[str, BudgetInfo]:
        """Разбор бюджета по каждой сделке (файл xlsx → сумма)."""
        budgets: dict[str, BudgetInfo] = {}
        for deal in deals:
            budgets[deal.deal_id] = await self._load_budget(deal)
        return budgets

    async def _load_budget(self, deal: Deal) -> BudgetInfo:
        """Бюджет одной сделки: первый файл из ``projectBudget``."""
        file_ids = list(deal.project_budget_ids)
        if not file_ids:
            return BudgetInfo(amount_cents=None, status=BUDGET_NO_FILE)
        file_id = file_ids[0]
        file_name: str | None = None
        try:
            meta = await self._budget_files.fetch_file_meta(file_id)
            file_name = str((meta or {}).get("__name") or "") or None
            link = await self._budget_files.fetch_file_link(file_id)
            payload = await self._budget_files.download_file(link)
        except Exception as error:  # noqa: BLE001 — бюджет не должен ронять отчёт
            self._logger.warning(
                "closed_report_budget_unavailable",
                deal_id=deal.deal_id,
                file_id=file_id,
                error=type(error).__name__,
            )
            return BudgetInfo(
                amount_cents=None,
                status=BUDGET_UNPARSED,
                source_file_name=file_name,
            )
        parsed = parse_budget_xlsx(payload)
        if parsed.status != STATUS_OK or parsed.amount_rub is None:
            return BudgetInfo(
                amount_cents=None,
                status=parsed.status,
                source_file_name=file_name,
                source_sheet=parsed.sheet,
            )
        return BudgetInfo(
            amount_cents=int(round(parsed.amount_rub * 100)),
            status=STATUS_OK,
            source_file_name=file_name,
            source_sheet=parsed.sheet,
            method=parsed.method,
        )


def _build_packages(
    *,
    deals: Sequence[Deal],
    tasks_by_deal: Mapping[str, Sequence[CrmTask]],
    contracts_by_deal: Mapping[str, Sequence[Contract]],
    offers_by_deal: Mapping[str, Sequence[Offer]],
    addendums_by_deal: Mapping[str, Sequence[Addendum]],
    budgets: Mapping[str, BudgetInfo],
    companies: Mapping[str, Company],
    users: Mapping[str, User],
) -> list[ClosedDealPackage]:
    """Пакеты фактов для LLM — только по сделкам с завершёнными задачами."""
    packages: list[ClosedDealPackage] = []
    for deal in deals:
        tasks = list(tasks_by_deal.get(deal.deal_id, ()))
        if not any(task.state == STATE_CLOSED for task in tasks):
            continue
        packages.append(
            build_closed_deal_package(
                deal=deal,
                tasks=tasks,
                contracts=list(contracts_by_deal.get(deal.deal_id, ())),
                offers=list(offers_by_deal.get(deal.deal_id, ())),
                addendums=list(addendums_by_deal.get(deal.deal_id, ())),
                budget=budgets.get(deal.deal_id),
                companies=companies,
                users=users,
            ),
        )
    return packages


def _group_tasks(
    tasks: Sequence[CrmTask],
    deal_ids: set[str],
) -> dict[str, list[CrmTask]]:
    """Задачи по сделкам охвата."""
    grouped: dict[str, list[CrmTask]] = {}
    for task in tasks:
        if task.deal_id is None or task.deal_id not in deal_ids:
            continue
        grouped.setdefault(task.deal_id, []).append(task)
    return grouped


def _group_contracts(
    contracts: Sequence[Contract],
    deal_ids: set[str],
) -> dict[str, list[Contract]]:
    """Договоры по сделкам охвата (договор может ссылаться на несколько)."""
    grouped: dict[str, list[Contract]] = {}
    for contract in contracts:
        for deal_id in contract.deal_ids:
            if deal_id in deal_ids:
                grouped.setdefault(deal_id, []).append(contract)
    return grouped


def _group_offers(
    offers: Sequence[Offer],
    deal_ids: set[str],
) -> dict[str, list[Offer]]:
    """КП по сделкам охвата."""
    grouped: dict[str, list[Offer]] = {}
    for offer in offers:
        for deal_id in offer.deal_ids:
            if deal_id in deal_ids:
                grouped.setdefault(deal_id, []).append(offer)
    return grouped


def _group_addendums(
    addendums: Sequence[Addendum],
    contracts_by_deal: Mapping[str, Sequence[Contract]],
) -> dict[str, list[Addendum]]:
    """Доп. соглашения по сделкам (через договор → сделку)."""
    grouped: dict[str, list[Addendum]] = {}
    for deal_id, contracts in contracts_by_deal.items():
        contract_ids = {contract.contract_id for contract in contracts}
        for addendum in addendums:
            if set(addendum.contract_ids) & contract_ids:
                grouped.setdefault(deal_id, []).append(addendum)
    return grouped


def _utc_iso(moment: datetime) -> str:
    """ISO-время UTC с ``Z`` для фильтра ELMA."""
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


__all__ = ["PrepareClosedReportUseCase", "TASK_TEMPLATES"]
