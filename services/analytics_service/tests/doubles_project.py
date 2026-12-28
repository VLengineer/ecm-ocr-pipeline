"""Тестовые двойники отчёта по проектам (в памяти)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from typing import Any

from app.domain.models.analytics import (
    Company,
    Contract,
    Offer,
    PlanElement,
    ProcessInstance,
    Project,
    ProjectDocument,
    ProjectPlan,
    ProjectReportItem,
    ProjectRun,
    ProjectTask,
    User,
    VectorDoc,
)


class FakeProjectStore:
    """Общее состояние фейков отчёта по проектам."""

    def __init__(self) -> None:
        self.runs: dict[str, ProjectRun] = {}
        self.items: dict[str, dict[str, ProjectReportItem]] = {}
        self.vector_docs: dict[str, VectorDoc] = {}
        self.now = datetime(2026, 12, 17, 10, 0, tzinfo=timezone.utc)


class FakeProjectRepository:
    """``ProjectRunRepositoryPort`` в памяти."""

    def __init__(self, store: FakeProjectStore) -> None:
        self._store = store

    async def find_active_project_run(self) -> ProjectRun | None:
        for run in self._store.runs.values():
            if run.state == "forming":
                return run
        return None

    async def invalidate_active_project_runs(self, reason: str) -> None:
        for run in self._store.runs.values():
            if run.state == "forming":
                run.state = "error"
                run.error = reason

    async def insert_project_run(
        self,
        *,
        run_id: str,
        category: str,
        limit_per_category: int,
        state: str,
    ) -> None:
        now = self._store.now
        self._store.runs[run_id] = ProjectRun(
            run_id=run_id,
            category=category,
            limit_per_category=limit_per_category,
            state=state,
            created_at=now,
            updated_at=now,
        )

    async def get_project_run(self, run_id: str) -> ProjectRun | None:
        return self._store.runs.get(run_id)

    async def get_latest_project_run(
        self,
        categories: Sequence[str],
    ) -> ProjectRun | None:
        allowed = set(categories)
        runs = [run for run in self._store.runs.values() if run.category in allowed]
        if not runs:
            return None
        return max(runs, key=lambda run: run.created_at or self._store.now)

    async def update_project_run_report(
        self,
        run_id: str,
        report: dict[str, Any],
    ) -> bool:
        run = self._store.runs.get(run_id)
        if run is None:
            return False
        run.report = report
        return True

    async def complete_project_run(
        self,
        run_id: str,
        *,
        report: dict[str, Any],
        ai_status: str,
        ai_error: str | None,
        model: str | None,
    ) -> bool:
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

    async def fail_project_run(self, run_id: str, error: str) -> bool:
        run = self._store.runs.get(run_id)
        if run is None:
            return False
        run.state = "error"
        run.error = error
        return True

    async def insert_project_items(
        self,
        run_id: str,
        items: Sequence[ProjectReportItem],
    ) -> None:
        rows = self._store.items.setdefault(run_id, {})
        for item in items:
            rows[item.project_id] = item

    async def save_project_summary(
        self,
        run_id: str,
        project_id: str,
        *,
        summary: dict[str, Any] | None,
        summary_status: str,
        summary_error: str | None,
        summary_model: str | None,
    ) -> bool:
        item = self._store.items.get(run_id, {}).get(project_id)
        if item is None:
            return False
        item.summary = summary
        item.summary_status = summary_status
        item.summary_error = summary_error
        item.summary_model = summary_model
        return True

    async def list_project_items(self, run_id: str) -> list[ProjectReportItem]:
        return list(self._store.items.get(run_id, {}).values())

    async def delete_project_retention(self, cutoff: datetime) -> None:
        self._store.runs = {
            run_id: run
            for run_id, run in self._store.runs.items()
            if run.created_at is None or run.created_at >= cutoff
        }


class FakeProjectVectorRepository:
    """``ProjectVectorPort`` в памяти: тексты задаются заранее."""

    def __init__(self, store: FakeProjectStore) -> None:
        self._store = store
        self.requested: list[list[str]] = []

    async def fetch_vector_docs(self, document_ids: Sequence[str]) -> list[VectorDoc]:
        requested = [str(item) for item in document_ids]
        self.requested.append(requested)
        return [
            self._store.vector_docs[document_id]
            for document_id in requested
            if document_id in self._store.vector_docs
        ]


class FakeProjectUnitOfWork:
    """Единица работы с репозиториями отчёта по проектам."""

    def __init__(self, store: FakeProjectStore) -> None:
        self._store = store
        self.project_repository = FakeProjectRepository(store)
        self.project_vector_repository = FakeProjectVectorRepository(store)

    async def __aenter__(self) -> "FakeProjectUnitOfWork":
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


class FakeProjectUnitOfWorkFactory:
    """Фабрика фейковых единиц работы отчёта по проектам."""

    def __init__(self, store: FakeProjectStore | None = None) -> None:
        self.store = store or FakeProjectStore()

    def create(self) -> FakeProjectUnitOfWork:
        return FakeProjectUnitOfWork(self.store)


class FakeProjectElma:
    """``ElmaProjectReportPort`` + общие методы ``ElmaAnalyticsPort``."""

    def __init__(
        self,
        *,
        projects: Sequence[Project] = (),
        companies: Sequence[Company] = (),
        users: Sequence[User] = (),
        activities: Mapping[str, str] | None = None,
        plans: Sequence[ProjectPlan] = (),
        plan_elements: Sequence[PlanElement] = (),
        tasks: Sequence[ProjectTask] = (),
        processes: Sequence[ProcessInstance] = (),
        documents: Sequence[ProjectDocument] = (),
        contracts: Sequence[Contract] = (),
        offers: Sequence[Offer] = (),
        addendums: Sequence[Any] = (),
        letters: Sequence[ProjectDocument] = (),
        vector_docs: Sequence[VectorDoc] = (),
    ) -> None:
        self._projects = list(projects)
        self._companies = list(companies)
        self._users = list(users)
        self._activities = dict(activities or {})
        self._plans = list(plans)
        self._plan_elements = list(plan_elements)
        self._tasks = list(tasks)
        self._processes = list(processes)
        self._documents = list(documents)
        self._contracts = list(contracts)
        self._offers = list(offers)
        self._addendums = list(addendums)
        self._letters = list(letters)
        self.vector_docs = list(vector_docs)
        self.process_calls: list[tuple[str, str]] = []
        self.letter_calls: list[tuple[str, ...] | None] = []

    async def fetch_projects(self) -> Sequence[Project]:
        return list(self._projects)

    async def fetch_project_plans(self) -> Sequence[ProjectPlan]:
        return list(self._plans)

    async def fetch_plan_elements(self) -> Sequence[PlanElement]:
        return list(self._plan_elements)

    async def fetch_project_tasks(self) -> Sequence[ProjectTask]:
        return list(self._tasks)

    async def fetch_activities(self) -> Mapping[str, str]:
        return dict(self._activities)

    async def fetch_process_instances(
        self,
        namespace: str,
        code: str,
    ) -> Sequence[ProcessInstance]:
        self.process_calls.append((namespace, code))
        return [item for item in self._processes if item.kind == code]

    async def fetch_generic_documents(self) -> Sequence[ProjectDocument]:
        return list(self._documents)

    async def fetch_letters(
        self,
        deal_ids: Sequence[str] | None = None,
    ) -> Sequence[ProjectDocument]:
        self.letter_calls.append(
            None if deal_ids is None else tuple(deal_ids),
        )
        return list(self._letters)

    # ── ElmaAnalyticsPort ──

    async def fetch_deals(self):
        return []

    async def fetch_companies(self) -> Sequence[Company]:
        return list(self._companies)

    async def fetch_users(self) -> Sequence[User]:
        return list(self._users)

    async def fetch_lead_statuses(self) -> dict[int, str]:
        return {}

    async def fetch_contract_statuses(self, app_code: str) -> dict[int, str]:
        return {}

    async def fetch_tasks(
        self,
        template_ns_and_code,
        *,
        window_start,
        window_end=None,
        closed,
    ):
        return []

    async def fetch_contracts(self, app_code, kind, statuses) -> Sequence[Contract]:
        return [item for item in self._contracts if item.kind == kind]

    async def fetch_offers(self, statuses) -> Sequence[Offer]:
        return list(self._offers)

    async def fetch_addendums(self, statuses):
        return list(self._addendums)


class FakeProjectWebhook:
    """``ProjectWebhookPort``: запоминает вызовы."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str]] = []

    async def trigger_project(self, url: str, token: str, run_id: str) -> None:
        self.calls.append((url, token, run_id))


_DEFAULT_CREATED = datetime(2026, 6, 1, tzinfo=timezone.utc)
_DEFAULT_START = datetime(2026, 7, 1, tzinfo=timezone.utc)


def build_project(
    project_id: str = "p1",
    *,
    name: str = "Проект",
    status_code: int = 2,
    manager_id: str | None = "u1",
    activity_ids: tuple[str, ...] = ("act-tp",),
    activity_names: tuple[str, ...] = (),
    counterparty_ids: tuple[str, ...] = ("c-ind",),
    created_at: datetime | None = _DEFAULT_CREATED,
    start_date: datetime | None = _DEFAULT_START,
    current_plan_ids: tuple[str, ...] = (),
    deal_ids: tuple[str, ...] = (),
    generic_document_ids: tuple[str, ...] = (),
    incoming_contract_ids: tuple[str, ...] = (),
    outgoing_contract_ids: tuple[str, ...] = (),
    budget_file_ids: tuple[str, ...] = (),
    tech_application_ids: tuple[str, ...] = (),
) -> Project:
    """Проект для теста отчёта."""
    return Project(
        project_id=project_id,
        name=name,
        url=f"https://elma.example/_project_management/_project(p:item/_project_management/_project/{project_id})",
        status_code=status_code,
        status_name={1: "Черновик", 2: "Текущий", 3: "Завершен"}.get(status_code, ""),
        stage_name={1: "Черновик", 2: "В работе", 3: "Архив"}.get(status_code),
        manager_ids=(manager_id,) if manager_id else (),
        activity_ids=activity_ids,
        activity_names=activity_names,
        counterparty_ids=counterparty_ids,
        created_at=created_at,
        start_date=start_date,
        end_date=datetime(2026, 12, 31, tzinfo=timezone.utc),
        updated_at=datetime(2026, 12, 10, tzinfo=timezone.utc),
        current_plan_ids=current_plan_ids,
        deal_ids=deal_ids,
        generic_document_ids=generic_document_ids,
        incoming_contract_ids=incoming_contract_ids,
        outgoing_contract_ids=outgoing_contract_ids,
        budget_file_ids=budget_file_ids,
        tech_connection_application_ids=tech_application_ids,
    )


def build_company(
    company_id: str = "c-ind",
    *,
    name: str = "Иванов Иван Иванович",
    is_individual: bool = True,
) -> Company:
    """Контрагент для теста отчёта."""
    return Company(
        company_id=company_id,
        name=name,
        legal_form="Физическое лицо" if is_individual else "ООО",
        is_individual=is_individual,
    )


def build_user(user_id: str = "u1", name: str = "Петров Пётр") -> User:
    """Пользователь для теста отчёта."""
    return User(user_id=user_id, name=name, email=f"{user_id}@example.com")


def build_plan(plan_id: str = "plan-1", project_id: str = "p1") -> ProjectPlan:
    """План проекта для теста."""
    return ProjectPlan(plan_id=plan_id, name="План", project_ids=(project_id,))


def build_element(
    element_id: str = "el-1",
    *,
    plan_id: str = "plan-1",
    name: str = "Этап 1",
    progress: float = 0.0,
    start_date: datetime | None = None,
    end_date: datetime | None = None,
) -> PlanElement:
    """Элемент плана для теста."""
    return PlanElement(
        element_id=element_id,
        name=name,
        plan_ids=(plan_id,),
        progress=progress,
        start_date=start_date or datetime(2026, 10, 1, tzinfo=timezone.utc),
        end_date=end_date or datetime(2026, 12, 31, tzinfo=timezone.utc),
    )


def build_project_task(
    task_id: str = "t1",
    *,
    project_id: str = "p1",
    status_code: int = 2,
    end_date: datetime | None = None,
    name: str = "Задача проекта",
) -> ProjectTask:
    """Проектная задача для теста."""
    return ProjectTask(
        task_id=task_id,
        name=name,
        project_id=project_id,
        status_code=status_code,
        end_date=end_date,
    )


def build_process(
    instance_id: str = "proc-1",
    *,
    kind: str = "tech_connect_process",
    state: str = "exec",
    project_ids: tuple[str, ...] = ("p1",),
    created_at: datetime | None = None,
    current_step: str | None = "Выполнить СМР и ПНР",
    current_step_since: datetime | None = None,
    name: str = "",
    parent_id: str | None = None,
    history_tail: Sequence[Mapping[str, Any]] | None = None,
    open_tasks: Sequence[Mapping[str, Any]] | None = None,
    tasks: Sequence[Mapping[str, Any]] | None = None,
) -> ProcessInstance:
    """Экземпляр процесса для теста.

    ``tasks`` — полный набор задач процесса (закрытые, открытые, отменённые);
    ``open_tasks`` — прежний параметр (если задан, используется как есть);
    по умолчанию — одна ``in_progress`` задача «Согласовать» (обратная
    совместимость старых тестов). ``history_tail`` по умолчанию — один шаг
    с ``current_step``.
    """
    if tasks is not None:
        resolved_tasks = tuple(dict(item) for item in tasks)
    elif open_tasks is not None:
        resolved_tasks = tuple(dict(item) for item in open_tasks)
    else:
        resolved_tasks = (
            {"name": "Согласовать", "state": "in_progress", "due_date": "2026-12-20"},
        )
    if history_tail is not None:
        resolved_history = tuple(dict(item) for item in history_tail)
    elif current_step:
        resolved_history = (
            {
                "type": "user",
                "name": current_step,
                "created_at": current_step_since,
            },
        )
    else:
        resolved_history = ()
    return ProcessInstance(
        instance_id=instance_id,
        kind=kind,
        state=state,
        name=name,
        project_ids=project_ids,
        created_at=created_at or datetime(2026, 8, 1, tzinfo=timezone.utc),
        current_step=current_step,
        current_step_since=current_step_since or datetime(2026, 10, 1, tzinfo=timezone.utc),
        history_tail=resolved_history,
        open_tasks=resolved_tasks,
        parent_id=parent_id,
    )


def build_process_task(
    name: str = "Согласовать",
    *,
    task_id: str | None = None,
    step_name: str | None = None,
    state: str = "in_progress",
    due_date: datetime | None = None,
    created_at: datetime | None = None,
    performers: Sequence[str] = (),
    path: str | None = None,
) -> dict[str, Any]:
    """Задача экземпляра процесса в формате ``ProcessInstance.open_tasks``.

    Поля совпадают с ``elma_client._process_tasks``: ``task_id, name,
    step_name, state, due_date, performers, created_at, updated_at, path``.
    """
    return {
        "task_id": task_id,
        "name": name,
        "step_name": step_name,
        "state": state,
        "due_date": due_date.isoformat() if due_date is not None else None,
        "performers": list(performers),
        "created_at": created_at.isoformat() if created_at is not None else None,
        "updated_at": None,
        "path": path,
    }


def build_generic_document(
    document_id: str = "doc-1",
    *,
    kind: str = "generic",
    direction: str | None = None,
    project_ids: tuple[str, ...] = (),
    deal_ids: tuple[str, ...] = (),
    related_ids: tuple[str, ...] = (),
    contract_ids: tuple[str, ...] = (),
) -> ProjectDocument:
    """Документ проекта для теста (generic, договор, письмо, соглашение)."""
    return ProjectDocument(
        document_id=document_id,
        name=f"Документ {document_id}",
        kind=kind,
        direction=direction,
        project_ids=project_ids,
        deal_ids=deal_ids,
        related_ids=related_ids,
        contract_ids=contract_ids,
    )


def build_vector_doc(
    document_id: str = "doc-1",
    *,
    content: str = "Текст документа",
    doc_kind: str = "generic",
) -> VectorDoc:
    """Текст документа из векторного хранилища для теста."""
    return VectorDoc(document_id=document_id, content=content, doc_kind=doc_kind)


__all__ = [
    "FakeProjectElma",
    "FakeProjectRepository",
    "FakeProjectStore",
    "FakeProjectUnitOfWorkFactory",
    "FakeProjectVectorRepository",
    "FakeProjectWebhook",
    "build_company",
    "build_element",
    "build_generic_document",
    "build_plan",
    "build_process",
    "build_process_task",
    "build_project",
    "build_project_task",
    "build_user",
    "build_vector_doc",
]
