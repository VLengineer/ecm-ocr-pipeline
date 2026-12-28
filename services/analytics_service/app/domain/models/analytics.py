"""Доменные модели analytics_service.

Только данные и их инварианты. Никаких импортов FastAPI, SQLAlchemy или httpx.
Сырые ответы ELMA365 маппятся в эти модели инфраструктурным адаптером.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any


@dataclass(slots=True)
class Company:
    """Компания-контрагент из ``_clients/_companies``."""

    company_id: str
    name: str
    inn: str | None = None
    legal_name: str | None = None
    legal_form: str | None = None
    full_name_individual: str | None = None
    short_name: str | None = None
    is_individual: bool = False


@dataclass(slots=True)
class User:
    """Пользователь ELMA365."""

    user_id: str
    name: str
    email: str | None = None


@dataclass(slots=True)
class Deal:
    """Сделка ``_clients/_leads`` (в охвате active/deferred или closed_success)."""

    deal_id: str
    name: str
    url: str
    status_code: str
    status_name: str
    amount_cents: int | None
    owner_id: str | None
    priority: str | None = None
    company_ids: tuple[str, ...] = ()
    description: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
    last_activity_at: datetime | None = None
    status_id: int | None = None
    status_stage_name: str | None = None
    status_changed_at: datetime | None = None
    project_budget_ids: tuple[str, ...] = ()


@dataclass(slots=True)
class CrmTask:
    """Задача из ``tasks/list``, привязанная к сделке.

    ``performer_id`` — первый исполнитель (историческое поле пакета недельной
    аналитики); ``performer_ids`` — все исполнители (нужны для расчёта вклада).
    ``template`` — ``templateNsAndCode``, ``template_title`` — человеческое имя.
    """

    task_id: str
    name: str
    template: str
    state: str
    due_date: datetime | None = None
    performer_id: str | None = None
    updated_at: datetime | None = None
    description: str = ""
    deal_id: str | None = None
    performer_ids: tuple[str, ...] = ()
    template_title: str | None = None
    created_at: datetime | None = None


@dataclass(slots=True)
class Addendum:
    """Дополнительное соглашение ``contract_management/additional_agreements``.

    Привязка к проекту — полем ``project`` или через договор
    (``incomingContract``/``outgoingContract``); к сделке напрямую не
    привязывается.
    """

    addendum_id: str
    name: str
    status_name: str | None = None
    number: str | None = None
    date: datetime | None = None
    contract_ids: tuple[str, ...] = ()
    project_ids: tuple[str, ...] = ()
    related_ids: tuple[str, ...] = ()
    url: str | None = None


@dataclass(slots=True)
class BudgetInfo:
    """Разобранный бюджет проекта из xlsx-файла ``projectBudget``."""

    amount_cents: int | None
    status: str  # ok | no_file | unparsed
    source_file_name: str | None = None
    source_sheet: str | None = None
    method: str | None = None  # explicit_total | sum_rows


@dataclass(slots=True)
class Contribution:
    """Вклад сотрудника в сделку по завершённым задачам."""

    user_id: str
    user_name: str
    tasks_count: int
    percent: float


@dataclass(slots=True)
class Contract:
    """Договор (исходящий/входящий) из ``contract_management``."""

    contract_id: str
    name: str
    kind: str
    status_name: str | None = None
    amount_cents: int | None = None
    number: str | None = None
    date: datetime | None = None
    deal_ids: tuple[str, ...] = ()
    project_ids: tuple[str, ...] = ()
    related_ids: tuple[str, ...] = ()
    url: str | None = None


@dataclass(slots=True)
class Offer:
    """Коммерческое предложение из ``contract_management``."""

    offer_id: str
    name: str
    status_name: str | None = None
    created_at: datetime | None = None
    deal_ids: tuple[str, ...] = ()
    project_ids: tuple[str, ...] = ()
    url: str | None = None


@dataclass(slots=True)
class RunInfo:
    """Прогон подготовки отчёта ``analytics_runs``."""

    run_id: str
    week_start: date
    window_start: datetime
    window_end: datetime
    status: str
    model: str | None = None
    deals_count: int = 0
    error: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
    completed_at: datetime | None = None


@dataclass(slots=True)
class DealRecord:
    """Строка для вставки в ``analytics_deals`` при подготовке прогона."""

    deal_id: str
    name: str
    status_code: str
    amount_cents: int | None
    owner_id: str | None
    owner_name: str | None
    snapshot: dict[str, Any]


@dataclass(slots=True)
class DealRow:
    """Сделка прогона, прочитанная из БД (snapshot + summary)."""

    deal_id: str
    name: str | None
    status_code: str | None
    amount_cents: int | None
    owner_id: str | None
    owner_name: str | None
    snapshot: dict[str, Any] = field(default_factory=dict)
    summary: dict[str, Any] | None = None
    summary_status: str = "pending"
    summary_error: str | None = None
    summary_model: str | None = None


@dataclass(slots=True)
class WeekSummary:
    """Краткая запись о готовом отчёте для ``GET /weeks``."""

    week_start: date
    generated_at: datetime
    model: str | None
    deals_count: int


@dataclass(slots=True)
class ClosedRun:
    """Прогон отчёта по успешно закрытым сделкам (``analytics_closed_runs``)."""

    run_id: str
    period_from: date
    period_to: date
    period_key: str
    state: str  # forming | ready | error
    report: dict[str, Any] | None = None
    model: str | None = None
    error: str | None = None
    ai_status: str = "pending"  # pending | ok | error | skipped
    ai_error: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
    completed_at: datetime | None = None


@dataclass(slots=True)
class ClosedReportState:
    """Состояние отчёта для элемента системного приложения ELMA."""

    state: str
    period_from: str
    period_to: str
    run_id: str
    error: str = ""
    ai_status: str = "pending"


@dataclass(slots=True)
class ClosedDealPackage:
    """Сделка закрытого отчёта: пакет фактов для LLM и его выжимка."""

    deal_id: str
    name: str | None
    package: dict[str, Any]
    summary: dict[str, Any] | None = None
    summary_status: str = "pending"
    summary_error: str | None = None
    summary_model: str | None = None


@dataclass(slots=True)
class FileMeta:
    """Метаданные файла ELMA365 (``disk/file``)."""

    file_id: str
    name: str
    hash: str | None = None


@dataclass(slots=True)
class Project:
    """Проект ``_project_management/_project``.

    ``status_code`` — ``__status.status`` (1 Черновик, 2 Текущий, 3 Завершен,
    6 Ведение сделки, 7 Закрыто (неуспех)). ``is_individual`` — хотя бы один
    контрагент проекта является физлицом (``subjectLegalForm == true``).
    """

    project_id: str
    name: str
    url: str
    status_code: int | None = None
    status_name: str = ""
    stage_id: str | None = None
    stage_name: str | None = None
    manager_ids: tuple[str, ...] = ()
    activity_ids: tuple[str, ...] = ()
    activity_names: tuple[str, ...] = ()
    counterparty_ids: tuple[str, ...] = ()
    created_at: datetime | None = None
    start_date: datetime | None = None
    end_date: datetime | None = None
    updated_at: datetime | None = None
    current_plan_ids: tuple[str, ...] = ()
    archived_plan_ids: tuple[str, ...] = ()
    draft_plan_ids: tuple[str, ...] = ()
    deal_ids: tuple[str, ...] = ()
    generic_document_ids: tuple[str, ...] = ()
    incoming_contract_ids: tuple[str, ...] = ()
    outgoing_contract_ids: tuple[str, ...] = ()
    budget_file_ids: tuple[str, ...] = ()
    tech_connection_application_ids: tuple[str, ...] = ()
    is_individual: bool = False
    completion_percentage: float | None = None


@dataclass(slots=True)
class ProjectPlan:
    """План проекта ``_project_management/_project_plan``."""

    plan_id: str
    name: str
    project_ids: tuple[str, ...] = ()
    status_code: int | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


@dataclass(slots=True)
class PlanElement:
    """Элемент плана проекта ``_project_management/_project_plan_element``.

    В ELMA365 у элементов НЕТ полей ``_start_date_fact``/``_end_date_fact``:
    их запрос обнуляет выборку (проверено на контуре).
    """

    element_id: str
    name: str
    plan_ids: tuple[str, ...] = ()
    element_type: str | None = None
    progress: float | None = None
    start_date: datetime | None = None
    end_date: datetime | None = None
    start_date_estimated: datetime | None = None
    end_date_estimated: datetime | None = None
    task_ids: tuple[str, ...] = ()
    responsible_ids: tuple[str, ...] = ()
    parent_id: str | None = None
    duration: float | None = None
    unscheduled: bool = False
    created_at: datetime | None = None
    updated_at: datetime | None = None


@dataclass(slots=True)
class ProjectTask:
    """Проектная задача ``_project_management/_project_task``.

    ``status_code`` — ``__status.status`` (1 Черновик, 2 В работе,
    3 Выполнена, 4 Отменена, 5 В архиве, 6 Контроль).
    """

    task_id: str
    name: str
    project_id: str | None = None
    status_code: int | None = None
    status_name: str = ""
    start_date: datetime | None = None
    end_date: datetime | None = None
    start_date_fact: datetime | None = None
    end_date_fact: datetime | None = None
    progress: float | None = None
    responsible_ids: tuple[str, ...] = ()
    parent_task_id: str | None = None
    task_type: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


@dataclass(slots=True)
class ProcessInstance:
    """Экземпляр бизнес-процесса ТП (заявка, процесс ТП или дочерний).

    ``kind`` — ``technologicalConnect`` (заявка), ``tech_connect_process``
    (процесс ТП), ``approvalDocument`` (дочерний процесс согласования).
    ``current_step``/``current_step_since`` — последний шаг ``__flowHistory.flow``
    с непустым именем и датой (безымянные служебные шаги вроде ``gateway``
    текущий шаг не затирают). ``open_tasks`` — нормализованные задачи
    экземпляра: ``task_id, name, step_name, state, due_date, performers,
    created_at, updated_at, path``. ``parent_id`` — ``__parent.id`` (у
    дочернего процесса — id экземпляра заявки).
    """

    instance_id: str
    kind: str
    state: str
    name: str = ""
    project_ids: tuple[str, ...] = ()
    created_at: datetime | None = None
    updated_at: datetime | None = None
    current_step: str | None = None
    current_step_since: datetime | None = None
    history_tail: tuple[dict[str, Any], ...] = ()
    open_tasks: tuple[dict[str, Any], ...] = ()
    parent_id: str | None = None


@dataclass(slots=True)
class ProjectDocument:
    """Документ проекта: generic, договор, КП, доп. соглашение, письмо, бюджет.

    ``kind`` — ``generic`` | ``incoming_contract`` | ``outgoing_contract`` |
    ``offer`` | ``addendum`` | ``letter`` | ``budget``.
    """

    document_id: str
    name: str
    kind: str
    direction: str | None = None
    status_name: str | None = None
    number: str | None = None
    subject: str | None = None
    date: datetime | None = None
    created_at: datetime | None = None
    deal_ids: tuple[str, ...] = ()
    project_ids: tuple[str, ...] = ()
    contract_ids: tuple[str, ...] = ()
    related_ids: tuple[str, ...] = ()
    amount_cents: int | None = None
    url: str | None = None


@dataclass(slots=True)
class VectorDoc:
    """Текст документа из векторного хранилища (``document_vector_store``)."""

    document_id: str
    content: str = ""
    doc_kind: str | None = None
    name: str | None = None


@dataclass(slots=True)
class ProjectRun:
    """Прогон отчёта по проектам (``analytics_project_runs``)."""

    run_id: str
    category: str  # tc | other | all
    limit_per_category: int
    state: str  # forming | ready | error
    report: dict[str, Any] | None = None
    model: str | None = None
    error: str | None = None
    ai_status: str = "pending"  # pending | ok | error | skipped
    ai_error: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
    completed_at: datetime | None = None


@dataclass(slots=True)
class ProjectReportItem:
    """Активный проект прогона: пакет фактов для LLM и его выжимка."""

    project_id: str
    category: str
    name: str | None
    package: dict[str, Any]
    summary: dict[str, Any] | None = None
    summary_status: str = "pending"
    summary_error: str | None = None
    summary_model: str | None = None
