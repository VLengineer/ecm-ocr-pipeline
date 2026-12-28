"""Use case подготовки отчёта по проектам ``POST /runs/{run_id}/prepare``.

Выгружает из ELMA365 проекты, планы, элементы планов, проектные задачи,
процессы ТП, документы и справочники; собирает детерминированный отчёт
(категории ``tc``/``other``, длительности/медианы, сравнение с похожими)
и пакеты фактов для LLM по активным проектам (статусы 1/2). Завершённые
(статус 3) попадают в ``completed`` без пакета. Отчёт сохраняется в прогоне
(``state`` остаётся ``forming``), пакеты — в ``analytics_project_items``.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timezone

from app.domain.errors import ConflictError, NotFoundError
from app.domain.models.analytics import (
    Addendum,
    Company,
    Contract,
    Offer,
    PlanElement,
    ProcessInstance,
    Project,
    ProjectDocument,
    ProjectPlan,
    VectorDoc,
)
from app.domain.ports.analytics_ports import (
    AnalyticsUnitOfWorkFactoryPort,
    ClosedBudgetFilePort,
    ElmaAnalyticsPort,
    ElmaProjectReportPort,
    JsonLoggerPort,
)
from app.domain.services.project_report import (
    ProjectFacts,
    STATE_FORMING,
    build_project_report_bundle,
    project_document_ids,
    select_projects_for_category,
)
from app.domain.services.project_scope import (
    CATEGORY_ALL,
    CATEGORY_OTHER,
    CATEGORY_TC,
    TC_APPLICATION_PROCESS,
    TC_APPROVAL_PROCESS,
    TC_PROJECT_PROCESS,
)

#: Приложения договоров ``contract_management`` и их вид в отчёте.
CONTRACT_APPS: tuple[tuple[str, str], ...] = (
    ("outgoing_contract", "outgoing_contract"),
    ("incoming_contract", "incoming_contract"),
)

#: Код приложения КП.
OFFER_APP = "commercial_offer"
#: Код приложения доп. соглашений.
ADDENDUM_APP = "additional_agreements"


def utc_now() -> datetime:
    """Текущее время UTC."""
    return datetime.now(timezone.utc)


class PrepareProjectReportUseCase:
    """Готовит детерминированную часть отчёта по проектам и пакеты LLM."""

    def __init__(
        self,
        *,
        elma: ElmaProjectReportPort,
        elma_common: ElmaAnalyticsPort,
        uow_factory: AnalyticsUnitOfWorkFactoryPort,
        logger: JsonLoggerPort,
        budget_files: ClosedBudgetFilePort | None = None,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self._elma = elma
        self._elma_common = elma_common
        self._uow_factory = uow_factory
        self._logger = logger
        self._budget_files = budget_files
        self._clock = clock

    async def execute(self, run_id: str) -> dict[str, object]:
        """Собирает отчёт по прогону; 404/409 по контракту."""
        run = await self._load_run(run_id)
        categories = _report_categories(run.category)
        moment = self._clock()

        projects = await self._elma.fetch_projects()
        companies = {
            company.company_id: company
            for company in await self._elma_common.fetch_companies()
        }
        users = {
            user.user_id: user
            for user in await self._elma_common.fetch_users()
        }
        activities = await self._elma.fetch_activities()

        selected = _select_projects(
            projects=projects,
            companies=companies,
            activities=activities,
            categories=categories,
            limit=run.limit_per_category,
        )
        selected_ids = {project.project_id for project in selected}

        plans = await self._elma.fetch_project_plans()
        plan_elements = await self._elma.fetch_plan_elements()
        tasks = await self._elma.fetch_project_tasks()
        processes = await self._load_processes(categories)
        documents = await self._load_documents(selected)
        documents = await self._resolve_budget_names(selected, documents)
        vector_docs = await self._load_vector_docs(selected, documents)

        facts = ProjectFacts(
            projects=selected,
            companies=companies,
            activities=dict(activities),
            users=users,
            plans=plans,
            plan_elements=_filter_elements(plan_elements, selected, plans),
            tasks=[task for task in tasks if task.project_id in selected_ids],
            processes=processes,
            documents=documents,
            vector_docs=vector_docs,
        )
        bundle = build_project_report_bundle(
            facts,
            generated_at=moment,
            now=moment,
            categories=categories,
        )
        report = bundle.report
        packages = bundle.packages
        completed_count = sum(
            len(block.get("completed") or ())
            for block in (report.get("categories") or {}).values()
        )
        projects_count = sum(
            int((block.get("stats") or {}).get("projects_total") or 0)
            for block in (report.get("categories") or {}).values()
        )

        async with self._uow_factory.create() as uow:
            async with uow.transaction():
                await uow.project_repository.update_project_run_report(
                    run_id,
                    report,
                )
                await uow.project_repository.insert_project_items(run_id, packages)

        self._logger.info(
            "project_report_prepared",
            run_id=run_id,
            category=run.category,
            projects_total=projects_count,
            completed_total=completed_count,
            packages_total=len(packages),
        )
        return {
            "run_id": run_id,
            "projects_count": projects_count,
            "completed_count": completed_count,
            "projects": [
                {
                    "project_id": item.project_id,
                    "name": item.name,
                    "category": item.category,
                    "package": item.package,
                }
                for item in packages
            ],
        }

    async def _load_run(self, run_id: str):
        async with self._uow_factory.create() as uow:
            run = await uow.project_repository.get_project_run(run_id)
        if run is None:
            raise NotFoundError(f"project report run {run_id} not found")
        if run.state != STATE_FORMING:
            raise ConflictError(
                f"project report run {run_id} is {run.state}, not forming",
            )
        return run

    async def _load_processes(
        self,
        categories: Sequence[str],
    ) -> list[ProcessInstance]:
        """Экземпляры процессов ТП (нужны только для категории ``tc``).

        Три шаблона: заявка (``technologicalConnect``), процесс ТП
        (``tech_connect_process``) и дочерний процесс согласования документа
        (``approvalDocument``) — его активные экземпляры показываются в блоке
        «Дочерние процессы» карточки проекта.
        """
        if CATEGORY_TC not in categories:
            return []
        instances: list[ProcessInstance] = []
        seen: set[str] = set()
        for namespace, code in (
            TC_APPLICATION_PROCESS,
            TC_PROJECT_PROCESS,
            TC_APPROVAL_PROCESS,
        ):
            for instance in await self._elma.fetch_process_instances(
                namespace,
                code,
            ):
                if instance.instance_id in seen:
                    continue
                seen.add(instance.instance_id)
                instances.append(instance)
        return instances

    async def _load_documents(
        self,
        projects: Sequence[Project],
    ) -> list[ProjectDocument]:
        """Документы: generic, договоры, КП, доп. соглашения и все письма.

        Письма грузятся без фильтра по сделке: принадлежность к проекту
        определяется связями документа (проект, договор, письмо), а не общей
        сделкой.
        """
        documents: list[ProjectDocument] = list(
            await self._elma.fetch_generic_documents(),
        )
        for app_code, kind in CONTRACT_APPS:
            statuses = await self._elma_common.fetch_contract_statuses(app_code)
            for contract in await self._elma_common.fetch_contracts(
                app_code,
                kind,
                statuses,
            ):
                documents.append(_contract_document(contract))

        addendum_statuses = await self._elma_common.fetch_contract_statuses(
            ADDENDUM_APP,
        )
        for addendum in await self._elma_common.fetch_addendums(
            addendum_statuses,
        ):
            documents.append(_addendum_document(addendum))

        offer_statuses = await self._elma_common.fetch_contract_statuses(OFFER_APP)
        for offer in await self._elma_common.fetch_offers(offer_statuses):
            documents.append(_offer_document(offer))

        documents.extend(await self._elma.fetch_letters())

        # Бюджетные файлы проектов: id файла + имя (если удалось получить).
        for project in projects:
            for file_id in project.budget_file_ids:
                documents.append(
                    ProjectDocument(
                        document_id=file_id,
                        name=file_id,
                        kind="budget",
                    ),
                )
        return documents

    async def _resolve_budget_names(
        self,
        projects: Sequence[Project],
        documents: list[ProjectDocument],
    ) -> list[ProjectDocument]:
        """Подставляет имена файлов бюджета через ``disk/file`` (best-effort)."""
        if self._budget_files is None:
            return documents
        file_ids: list[str] = []
        for project in projects:
            for file_id in project.budget_file_ids:
                if file_id and file_id not in file_ids:
                    file_ids.append(file_id)
        if not file_ids:
            return documents
        names: dict[str, str] = {}
        for file_id in file_ids:
            try:
                meta = await self._budget_files.fetch_file_meta(file_id)
            except Exception as error:  # noqa: BLE001 — имя файла не критично
                self._logger.warning(
                    "project_report_budget_meta_unavailable",
                    file_id=file_id,
                    error=type(error).__name__,
                )
                continue
            name = str((meta or {}).get("__name") or "").strip()
            if name:
                names[file_id] = name
        if not names:
            return documents
        resolved: list[ProjectDocument] = []
        for document in documents:
            if document.kind == "budget" and document.document_id in names:
                document = ProjectDocument(
                    document_id=document.document_id,
                    name=names[document.document_id],
                    kind=document.kind,
                    direction=document.direction,
                    status_name=document.status_name,
                    number=document.number,
                    subject=document.subject,
                    created_at=document.created_at,
                    date=document.date,
                    deal_ids=document.deal_ids,
                    project_ids=document.project_ids,
                    contract_ids=document.contract_ids,
                    related_ids=document.related_ids,
                    amount_cents=document.amount_cents,
                    url=document.url,
                )
            resolved.append(document)
        return resolved

    async def _load_vector_docs(
        self,
        projects: Sequence[Project],
        documents: Sequence[ProjectDocument],
    ) -> list[VectorDoc]:
        """Тексты документов проектов из векторного хранилища."""
        document_ids: list[str] = []
        for project in projects:
            for document_id in project_document_ids(
                project,
                documents,
                projects=projects,
            ):
                if document_id and document_id not in document_ids:
                    document_ids.append(document_id)
        if not document_ids:
            return []
        async with self._uow_factory.create() as uow:
            vector_docs = await uow.project_vector_repository.fetch_vector_docs(
                document_ids,
            )
        return list(vector_docs)


def _report_categories(category: str) -> list[str]:
    """Категории отчёта по категории прогона."""
    if category == CATEGORY_ALL:
        return [CATEGORY_TC, CATEGORY_OTHER]
    if category in (CATEGORY_TC, CATEGORY_OTHER):
        return [category]
    return [CATEGORY_TC, CATEGORY_OTHER]


def _select_projects(
    *,
    projects: Sequence[Project],
    companies: Mapping[str, Company],
    activities: Mapping[str, str],
    categories: Sequence[str],
    limit: int,
) -> list[Project]:
    """Проекты охвата выбранных категорий (с учётом ``limit`` на категорию)."""
    selected: list[Project] = []
    seen: set[str] = set()
    for category in categories:
        for project in select_projects_for_category(
            projects,
            companies,
            activities,
            category,
            limit=limit,
        ):
            if project.project_id in seen:
                continue
            seen.add(project.project_id)
            selected.append(project)
    return selected


def _filter_elements(
    elements: Sequence[PlanElement],
    projects: Sequence[Project],
    plans: Sequence[ProjectPlan],
) -> list[PlanElement]:
    """Элементы планов только выбранных проектов.

    Учитываются и планы, указанные в полях проекта (``_current_plan``,
    ``_archived_plans``, ``_drafts``), и планы, привязанные к проекту
    через ``_project``/``project``.
    """
    project_ids = {project.project_id for project in projects}
    plan_ids: set[str] = set()
    for project in projects:
        plan_ids.update(project.current_plan_ids)
        plan_ids.update(project.archived_plan_ids)
        plan_ids.update(project.draft_plan_ids)
    for plan in plans:
        if set(plan.project_ids) & project_ids:
            plan_ids.add(plan.plan_id)
    if not plan_ids:
        return []
    return [
        element
        for element in elements
        if element.plan_ids and (set(element.plan_ids) & plan_ids)
    ]


def _contract_document(contract: Contract) -> ProjectDocument:
    """Договор → документ проекта."""
    return ProjectDocument(
        document_id=contract.contract_id,
        name=contract.name,
        kind=contract.kind,
        direction="outgoing" if contract.kind == "outgoing_contract" else "incoming",
        status_name=contract.status_name,
        number=contract.number,
        date=contract.date,
        deal_ids=contract.deal_ids,
        project_ids=contract.project_ids,
        related_ids=contract.related_ids,
        amount_cents=contract.amount_cents,
        url=contract.url,
    )


def _offer_document(offer: Offer) -> ProjectDocument:
    """КП → документ проекта."""
    return ProjectDocument(
        document_id=offer.offer_id,
        name=offer.name,
        kind="offer",
        status_name=offer.status_name,
        created_at=offer.created_at,
        date=offer.created_at,
        deal_ids=offer.deal_ids,
        project_ids=offer.project_ids,
        url=offer.url,
    )


def _addendum_document(addendum: Addendum) -> ProjectDocument:
    """Доп. соглашение → документ проекта."""
    return ProjectDocument(
        document_id=addendum.addendum_id,
        name=addendum.name,
        kind="addendum",
        status_name=addendum.status_name,
        number=addendum.number,
        date=addendum.date,
        contract_ids=addendum.contract_ids,
        project_ids=addendum.project_ids,
        related_ids=addendum.related_ids,
        url=addendum.url,
    )


__all__ = [
    "ADDENDUM_APP",
    "CONTRACT_APPS",
    "OFFER_APP",
    "PrepareProjectReportUseCase",
]
