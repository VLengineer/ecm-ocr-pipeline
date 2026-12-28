"""Тестовые двойники портов analytics_service.

Всё в памяти: use case и API тестируются без PostgreSQL, сети и ELMA365.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from datetime import date, datetime, timezone
from typing import Any

from app.domain.models.analytics import (
    Company,
    Contract,
    CrmTask,
    Deal,
    DealRecord,
    DealRow,
    Offer,
    RunInfo,
    User,
    WeekSummary,
)


class FakeRepository:
    """Хранилище прогонов/сделок/отчётов в памяти."""

    def __init__(self, store: "FakeStore") -> None:
        self._store = store

    async def find_active_run(
        self,
        week_start: date,
        created_after: datetime,
    ) -> RunInfo | None:
        for run in self._store.runs.values():
            if (
                run.week_start == week_start
                and run.status in ("prepared", "in_progress")
                and run.created_at is not None
                and run.created_at >= created_after
            ):
                return run
        return None

    async def find_any_active_run(self, created_after: datetime) -> RunInfo | None:
        for run in self._store.runs.values():
            if (
                run.status in ("prepared", "in_progress")
                and run.created_at is not None
                and run.created_at >= created_after
            ):
                return run
        return None

    async def insert_run(
        self,
        run_id: str,
        week_start: date,
        window_start: datetime,
        window_end: datetime,
        status: str,
    ) -> None:
        now = self._store.now
        self._store.runs[run_id] = RunInfo(
            run_id=run_id,
            week_start=week_start,
            window_start=window_start,
            window_end=window_end,
            status=status,
            created_at=now,
            updated_at=now,
        )

    async def insert_deals(
        self,
        run_id: str,
        deals: Sequence[DealRecord],
    ) -> None:
        rows = self._store.deals.setdefault(run_id, {})
        for record in deals:
            rows[record.deal_id] = DealRow(
                deal_id=record.deal_id,
                name=record.name,
                status_code=record.status_code,
                amount_cents=record.amount_cents,
                owner_id=record.owner_id,
                owner_name=record.owner_name,
                snapshot=record.snapshot,
                summary_status="pending",
            )
        if run_id in self._store.runs:
            self._store.runs[run_id].deals_count = len(rows)

    async def update_run_status(
        self,
        run_id: str,
        status: str,
        *,
        error: str | None = None,
        model: str | None = None,
        completed: bool = False,
        deals_count: int | None = None,
    ) -> None:
        run = self._store.runs.get(run_id)
        if run is None:
            return
        run.status = status
        if error is not None:
            run.error = error
        if model is not None:
            run.model = model
        if deals_count is not None:
            run.deals_count = deals_count
        if completed:
            run.completed_at = self._store.now
        run.updated_at = self._store.now

    async def get_run(self, run_id: str) -> RunInfo | None:
        return self._store.runs.get(run_id)

    async def save_summary(
        self,
        run_id: str,
        deal_id: str,
        summary: dict[str, Any] | None,
        summary_status: str,
        summary_error: str | None,
        summary_model: str | None,
    ) -> bool:
        row = self._store.deals.get(run_id, {}).get(deal_id)
        if row is None:
            return False
        row.summary = summary
        row.summary_status = summary_status
        row.summary_error = summary_error
        row.summary_model = summary_model
        return True

    async def list_deal_rows(self, run_id: str) -> list[DealRow]:
        return list(self._store.deals.get(run_id, {}).values())

    async def upsert_report(
        self,
        *,
        run_id: str,
        week_start: date,
        report: dict[str, Any],
        model: str | None,
        deals_count: int,
        generated_at: datetime,
    ) -> str:
        existing = self._store.reports.get(week_start)
        report_id = existing["report_id"] if existing else f"report-{week_start.isoformat()}"
        self._store.reports[week_start] = {
            "report_id": report_id,
            "run_id": run_id,
            "report": report,
            "model": model,
            "deals_count": deals_count,
            "generated_at": generated_at,
        }
        return report_id

    async def get_report_by_week(self, week_start: date) -> dict[str, Any] | None:
        item = self._store.reports.get(week_start)
        return item["report"] if item else None

    async def get_latest_report(self) -> dict[str, Any] | None:
        if not self._store.reports:
            return None
        latest = max(
            self._store.reports.values(),
            key=lambda item: item["generated_at"],
        )
        return latest["report"]

    async def list_weeks(self) -> list[WeekSummary]:
        return [
            WeekSummary(
                week_start=week,
                generated_at=item["generated_at"],
                model=item["model"],
                deals_count=item["deals_count"],
            )
            for week, item in sorted(
                self._store.reports.items(),
                key=lambda pair: pair[0],
                reverse=True,
            )
        ]

    async def delete_retention(
        self,
        reports_cutoff: datetime,
        runs_cutoff: datetime,
    ) -> None:
        self._store.retention_calls.append((reports_cutoff, runs_cutoff))


class FakeStore:
    """Общее состояние для фабрики фейковых единиц работы."""

    def __init__(self) -> None:
        self.runs: dict[str, RunInfo] = {}
        self.deals: dict[str, dict[str, DealRow]] = {}
        self.reports: dict[date, dict[str, Any]] = {}
        self.retention_calls: list[tuple[datetime, datetime]] = []
        self.now = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)


class FakeUnitOfWork:
    """Единица работы с фейковым репозиторием."""

    def __init__(self, store: FakeStore) -> None:
        self.repository = FakeRepository(store)

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[None]:
        yield

    async def __aenter__(self) -> "FakeUnitOfWork":
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        return None


class FakeUnitOfWorkFactory:
    """Фабрика фейковых единиц работы."""

    def __init__(self, store: FakeStore | None = None) -> None:
        self.store = store or FakeStore()

    def create(self) -> FakeUnitOfWork:
        return FakeUnitOfWork(self.store)


class FakeElma:
    """``ElmaAnalyticsPort`` с заранее заданными данными."""

    def __init__(
        self,
        *,
        deals: Sequence[Deal] = (),
        companies: Sequence[Company] = (),
        users: Sequence[User] = (),
        window_tasks: Sequence[CrmTask] = (),
        open_tasks: Sequence[CrmTask] = (),
        contracts: Sequence[Contract] = (),
        offers: Sequence[Offer] = (),
        lead_statuses: dict[int, str] | None = None,
        contract_statuses: dict[str, dict[int, str]] | None = None,
    ) -> None:
        self._deals = list(deals)
        self._companies = list(companies)
        self._users = list(users)
        self._window_tasks = list(window_tasks)
        self._open_tasks = list(open_tasks)
        self._contracts = list(contracts)
        self._offers = list(offers)
        self._lead_statuses = dict(lead_statuses or {})
        self._contract_statuses = dict(contract_statuses or {})
        self.task_calls: list[tuple[str, bool]] = []

    async def fetch_deals(self) -> Sequence[Deal]:
        return list(self._deals)

    async def fetch_companies(self) -> Sequence[Company]:
        return list(self._companies)

    async def fetch_users(self) -> Sequence[User]:
        return list(self._users)

    async def fetch_lead_statuses(self) -> dict[int, str]:
        return dict(self._lead_statuses)

    async def fetch_contract_statuses(self, app_code: str) -> dict[int, str]:
        return dict(self._contract_statuses.get(app_code, {}))

    async def fetch_tasks(
        self,
        template_ns_and_code: str,
        *,
        window_start: datetime,
        window_end: datetime | None = None,
        closed: bool,
    ) -> Sequence[CrmTask]:
        self.task_calls.append((template_ns_and_code, closed))
        source = self._window_tasks if closed else self._open_tasks
        return [task for task in source if task.template == template_ns_and_code]

    async def fetch_contracts(
        self,
        app_code: str,
        kind: str,
        statuses,
    ) -> Sequence[Contract]:
        return [contract for contract in self._contracts if contract.kind == kind]

    async def fetch_offers(self, statuses) -> Sequence[Offer]:
        return list(self._offers)


class FakeWebhook:
    """``WebhookPort``: запоминает вызов."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    async def trigger(self, url: str, token: str) -> None:
        self.calls.append((url, token))


class RecordingLogger:
    """``JsonLoggerPort``: складывает события."""

    def __init__(self) -> None:
        self.events: list[tuple[str, str, dict[str, Any]]] = []

    def info(self, event: str, **fields: Any) -> None:
        self.events.append(("info", event, fields))

    def warning(self, event: str, **fields: Any) -> None:
        self.events.append(("warning", event, fields))

    def error(self, event: str, **fields: Any) -> None:
        self.events.append(("error", event, fields))

    def debug(self, event: str, **fields: Any) -> None:
        self.events.append(("debug", event, fields))


def dt(text: str) -> datetime:
    """Дата-время UTC из ISO-строки для тестов."""
    return datetime.fromisoformat(text)


def build_deal(
    deal_id: str = "deal-1",
    *,
    name: str = "Сделка",
    status_code: str = "active",
    amount_cents: int | None = 1_000_000,
    owner_id: str = "user-1",
    company_ids: tuple[str, ...] = ("company-1",),
    status_id: int = 11,
) -> Deal:
    """Сделка для теста."""
    return Deal(
        deal_id=deal_id,
        name=name,
        url=f"https://elma.example/_clients/_leads(p:item/_clients/_leads/{deal_id})",
        status_code=status_code,
        status_name={"active": "Активна", "deferred": "Отложен"}.get(
            status_code,
            status_code,
        ),
        amount_cents=amount_cents,
        owner_id=owner_id,
        priority="high",
        company_ids=company_ids,
        description="Описание сделки",
        created_at=dt("2026-11-01T10:00:00+00:00"),
        updated_at=dt("2026-12-10T10:00:00+00:00"),
        last_activity_at=dt("2026-12-09T10:00:00+00:00"),
        status_id=status_id,
    )


def build_company(
    company_id: str = "company-1",
    *,
    name: str = "ООО Ромашка",
    inn: str | None = "7701234567",
    legal_name: str | None = "Общество с ограниченной ответственностью Ромашка",
) -> Company:
    """Компания для теста."""
    return Company(company_id=company_id, name=name, inn=inn, legal_name=legal_name)


def build_task(
    task_id: str = "task-1",
    *,
    deal_id: str | None = "deal-1",
    state: str = "in_progress",
    template: str = "_clients._leads:_call",
    due_date: datetime | None = None,
    updated_at: datetime | None = None,
    description: str = "",
    performer_id: str | None = "user-1",
) -> CrmTask:
    """Задача CRM для теста."""
    return CrmTask(
        task_id=task_id,
        name=f"Задача {task_id}",
        template=template,
        state=state,
        due_date=due_date,
        performer_id=performer_id,
        updated_at=updated_at or dt("2026-12-10T10:00:00+00:00"),
        description=description,
        deal_id=deal_id,
    )


def build_user(user_id: str = "user-1", name: str = "Иван Иванов") -> User:
    """Пользователь для теста."""
    return User(user_id=user_id, name=name, email="ivan@example.com")
