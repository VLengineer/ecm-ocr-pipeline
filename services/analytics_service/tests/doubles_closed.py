"""Тестовые двойники для отчёта по успешно закрытым сделкам (в памяти)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date, datetime, timedelta, timezone
from typing import Any

from app.domain.models.analytics import (
    Addendum,
    ClosedDealPackage,
    ClosedRun,
    Company,
    Contract,
    CrmTask,
    Deal,
    Offer,
    User,
)


class FakeClosedStore:
    """Общее состояние фейков закрытого отчёта."""

    def __init__(self) -> None:
        self.runs: dict[str, ClosedRun] = {}
        self.deals: dict[str, dict[str, ClosedDealPackage]] = {}
        self.state_updates: list[dict[str, Any]] = []
        self.now = datetime(2026, 12, 17, 10, 0, tzinfo=timezone.utc)


class FakeClosedRepository:
    """``ClosedRunRepositoryPort`` в памяти."""

    def __init__(self, store: FakeClosedStore) -> None:
        self._store = store

    async def find_active_closed_run(self) -> ClosedRun | None:
        for run in self._store.runs.values():
            if run.state == "forming":
                return run
        return None

    async def invalidate_active_closed_runs(self, reason: str) -> None:
        for run in self._store.runs.values():
            if run.state == "forming":
                run.state = "error"
                run.error = reason

    async def insert_closed_run(
        self,
        *,
        run_id: str,
        period_from: date,
        period_to: date,
        period_key: str,
        state: str,
    ) -> None:
        now = self._store.now
        self._store.runs[run_id] = ClosedRun(
            run_id=run_id,
            period_from=period_from,
            period_to=period_to,
            period_key=period_key,
            state=state,
            created_at=now,
            updated_at=now,
        )

    async def get_closed_run(self, run_id: str) -> ClosedRun | None:
        return self._store.runs.get(run_id)

    async def get_latest_closed_run(self, period_key: str | None = None) -> ClosedRun | None:
        runs = list(self._store.runs.values())
        if period_key:
            runs = [run for run in runs if run.period_key == period_key]
        if not runs:
            return None
        return max(runs, key=lambda run: run.created_at or self._store.now)

    async def update_closed_run_report(self, run_id: str, report: dict[str, Any]) -> bool:
        run = self._store.runs.get(run_id)
        if run is None:
            return False
        run.report = report
        return True

    async def update_closed_run_ai(self, run_id, *, report=None, ai_status, ai_error=None, model=None) -> bool:
        run = self._store.runs.get(run_id)
        if run is None:
            return False
        if report is not None:
            run.report = report
        run.ai_status = ai_status
        run.ai_error = ai_error
        if model:
            run.model = model
        return True

    async def complete_closed_run(self, run_id, *, report, ai_status, ai_error, model) -> bool:
        run = self._store.runs.get(run_id)
        if run is None or run.state != "forming":
            return False
        run.state = "ready"
        run.report = report
        run.ai_status = ai_status
        run.ai_error = ai_error
        run.model = model
        run.completed_at = self._store.now
        return True

    async def fail_closed_run(self, run_id: str, error: str) -> bool:
        run = self._store.runs.get(run_id)
        if run is None:
            return False
        run.state = "error"
        run.error = error
        return True

    async def insert_closed_deals(self, run_id: str, deals: Sequence[ClosedDealPackage]) -> None:
        rows = self._store.deals.setdefault(run_id, {})
        for deal in deals:
            rows[deal.deal_id] = deal

    async def save_closed_deal_summary(
        self,
        run_id: str,
        deal_id: str,
        *,
        summary: dict[str, Any] | None,
        summary_status: str,
        summary_error: str | None,
        summary_model: str | None,
    ) -> bool:
        deal = self._store.deals.get(run_id, {}).get(deal_id)
        if deal is None:
            return False
        deal.summary = summary
        deal.summary_status = summary_status
        deal.summary_error = summary_error
        deal.summary_model = summary_model
        return True

    async def list_closed_deals(self, run_id: str) -> list[ClosedDealPackage]:
        return list(self._store.deals.get(run_id, {}).values())

    async def delete_closed_retention(self, cutoff: datetime) -> None:
        self._store.runs = {
            run_id: run
            for run_id, run in self._store.runs.items()
            if run.created_at is None or run.created_at >= cutoff
        }


class FakeClosedUnitOfWork:
    """Единица работы с закрытым репозиторием."""

    def __init__(self, store: FakeClosedStore) -> None:
        self._store = store
        self.closed_repository = FakeClosedRepository(store)

    async def __aenter__(self) -> "FakeClosedUnitOfWork":
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        return None

    def transaction(self):
        return _NoopTransaction()


class _NoopTransaction:
    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return None


class FakeClosedUnitOfWorkFactory:
    """Фабрика фейковых единиц работы закрытого отчёта."""

    def __init__(self, store: FakeClosedStore | None = None) -> None:
        self.store = store or FakeClosedStore()

    def create(self) -> FakeClosedUnitOfWork:
        return FakeClosedUnitOfWork(self.store)


class FakeClosedElma:
    """``ElmaClosedReportPort`` + ``ElmaAnalyticsPort`` для закрытого отчёта."""

    def __init__(
        self,
        *,
        deals: Sequence[Deal] = (),
        tasks: Sequence[CrmTask] = (),
        contracts: Sequence[Contract] = (),
        offers: Sequence[Offer] = (),
        addendums: Sequence[Addendum] = (),
        users: Sequence[User] = (),
        companies: Sequence[Company] = (),
        statuses: dict[str, dict[int, str]] | None = None,
    ) -> None:
        self._deals = list(deals)
        self._tasks = list(tasks)
        self._contracts = list(contracts)
        self._offers = list(offers)
        self._addendums = list(addendums)
        self._users = list(users)
        self._companies = list(companies)
        self._statuses = statuses or {}
        self.closed_deal_calls: list[tuple[str, str]] = []
        self.state_calls: list[dict[str, Any]] = []

    async def fetch_closed_deals(self, period_start_iso: str, period_end_iso: str) -> Sequence[Deal]:
        self.closed_deal_calls.append((period_start_iso, period_end_iso))
        return list(self._deals)

    async def fetch_closed_tasks(self, template_ns_and_code: str) -> Sequence[CrmTask]:
        return [task for task in self._tasks if task.template == template_ns_and_code]

    async def fetch_addendums(self, statuses) -> Sequence[Addendum]:
        return list(self._addendums)

    async def ensure_state_element(self, namespace, app_code, external_id, context) -> str:
        self.state_calls.append(dict(context))
        return "state-1"

    async def fetch_deals(self) -> Sequence[Deal]:
        return list(self._deals)

    async def fetch_companies(self) -> Sequence[Company]:
        return list(self._companies)

    async def fetch_users(self) -> Sequence[User]:
        return list(self._users)

    async def fetch_lead_statuses(self) -> dict[int, str]:
        return {}

    async def fetch_contract_statuses(self, app_code: str) -> dict[int, str]:
        return dict(self._statuses.get(app_code, {}))

    async def fetch_tasks(
        self,
        template_ns_and_code: str,
        *,
        window_start: datetime,
        window_end: datetime | None = None,
        closed: bool,
    ):
        return []

    async def fetch_contracts(self, app_code: str, kind: str, statuses) -> Sequence[Contract]:
        return [contract for contract in self._contracts if contract.kind == kind]

    async def fetch_offers(self, statuses) -> Sequence[Offer]:
        return list(self._offers)


class FakeBudgetFiles:
    """``ClosedBudgetFilePort``: заранее заданные файлы."""

    def __init__(self, files: Mapping[str, bytes] | None = None) -> None:
        self._files = dict(files or {})
        self.downloaded: list[str] = []

    async def fetch_file_meta(self, file_id: str) -> Mapping[str, Any] | None:
        if file_id not in self._files:
            return None
        return {"__name": f"{file_id}.xlsx", "__id": file_id}

    async def fetch_file_link(self, file_id: str) -> str:
        if file_id not in self._files:
            raise RuntimeError("no link")
        return f"https://files.example/{file_id}"

    async def download_file(self, url: str) -> bytes:
        file_id = url.rsplit("/", 1)[-1]
        self.downloaded.append(file_id)
        if file_id not in self._files:
            raise RuntimeError("404")
        return self._files[file_id]


class FakeClosedWebhook:
    """``ClosedWebhookPort``: запоминает вызовы."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str]] = []

    async def trigger_closed(self, url: str, token: str, run_id: str) -> None:
        self.calls.append((url, token, run_id))


class FakeState:
    """``ClosedStatePort``: запоминает обновления состояния."""

    def __init__(self) -> None:
        self.updates: list[dict[str, Any]] = []

    async def update_state(self, state: Mapping[str, Any]) -> None:
        self.updates.append(dict(state))


def build_closed_deal(
    deal_id: str = "deal-1",
    *,
    name: str = "Закрытая сделка",
    owner_id: str = "u1",
    amount_cents: int | None = 100_000_000,
    status_changed_at: datetime | None = None,
    project_budget_ids: tuple[str, ...] = (),
) -> Deal:
    """Сделка для теста закрытого отчёта."""
    return Deal(
        deal_id=deal_id,
        name=name,
        url=f"https://elma.example/_clients/_leads(p:item/_clients/_leads/{deal_id})",
        status_code="closed_success",
        status_name="Закрыта успешно",
        amount_cents=amount_cents,
        owner_id=owner_id,
        company_ids=("company-1",),
        created_at=datetime(2026, 1, 10, tzinfo=timezone.utc),
        status_changed_at=status_changed_at
        or datetime(2026, 11, 20, 10, 0, tzinfo=timezone.utc),
        project_budget_ids=project_budget_ids,
    )


def build_closed_task(
    task_id: str = "task-1",
    *,
    deal_id: str | None = "deal-1",
    state: str = "closed",
    template: str = "_clients._leads:_call",
    performer_ids: tuple[str, ...] = ("u1",),
) -> CrmTask:
    """Задача для теста закрытого отчёта."""
    return CrmTask(
        task_id=task_id,
        name=f"Задача {task_id}",
        template=template,
        state=state,
        performer_id=performer_ids[0] if performer_ids else None,
        performer_ids=performer_ids,
        updated_at=datetime(2026, 11, 20, 10, 0, tzinfo=timezone.utc),
        deal_id=deal_id,
    )


def build_closed_contract(
    contract_id: str = "contract-1",
    *,
    kind: str = "outgoing_contract",
    deal_ids: tuple[str, ...] = ("deal-1",),
    amount_cents: int = 50_000_000,
) -> Contract:
    """Договор для теста закрытого отчёта."""
    return Contract(
        contract_id=contract_id,
        name=f"Договор {contract_id}",
        kind=kind,
        status_name="Согласован",
        amount_cents=amount_cents,
        number="№1",
        date=datetime(2026, 11, 1, tzinfo=timezone.utc),
        deal_ids=deal_ids,
    )


def build_closed_offer(
    offer_id: str = "offer-1",
    *,
    deal_ids: tuple[str, ...] = ("deal-1",),
) -> Offer:
    """КП для теста закрытого отчёта."""
    return Offer(
        offer_id=offer_id,
        name=f"КП {offer_id}",
        status_name="Согласован",
        created_at=datetime(2026, 10, 1, tzinfo=timezone.utc),
        deal_ids=deal_ids,
    )


def build_closed_addendum(
    addendum_id: str = "addendum-1",
    *,
    contract_ids: tuple[str, ...] = ("contract-1",),
) -> Addendum:
    """Доп. соглашение для теста закрытого отчёта."""
    return Addendum(
        addendum_id=addendum_id,
        name=f"Доп. соглашение {addendum_id}",
        status_name="Подписан",
        number="№2",
        date=datetime(2026, 11, 10, tzinfo=timezone.utc),
        contract_ids=contract_ids,
    )


def build_closed_user(user_id: str = "u1", name: str = "Иванов Иван") -> User:
    """Пользователь для теста закрытого отчёта."""
    return User(user_id=user_id, name=name, email=f"{user_id}@example.com")


__all__ = [
    "FakeBudgetFiles",
    "FakeClosedElma",
    "FakeClosedRepository",
    "FakeClosedStore",
    "FakeClosedUnitOfWorkFactory",
    "FakeClosedWebhook",
    "FakeState",
    "build_closed_addendum",
    "build_closed_contract",
    "build_closed_deal",
    "build_closed_offer",
    "build_closed_task",
    "build_closed_user",
]
