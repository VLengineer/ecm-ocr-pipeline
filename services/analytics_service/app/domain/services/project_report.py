"""Сборка отчёта по проектам ELMA365 и пакетов фактов для LLM.

Отчёт детерминирован: один и тот же набор фактов даёт один и тот же JSON.
ИИ-часть (выжимки по активным проектам и синтез по категориям) накладывается
поверх детерминированной части и не меняет цифры.

Категории:
* ``tc`` — проекты ТП для физлиц (контрагент-физлицо + вид деятельности
  «Технологическое присоединение»);
* ``other`` — остальные проекты охвата.

См. ``services/docs/PROJECT_REPORT_CONTRACT.md``, раздел «Report JSON».
"""

from __future__ import annotations

import statistics
from collections import deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from app.domain.models.analytics import (
    Company,
    PlanElement,
    ProcessInstance,
    Project,
    ProjectDocument,
    ProjectPlan,
    ProjectReportItem,
    ProjectTask,
    User,
    VectorDoc,
)
from app.domain.services.money import cents_to_rub
from app.domain.services.project_scope import (
    ACTIVE_PROCESS_STATES,
    CATEGORY_ALL,
    CATEGORY_OTHER,
    CATEGORY_TC,
    CATEGORY_TITLES,
    DOC_KIND_ADDENDUM,
    DOC_KIND_BUDGET,
    DOC_KIND_GENERIC,
    DOC_KIND_INCOMING_CONTRACT,
    DOC_KIND_LABELS,
    DOC_KIND_LETTER,
    DOC_KIND_OFFER,
    DOC_KIND_OUTGOING_CONTRACT,
    PLAN_MISSING_NOTE,
    PROCESS_NOT_FOUND_NOTE,
    PROJECT_TASK_STATUS_ARCHIVED,
    PROJECT_TASK_STATUS_CANCELLED,
    PROJECT_TASK_STATUS_CONTROL,
    PROJECT_TASK_STATUS_DONE,
    PROJECT_TASK_STATUS_IN_PROGRESS,
    TC_APPLICATION_CODE,
    TC_APPROVAL_CODE,
    TC_PROCESS_CODE,
    activity_group_name,
    activity_names,
    classify_project,
    is_active,
    is_completed,
    is_in_scope,
    is_individual_counterparty,
    project_display_stage,
    project_display_status,
    project_task_status_name,
)
from app.domain.services.tc_process_stages import (
    CHILD_STAGE_NAME,
    MAIN_PROCESS_KINDS,
    SOURCE_APPLICATION,
    SOURCE_CHILD,
    SOURCE_PROCESS,
    STUCK_ERROR_TEXT,
    TASKS_FEED_LIMIT,
    ProcessTask,
    child_process_name,
    is_cancelled_state,
    is_open_state,
    process_note,
    process_risks,
    process_tasks,
    sorted_tasks,
    stage_days as elapsed_stage_days,
    stage_for_open_tasks,
    stage_since_for,
)
from app.domain.services.timestamps import iso_or_none, parse_elma_datetime

#: Статусы прогона/отчёта.
STATE_FORMING = "forming"
STATE_READY = "ready"
STATE_ERROR = "error"

#: Статусы ИИ-части.
AI_PENDING = "pending"
AI_OK = "ok"
AI_ERROR = "error"
AI_SKIPPED = "skipped"

#: Ограничения пакета фактов для LLM.
MAX_NAME_LEN = 300
MAX_TASK_NAME_LEN = 160
MAX_TASKS_FOR_LLM = 30
MAX_PLAN_ELEMENTS_FOR_LLM = 40
MAX_VECTOR_DOCS_FOR_LLM = 10
MAX_VECTOR_TEXT_LEN = 2000
HISTORY_TAIL_LIMIT = 15
MAX_DOCS_PER_TYPE_FOR_LLM = 20
MAX_OPEN_TASKS = 20

#: Минимальный размер группы для сравнения с похожими.
MIN_SIMILAR_GROUP_SIZE = 3

#: Порог «дольше медианы»: days > LONG_STAGE_FACTOR * median.
LONG_STAGE_FACTOR = 2
#: Минимальный размер выборки для пометки «Долго на этапе».
LONG_STAGE_MIN_SAMPLE = 3

#: Основания расчёта длительности этапа.
BASIS_PROCESS = "process"
BASIS_PLAN = "plan"
BASIS_PROJECT_STAGE = "project_stage"

#: Признаки документов в сравнении с похожими (порядок важен).
SIMILAR_DOC_FEATURES: tuple[tuple[str, str], ...] = (
    (DOC_KIND_GENERIC, DOC_KIND_LABELS[DOC_KIND_GENERIC]),
    (DOC_KIND_INCOMING_CONTRACT, DOC_KIND_LABELS[DOC_KIND_INCOMING_CONTRACT]),
    (DOC_KIND_OUTGOING_CONTRACT, DOC_KIND_LABELS[DOC_KIND_OUTGOING_CONTRACT]),
    (DOC_KIND_BUDGET, DOC_KIND_LABELS[DOC_KIND_BUDGET]),
)

#: Признаки этапов в сравнении с похожими (порядок важен).
SIMILAR_STAGE_FEATURES: tuple[tuple[str, str], ...] = (
    ("plan", "План проекта"),
    ("process", "Процесс ТП"),
    ("active_tasks", "Активные задачи"),
)

#: Порог «типично для группы»: признак есть у >= 50% проектов.
SIMILAR_TYPICAL_DENOMINATOR = 2


@dataclass(slots=True)
class ProjectFacts:
    """Все выгруженные факты для сборки отчёта по проектам.

    ``projects`` — уже отобранные проекты охвата (с учётом ``limit`` и
    категории прогона). Остальные списки могут содержать данные по всем
    проектам: сборщик сам отбирает привязанные к проекту записи.
    """

    projects: Sequence[Project]
    companies: Mapping[str, Company]
    activities: Mapping[str, str]
    users: Mapping[str, User]
    plans: Sequence[ProjectPlan] = ()
    plan_elements: Sequence[PlanElement] = ()
    tasks: Sequence[ProjectTask] = ()
    processes: Sequence[ProcessInstance] = ()
    documents: Sequence[ProjectDocument] = ()
    vector_docs: Sequence[VectorDoc] = ()


@dataclass(slots=True)
class ProjectReportBundle:
    """Результат сборки: report JSON и пакеты фактов активных проектов."""

    report: dict[str, Any]
    packages: list[ProjectReportItem]


@dataclass(slots=True)
class _ProjectView:
    """Внутреннее представление проекта: факты + вычисленные блоки."""

    project: Project
    category: str
    activity: list[str]
    manager_id: str | None
    manager_name: str | None
    counterparty_name: str | None
    is_individual: bool
    stage_name: str | None
    plans: list[ProjectPlan]
    plan_status: str | None
    plan_present: bool
    plan_elements: dict[str, Any]
    plan_total: int
    plan_items_raw: list[dict[str, Any]]
    tasks: dict[str, Any]
    tasks_overdue: int
    tasks_total: int
    tasks_items_raw: list[dict[str, Any]]
    process: dict[str, Any]
    process_present: bool
    process_kind: str | None
    documents: dict[str, Any]
    documents_total: int
    documents_compact: dict[str, list[dict[str, Any]]]
    vector_payload: dict[str, Any]
    vector_compact: list[dict[str, Any]]
    similar_group: str
    features: dict[str, bool]
    duration_group: str
    duration_basis: str | None
    duration_days: int | None
    process_stage: str | None = None
    process_stage_since: datetime | None = None
    similar: dict[str, Any] = field(default_factory=dict)
    stage_duration: dict[str, Any] = field(default_factory=dict)
    duration_median: float | None = None
    duration_sample: int = 0
    duration_long: bool = False


def build_project_report(
    facts: ProjectFacts,
    *,
    generated_at: datetime,
    now: datetime | None = None,
    categories: Sequence[str] | None = None,
    errors: Sequence[dict[str, Any]] = (),
) -> dict[str, Any]:
    """Собирает детерминированный report JSON по проектам.

    Args:
        facts: выгруженные проекты и связанные данные.
        generated_at: момент сборки отчёта.
        now: «сейчас» для расчёта длительностей и просрочек (по умолчанию
            равно ``generated_at``).
        categories: категории отчёта (``tc``/``other``); по умолчанию обе.
        errors: ошибки анализа (пробелы данных).
    Returns:
        Report JSON (контракт ``services/docs/PROJECT_REPORT_CONTRACT.md``).
    """
    bundle = build_project_report_bundle(
        facts,
        generated_at=generated_at,
        now=now,
        categories=categories,
        errors=errors,
    )
    return bundle.report


def build_project_report_bundle(
    facts: ProjectFacts,
    *,
    generated_at: datetime,
    now: datetime | None = None,
    categories: Sequence[str] | None = None,
    errors: Sequence[dict[str, Any]] = (),
) -> ProjectReportBundle:
    """Собирает report JSON и пакеты фактов для LLM одним проходом."""
    moment = now or generated_at
    report_categories = _normalize_categories(categories)
    indexes = _indexes(facts)
    category_blocks: dict[str, Any] = {}
    packages: list[ProjectReportItem] = []

    for category in report_categories:
        views = _build_views(facts, indexes, category, moment)
        _apply_similarity(views)
        _apply_durations(views)
        block = _category_block(category, views)
        category_blocks[category] = block
        for view in views:
            if not is_active(view.project):
                continue
            packages.append(
                ProjectReportItem(
                    project_id=view.project.project_id,
                    category=view.category,
                    name=view.project.name,
                    package=_package(view),
                ),
            )

    report: dict[str, Any] = {
        "report_type": "project_reports",
        "generated_at": generated_at.isoformat(),
        "state": STATE_READY,
        "model": None,
        "categories": category_blocks,
        "errors": [dict(item) for item in errors],
    }
    return ProjectReportBundle(report=report, packages=packages)


def build_project_packages(
    facts: ProjectFacts,
    *,
    generated_at: datetime,
    now: datetime | None = None,
    categories: Sequence[str] | None = None,
) -> list[ProjectReportItem]:
    """Только пакеты фактов активных проектов (для тестов и повторного использования)."""
    return build_project_report_bundle(
        facts,
        generated_at=generated_at,
        now=now,
        categories=categories,
    ).packages


# ──────────────────────────────────────────────
# Отбор проектов и связей
# ──────────────────────────────────────────────


def select_projects_for_category(
    projects: Sequence[Project],
    companies: Mapping[str, Company],
    activities: Mapping[str, str],
    category: str,
    limit: int = 0,
) -> list[Project]:
    """Проекты охвата категории с учётом ``limit`` (детерминированно).

    Сортировка — по ``__createdAt`` по убыванию (новые первыми), затем по
    названию и id. ``limit > 0`` обрезает выборку до первых N проектов
    категории (включая и активные, и завершённые, если они попали в срез).
    """
    selected: list[Project] = []
    for project in projects:
        if not is_in_scope(project):
            continue
        if classify_project(project, companies, activities) != category:
            continue
        selected.append(project)
    selected.sort(key=_project_created_sort_key)
    if limit and limit > 0:
        return selected[:limit]
    return selected


def project_document_ids(
    project: Project,
    documents: Sequence[ProjectDocument],
    *,
    projects: Sequence[Project] | None = None,
) -> list[str]:
    """id документов проекта для запроса текстов из векторного хранилища.

    Порядок: явные ссылки проекта (generic, договоры, бюджет), затем
    документы, привязанные к проекту напрямую или по связям между
    документами (без группировки по сделке).
    """
    linked = linked_documents_for_project(project, documents, projects=projects)
    ids: list[str] = []
    for source in (
        project.generic_document_ids,
        project.incoming_contract_ids,
        project.outgoing_contract_ids,
        project.budget_file_ids,
    ):
        for document_id in source:
            if document_id and document_id not in ids:
                ids.append(document_id)
    for document in linked:
        if document.document_id and document.document_id not in ids:
            ids.append(document.document_id)
    return ids


def linked_documents_for_project(
    project: Project,
    documents: Sequence[ProjectDocument],
    *,
    projects: Sequence[Project] | None = None,
) -> list[ProjectDocument]:
    """Документы проекта по проектным привязкам и связям между документами.

    Сделка проекта для группировки не используется: документ попадает в
    проект по полю ``project``, по массивам ссылок карточки проекта или по
    связи с документом, у которого такая привязка есть.
    """
    attribution = attribute_documents_to_projects(
        [project] if projects is None else projects,
        documents,
    )
    return [
        document
        for document in documents
        if project.project_id in attribution.get(document.document_id, ())
    ]


def attribute_documents_to_projects(
    projects: Sequence[Project],
    documents: Sequence[ProjectDocument],
) -> dict[str, set[str]]:
    """id документа → множество id проектов, которым он принадлежит."""
    docs = _DocumentAttribution(projects, documents)
    return docs.resolve()


class _DocumentAttribution:
    """Привязка документов к проектам с приоритетом прямой привязки.

    Прямая привязка документа (``project_ids``) или ссылка из карточки
    проекта имеют приоритет: через связи документа с другими документами
    такой документ не переносится в чужие проекты. Документы без прямой
    привязки наследуют проекты связанных документов (договор → доп.
    соглашение/приложение, письмо → письмо/приложение).
    """

    def __init__(
        self,
        projects: Sequence[Project],
        documents: Sequence[ProjectDocument],
    ) -> None:
        self._docs_by_id = {
            document.document_id: document
            for document in documents
            if document.document_id
        }
        self._direct = self._direct_projects(projects)
        self._neighbors = self._neighbors()

    def _direct_projects(self, projects: Sequence[Project]) -> dict[str, set[str]]:
        direct: dict[str, set[str]] = {}
        for document in self._docs_by_id.values():
            if document.project_ids:
                direct[document.document_id] = set(document.project_ids)
        for project in projects:
            for source in (
                project.generic_document_ids,
                project.incoming_contract_ids,
                project.outgoing_contract_ids,
            ):
                for document_id in source:
                    if document_id in self._docs_by_id:
                        direct.setdefault(document_id, set()).add(project.project_id)
        return direct

    def _neighbors(self) -> dict[str, set[str]]:
        neighbors: dict[str, set[str]] = {}
        for document_id, document in self._docs_by_id.items():
            for related_id in (*document.contract_ids, *document.related_ids):
                if related_id == document_id or related_id not in self._docs_by_id:
                    continue
                neighbors.setdefault(document_id, set()).add(related_id)
                neighbors.setdefault(related_id, set()).add(document_id)
        return neighbors

    def resolve(self) -> dict[str, set[str]]:
        resolved: dict[str, set[str]] = {
            document_id: set(project_ids)
            for document_id, project_ids in self._direct.items()
        }
        queue = deque(resolved)
        while queue:
            current = queue.popleft()
            current_projects = resolved.get(current, set())
            for neighbor in self._neighbors.get(current, ()):
                if neighbor in self._direct:
                    continue
                known = resolved.setdefault(neighbor, set())
                if not current_projects <= known:
                    known.update(current_projects)
                    queue.append(neighbor)
        return resolved


# ──────────────────────────────────────────────
# Вливание ИИ-результатов
# ──────────────────────────────────────────────


def apply_project_ai_results(
    report: Mapping[str, Any],
    summaries: Mapping[str, Mapping[str, Any]] | None = None,
    synthesis: Mapping[str, Any] | None = None,
    model: str | None = None,
    errors: Sequence[dict[str, Any]] = (),
) -> dict[str, Any]:
    """Вливает LLM-выжимки и синтез в детерминированный отчёт.

    Возвращает новый dict (исходный ``report`` не мутируется). В каждый
    активный проект блока ``projects`` добавляется ``ai``; в категорию —
    ``overview``/``key_risks``/``recommendations`` из ``synthesis[category]``,
    пересчитываются ``stats.ai_*`` и ``ai_status`` категории. Завершённые
    проекты (``completed``) остаются без ИИ.
    """
    summary_map = summaries or {}
    synthesis_map = synthesis or {}
    source_categories = report.get("categories")
    categories: dict[str, Any] = {}
    if isinstance(source_categories, Mapping):
        for category, raw_block in source_categories.items():
            if not isinstance(raw_block, Mapping):
                continue
            categories[str(category)] = _apply_category_ai(
                str(category),
                raw_block,
                summary_map,
                synthesis_map,
            )
    result: dict[str, Any] = dict(report)
    result["categories"] = categories
    result["model"] = model or report.get("model")
    cleaned_errors = [dict(item) for item in errors if isinstance(item, Mapping)]
    result["errors"] = cleaned_errors or list(report.get("errors") or ())
    return result


def project_ai_status(report: Mapping[str, Any]) -> str:
    """Итоговый статус ИИ отчёта по активным проектам.

    ``skipped`` — нет активных проектов или ни одной выжимки; ``ok`` — хотя
    бы одна выжимка удалась; ``error`` — все выжимки упали.
    """
    statuses: list[str] = []
    categories = report.get("categories")
    if not isinstance(categories, Mapping):
        return AI_SKIPPED
    for block in categories.values():
        if not isinstance(block, Mapping):
            continue
        for project in block.get("projects") or ():
            if not isinstance(project, Mapping):
                continue
            ai = project.get("ai")
            if isinstance(ai, Mapping):
                statuses.append(str(ai.get("status") or AI_PENDING))
    if not statuses or all(status == AI_PENDING for status in statuses):
        return AI_SKIPPED
    if any(status == AI_OK for status in statuses):
        return AI_OK
    return AI_ERROR


def filter_report_categories(
    report: Mapping[str, Any] | None,
    category: str | None,
) -> dict[str, Any] | None:
    """Оставляет в отчёте только запрошенную категорию.

    ``category`` пустой или ``all`` — отчёт возвращается целиком.
    """
    if report is None:
        return None
    result = dict(report)
    categories = report.get("categories")
    categories_map = dict(categories) if isinstance(categories, Mapping) else {}
    if category and category != CATEGORY_ALL:
        result["categories"] = (
            {category: categories_map[category]} if category in categories_map else {}
        )
    else:
        result["categories"] = categories_map
    return result


def _apply_category_ai(
    category: str,
    raw_block: Mapping[str, Any],
    summaries: Mapping[str, Mapping[str, Any]],
    synthesis: Mapping[str, Any],
) -> dict[str, Any]:
    """ИИ-блоки проектов и синтез одной категории."""
    block = dict(raw_block)
    projects: list[dict[str, Any]] = []
    for raw_project in raw_block.get("projects") or ():
        if not isinstance(raw_project, Mapping):
            continue
        project = dict(raw_project)
        project_id = str(project.get("project_id") or "")
        project["ai"] = _ai_block(summaries.get(project_id))
        projects.append(project)
    block["projects"] = projects
    stats = dict(raw_block.get("stats") or {})
    stats["ai_ok"] = sum(
        1 for project in projects if (project.get("ai") or {}).get("status") == AI_OK
    )
    stats["ai_error"] = sum(
        1 for project in projects if (project.get("ai") or {}).get("status") == AI_ERROR
    )
    stats["ai_pending"] = sum(
        1 for project in projects if (project.get("ai") or {}).get("status") == AI_PENDING
    )
    block["stats"] = stats
    raw_synthesis = synthesis.get(category)
    synthesis_block = raw_synthesis if isinstance(raw_synthesis, Mapping) else {}
    block["overview"] = _text(synthesis_block.get("overview"))
    block["key_risks"] = _str_list(synthesis_block.get("key_risks"))
    block["recommendations"] = _str_list(synthesis_block.get("recommendations"))
    block["ai_status"] = _category_ai_status(projects)
    return block


def _ai_block(summary: Mapping[str, Any] | None) -> dict[str, Any]:
    """Блок ``ai`` проекта по сохранённой выжимке."""
    if not summary or summary.get("status") in (None, AI_PENDING):
        return {
            "status": AI_PENDING,
            "stage": "",
            "stage_assessment": "",
            "summary": "",
            "risks": [],
            "recommendations": [],
            "error": None,
        }
    ok = summary.get("status") == AI_OK and isinstance(summary.get("summary"), Mapping)
    payload = summary.get("summary") if ok else None
    return {
        "status": AI_OK if ok else AI_ERROR,
        "stage": _text(payload.get("stage")) if ok else "",
        "stage_assessment": _text(payload.get("stage_assessment")) if ok else "",
        "summary": _text(payload.get("summary")) if ok else "",
        "risks": _str_list(payload.get("risks")) if ok else [],
        "recommendations": _str_list(payload.get("recommendations")) if ok else [],
        "error": None if ok else _summary_error(summary),
    }


def _category_ai_status(projects: Sequence[Mapping[str, Any]]) -> str:
    """Статус ИИ категории по статусам выжимок проектов."""
    if not projects:
        return AI_SKIPPED
    statuses = [
        str((project.get("ai") or {}).get("status") or AI_PENDING)
        for project in projects
    ]
    if any(status == AI_OK for status in statuses):
        return AI_OK
    if all(status == AI_PENDING for status in statuses):
        return AI_PENDING
    return AI_ERROR


# ──────────────────────────────────────────────
# Индексы и представления проектов
# ──────────────────────────────────────────────


@dataclass(slots=True)
class _Indexes:
    """Предвычисленные индексы фактов по проектам и планам."""

    plans_by_id: dict[str, ProjectPlan]
    plans_by_project: dict[str, list[ProjectPlan]]
    elements_by_plan: dict[str, list[PlanElement]]
    tasks_by_project: dict[str, list[ProjectTask]]
    processes_by_project: dict[str, list[ProcessInstance]]
    processes_by_id: dict[str, ProcessInstance]
    children_by_project: dict[str, list[ProcessInstance]]
    documents_by_id: dict[str, ProjectDocument]
    documents_by_project: dict[str, list[ProjectDocument]]
    vector_by_id: dict[str, VectorDoc]


def _indexes(facts: ProjectFacts) -> _Indexes:
    """Строит индексы фактов для быстрого отбора по проекту."""
    plans_by_id: dict[str, ProjectPlan] = {}
    plans_by_project: dict[str, list[ProjectPlan]] = {}
    for plan in facts.plans:
        plans_by_id[plan.plan_id] = plan
        for project_id in plan.project_ids:
            plans_by_project.setdefault(project_id, []).append(plan)

    elements_by_plan: dict[str, list[PlanElement]] = {}
    for element in facts.plan_elements:
        for plan_id in element.plan_ids:
            elements_by_plan.setdefault(plan_id, []).append(element)

    tasks_by_project: dict[str, list[ProjectTask]] = {}
    for task in facts.tasks:
        if task.project_id:
            tasks_by_project.setdefault(task.project_id, []).append(task)

    processes_by_project: dict[str, list[ProcessInstance]] = {}
    processes_by_id: dict[str, ProcessInstance] = {}
    for instance in facts.processes:
        processes_by_id[instance.instance_id] = instance
        for project_id in instance.project_ids:
            processes_by_project.setdefault(project_id, []).append(instance)

    # Дочерние ``approvalDocument`` привязаны к проекту полем ``project`` ИЛИ
    # через ``__parent.id`` (id экземпляра заявки, у которого проект в
    # ``project_ids`` либо в ``technologicalConnectionApplication`` проекта).
    # Собираем оба пути в один индекс, чтобы отбор по проекту был O(1).
    parent_projects: dict[str, set[str]] = {}
    for project in facts.projects:
        for application_id in project.tech_connection_application_ids:
            if application_id:
                parent_projects.setdefault(application_id, set()).add(
                    project.project_id,
                )
    for instance in facts.processes:
        for project_id in instance.project_ids:
            parent_projects.setdefault(instance.instance_id, set()).add(project_id)
    children_by_project: dict[str, list[ProcessInstance]] = {}
    for instance in facts.processes:
        if instance.kind != TC_APPROVAL_CODE:
            continue
        related = set(instance.project_ids)
        if instance.parent_id:
            related.update(parent_projects.get(instance.parent_id, ()))
        for project_id in related:
            children_by_project.setdefault(project_id, []).append(instance)

    documents_by_id: dict[str, ProjectDocument] = {}
    documents_by_project: dict[str, list[ProjectDocument]] = {}
    for document in facts.documents:
        documents_by_id[document.document_id] = document
    attribution = attribute_documents_to_projects(facts.projects, facts.documents)
    for document in facts.documents:
        for project_id in attribution.get(document.document_id, ()):
            documents_by_project.setdefault(project_id, []).append(document)

    vector_by_id = {
        document.document_id: document
        for document in facts.vector_docs
        if document.document_id
    }
    return _Indexes(
        plans_by_id=plans_by_id,
        plans_by_project=plans_by_project,
        elements_by_plan=elements_by_plan,
        tasks_by_project=tasks_by_project,
        processes_by_project=processes_by_project,
        processes_by_id=processes_by_id,
        children_by_project=children_by_project,
        documents_by_id=documents_by_id,
        documents_by_project=documents_by_project,
        vector_by_id=vector_by_id,
    )


def _normalize_categories(categories: Sequence[str] | None) -> list[str]:
    """Категории отчёта в каноническом порядке (без дублей)."""
    if not categories:
        return [CATEGORY_TC, CATEGORY_OTHER]
    result: list[str] = []
    for category in categories:
        if category in (CATEGORY_TC, CATEGORY_OTHER) and category not in result:
            result.append(category)
    if not result:
        return [CATEGORY_TC, CATEGORY_OTHER]
    result.sort(key=lambda value: 0 if value == CATEGORY_TC else 1)
    return result


def _build_views(
    facts: ProjectFacts,
    indexes: _Indexes,
    category: str,
    now: datetime,
) -> list[_ProjectView]:
    """Представления проектов категории в порядке вывода отчёта."""
    selected: list[Project] = []
    for project in facts.projects:
        if not is_in_scope(project):
            continue
        if classify_project(project, facts.companies, facts.activities) != category:
            continue
        selected.append(project)
    selected.sort(key=_project_created_sort_key)
    return [
        _build_view(project, category, facts, indexes, now)
        for project in selected
    ]


def _build_view(
    project: Project,
    category: str,
    facts: ProjectFacts,
    indexes: _Indexes,
    now: datetime,
) -> _ProjectView:
    """Собирает все детерминированные блоки одного проекта."""
    activity = activity_names(project, facts.activities)
    manager_id = project.manager_ids[0] if project.manager_ids else None
    manager_name = _user_name(manager_id, facts.users)
    counterparty_name = _counterparty_name(project, facts.companies)
    is_individual = is_individual_counterparty(project, facts.companies) or project.is_individual
    stage_name = project_display_stage(project)

    plans, plan_status, plan_present, elements = _project_plans(
        project,
        indexes,
    )
    plan_elements, plan_items_raw, plan_total = _plan_payload(elements, facts.users, now)

    project_tasks = _project_tasks(project, indexes)
    tasks, tasks_items_raw, tasks_overdue, tasks_total = _tasks_payload(
        project_tasks,
        facts.users,
        now,
    )

    process_payload, selected_process = _process_payload(
        project,
        indexes,
        category=category,
        users=facts.users,
        now=now,
    )
    process_present = bool(process_payload.get("present"))

    documents, documents_total, documents_compact = _documents_payload(
        project,
        indexes,
    )
    vector_payload, vector_compact = _vector_payload(project, indexes)

    similar_group = activity_group_name(project, facts.activities)
    process_stage: str | None = None
    process_stage_since: datetime | None = None
    duration_basis: str | None
    duration_ref: datetime | None
    duration_days: int | None = None
    if category == CATEGORY_TC:
        # Для ТП длительность считается по бизнес-этапу: этап определён →
        # `stage_since` (или дата текущего шага, если у задач этапа нет дат);
        # активный процесс без этапа (зависание) → без fallback на план;
        # процесса нет → прежний fallback (план → старт/создание проекта).
        process_stage = process_payload.get("stage")
        process_stage_since = parse_elma_datetime(process_payload.get("stage_since"))
        if process_stage is not None:
            # `stage_since`/`stage_days` уже посчитаны в `_process_payload`
            # (включая fallback на текущий шаг выбранного экземпляра).
            duration_group = process_stage
            duration_basis = BASIS_PROCESS
            duration_ref = process_stage_since
            duration_days = process_payload.get("stage_days")
        elif process_present:
            duration_group = TC_PROCESS_CODE
            duration_basis = BASIS_PROCESS
            duration_ref = None
        else:
            duration_group = TC_PROCESS_CODE
            duration_basis, duration_ref = _duration_reference(
                project,
                None,
                elements,
            )
            if duration_ref is not None:
                duration_days = max(0, int((now - duration_ref).total_seconds() // 86400))
    else:
        duration_group = similar_group
        duration_basis, duration_ref = _duration_reference(
            project,
            selected_process,
            elements,
        )
        if duration_ref is not None:
            duration_days = max(0, int((now - duration_ref).total_seconds() // 86400))

    features = _presence_features(
        project=project,
        plan_present=plan_present,
        process_present=process_present,
        tasks=project_tasks,
        documents=documents,
    )
    return _ProjectView(
        project=project,
        category=category,
        activity=activity,
        manager_id=manager_id,
        manager_name=manager_name,
        counterparty_name=counterparty_name,
        is_individual=is_individual,
        stage_name=stage_name,
        plans=plans,
        plan_status=plan_status,
        plan_present=plan_present,
        plan_elements=plan_elements,
        plan_total=plan_total,
        plan_items_raw=plan_items_raw,
        tasks=tasks,
        tasks_overdue=tasks_overdue,
        tasks_total=tasks_total,
        tasks_items_raw=tasks_items_raw,
        process=process_payload,
        process_present=process_present,
        process_kind=selected_process.kind if selected_process else None,
        process_stage=process_stage,
        process_stage_since=process_stage_since,
        documents=documents,
        documents_total=documents_total,
        documents_compact=documents_compact,
        vector_payload=vector_payload,
        vector_compact=vector_compact,
        similar_group=similar_group,
        features=features,
        duration_group=duration_group,
        duration_basis=duration_basis,
        duration_days=duration_days,
    )


def _project_plans(
    project: Project,
    indexes: _Indexes,
) -> tuple[list[ProjectPlan], str | None, bool, list[PlanElement]]:
    """Планы, статус плана и элементы плана проекта."""
    linked_plans = indexes.plans_by_project.get(project.project_id, [])
    plan_ids: list[str] = []
    for source in (
        project.current_plan_ids,
        project.archived_plan_ids,
        project.draft_plan_ids,
    ):
        for plan_id in source:
            if plan_id and plan_id not in plan_ids:
                plan_ids.append(plan_id)
    for plan in linked_plans:
        if plan.plan_id not in plan_ids:
            plan_ids.append(plan.plan_id)

    plans: list[ProjectPlan] = []
    for plan_id in plan_ids:
        plan = indexes.plans_by_id.get(plan_id)
        if plan is not None:
            plans.append(plan)
    plan_present = bool(plan_ids)
    plan_status: str | None = None
    if plan_present:
        if project.current_plan_ids or any(
            plan.plan_id in project.current_plan_ids for plan in plans
        ):
            plan_status = "current"
        elif project.draft_plan_ids or any(
            plan.plan_id in project.draft_plan_ids for plan in plans
        ):
            plan_status = "draft"
        elif project.archived_plan_ids or any(
            plan.plan_id in project.archived_plan_ids for plan in plans
        ):
            plan_status = "archived"
        else:
            plan_status = "current"

    elements: list[PlanElement] = []
    seen_element_ids: set[str] = set()
    for plan_id in plan_ids:
        for element in indexes.elements_by_plan.get(plan_id, ()):
            if element.element_id in seen_element_ids:
                continue
            seen_element_ids.add(element.element_id)
            elements.append(element)
    elements.sort(key=_plan_element_sort_key)
    return plans, plan_status, plan_present, elements


def _plan_payload(
    elements: Sequence[PlanElement],
    users: Mapping[str, User],
    now: datetime,
) -> tuple[dict[str, Any], list[dict[str, Any]], int]:
    """Блок ``plan_elements`` отчёта и строки для пакета LLM."""
    done = 0
    in_progress = 0
    overdue = 0
    items: list[dict[str, Any]] = []
    raw_items: list[dict[str, Any]] = []
    for element in elements:
        progress = element.progress if element.progress is not None else 0.0
        is_done = progress >= 100
        is_started = 0 < progress < 100
        is_overdue = (
            not is_done
            and element.end_date is not None
            and element.end_date < now
        )
        if is_done:
            done += 1
        elif is_started:
            in_progress += 1
        if is_overdue:
            overdue += 1
        responsible = _user_name(
            element.responsible_ids[0] if element.responsible_ids else None,
            users,
        )
        items.append(
            {
                "id": element.element_id,
                "name": element.name,
                "progress": progress,
                "start_date": iso_or_none(element.start_date),
                "end_date": iso_or_none(element.end_date),
                "start_date_estimated": iso_or_none(element.start_date_estimated),
                "end_date_estimated": iso_or_none(element.end_date_estimated),
                "responsible": responsible,
                "done": is_done,
                "overdue": is_overdue,
            },
        )
        raw_items.append(
            {
                "name": _clip(element.name, MAX_NAME_LEN),
                "progress": progress,
                "start_date": iso_or_none(element.start_date),
                "end_date": iso_or_none(element.end_date),
                "responsible": responsible,
            },
        )
    payload = {
        "total": len(elements),
        "done": done,
        "in_progress": in_progress,
        "overdue": overdue,
        "items": items,
    }
    return payload, raw_items, len(elements)


def _project_tasks(project: Project, indexes: _Indexes) -> list[ProjectTask]:
    """Проектные задачи проекта (детерминированный порядок)."""
    tasks = list(indexes.tasks_by_project.get(project.project_id, ()))
    tasks.sort(key=_task_sort_key)
    return tasks


def _tasks_payload(
    tasks: Sequence[ProjectTask],
    users: Mapping[str, User],
    now: datetime,
) -> tuple[dict[str, Any], list[dict[str, Any]], int, int]:
    """Блок ``tasks`` отчёта и строки для пакета LLM."""
    counts = {
        "total": len(tasks),
        "in_progress": 0,
        "done": 0,
        "cancelled": 0,
        "archived": 0,
        "control": 0,
    }
    overdue = 0
    items: list[dict[str, Any]] = []
    raw_items: list[dict[str, Any]] = []
    terminal = {
        PROJECT_TASK_STATUS_DONE,
        PROJECT_TASK_STATUS_CANCELLED,
        PROJECT_TASK_STATUS_ARCHIVED,
    }
    for task in tasks:
        if task.status_code == PROJECT_TASK_STATUS_IN_PROGRESS:
            counts["in_progress"] += 1
        elif task.status_code == PROJECT_TASK_STATUS_DONE:
            counts["done"] += 1
        elif task.status_code == PROJECT_TASK_STATUS_CANCELLED:
            counts["cancelled"] += 1
        elif task.status_code == PROJECT_TASK_STATUS_ARCHIVED:
            counts["archived"] += 1
        elif task.status_code == PROJECT_TASK_STATUS_CONTROL:
            counts["control"] += 1
        is_overdue = (
            task.end_date is not None
            and task.end_date < now
            and task.status_code not in terminal
            and task.end_date_fact is None
        )
        if is_overdue:
            overdue += 1
        responsible = _user_name(
            task.responsible_ids[0] if task.responsible_ids else None,
            users,
        )
        items.append(
            {
                "id": task.task_id,
                "name": task.name,
                "status_name": project_task_status_name(task),
                "responsible": responsible,
                "start_date": iso_or_none(task.start_date),
                "end_date": iso_or_none(task.end_date),
                "end_date_fact": iso_or_none(task.end_date_fact),
                "progress": task.progress,
            },
        )
        raw_items.append(
            {
                "name": _clip(task.name, MAX_TASK_NAME_LEN),
                "status": project_task_status_name(task),
                "start_date": iso_or_none(task.start_date),
                "end_date": iso_or_none(task.end_date),
                "end_date_fact": iso_or_none(task.end_date_fact),
                "overdue": is_overdue,
                "responsible": responsible,
            },
        )
    payload: dict[str, Any] = {
        "total": counts["total"],
        "in_progress": counts["in_progress"],
        "done": counts["done"],
        "cancelled": counts["cancelled"],
        "archived": counts["archived"],
        "control": counts["control"],
        "overdue": overdue,
        "items": items,
    }
    return payload, raw_items, overdue, counts["total"]


def _process_payload(
    project: Project,
    indexes: _Indexes,
    *,
    category: str = CATEGORY_TC,
    users: Mapping[str, User],
    now: datetime,
) -> tuple[dict[str, Any], ProcessInstance | None]:
    """Блок ``process`` проекта.

    Для ``other`` — прежняя логика (активный экземпляр цепочки ТП + цепочка;
    при отсутствии ``{"present": False, "kind": None}``).

    Для ``tc`` — схема §6 спецификации: старые поля от выбранного активного
    экземпляра заявки/процесса ТП (дочерние ``approvalDocument`` в выбор не
    входят) плюс бизнес-этап, ``current_tasks``/``tasks_feed``/``children``,
    зависание, детерминированные ``risks`` и ``note``. Возвращает также
    выбранный экземпляр (для расчёта длительности этапа).
    """
    candidates = _process_candidates(
        project,
        indexes,
        # Для `tc` дочерние `approvalDocument` идут отдельным блоком
        # `children`; для `other` состав кандидатов прежний (без фильтра).
        kinds=MAIN_PROCESS_KINDS if category == CATEGORY_TC else None,
    )
    non_cancelled = [item for item in candidates if item.state != "cancel"]
    active = [
        item for item in non_cancelled if item.state in ACTIVE_PROCESS_STATES
    ]
    active.sort(key=_process_sort_key, reverse=True)
    if category != CATEGORY_TC:
        if not active:
            return {"present": False, "kind": None}, None
        selected_other = active[0]
        return _process_payload_other(selected_other, non_cancelled), selected_other

    active_children = _active_children(project, indexes)
    if not active and not active_children:
        return _tc_process_payload(
            selected=None,
            process_found=False,
            chain=[],
            main_tasks=[],
            children=[],
            child_tasks=[],
            now=now,
        ), None

    selected: ProcessInstance | None = None
    chain: list[dict[str, Any]] = []
    process_found = False
    if active:
        selected = active[0]
        process_found = any(item.kind == TC_PROCESS_CODE for item in active)
        chain = [
            {
                "kind": item.kind,
                "instance_id": item.instance_id,
                "state": item.state,
            }
            for item in sorted(non_cancelled, key=_process_sort_key)
            if item.instance_id != selected.instance_id
        ]

    main_tasks: list[ProcessTask] = []
    for instance in candidates:
        if instance.state == "cancel":
            continue
        source = (
            SOURCE_APPLICATION
            if instance.kind == TC_APPLICATION_CODE
            else SOURCE_PROCESS
        )
        main_tasks.extend(
            process_tasks(instance, source=source, users=users, now=now),
        )
    children_payload: list[dict[str, Any]] = []
    child_tasks: list[ProcessTask] = []
    for instance in active_children:
        tasks = process_tasks(instance, source=SOURCE_CHILD, users=users, now=now)
        child_tasks.extend(tasks)
        open_child = sorted_tasks(
            [task for task in tasks if is_open_state(task.state)],
        )
        children_payload.append(
            {
                "name": child_process_name(instance),
                "instance_id": instance.instance_id,
                "state": instance.state,
                "open_tasks": [task.payload for task in open_child],
            },
        )
    return _tc_process_payload(
        selected=selected,
        process_found=process_found,
        chain=chain,
        main_tasks=main_tasks,
        children=children_payload,
        child_tasks=child_tasks,
        now=now,
    ), selected


def _process_candidates(
    project: Project,
    indexes: _Indexes,
    *,
    kinds: frozenset[str] | None = MAIN_PROCESS_KINDS,
) -> list[ProcessInstance]:
    """Экземпляры процесса проекта для основного выбора (``selected``/``chain``).

    Учитываются процессы, привязанные к проекту через ``project_ids``
    (``processes_by_project``), и заявка из
    ``technologicalConnectionApplication`` проекта. ``kinds`` (для ``tc``)
    отсекает дочерние ``approvalDocument``: они идут отдельным блоком
    ``children`` и в основной выбор (``selected``/``chain``/старые поля) не
    входят. Для ``other`` ``kinds=None`` — прежний состав кандидатов.
    """
    candidates: list[ProcessInstance] = []
    seen: set[str] = set()
    for instance in indexes.processes_by_project.get(project.project_id, ()):
        if kinds is not None and instance.kind not in kinds:
            continue
        if instance.instance_id not in seen:
            seen.add(instance.instance_id)
            candidates.append(instance)
    for application_id in project.tech_connection_application_ids:
        instance = indexes.processes_by_id.get(application_id)
        if instance is None:
            continue
        if kinds is not None and instance.kind not in kinds:
            continue
        if instance.instance_id not in seen:
            seen.add(instance.instance_id)
            candidates.append(instance)
    return candidates


def _active_children(
    project: Project,
    indexes: _Indexes,
) -> list[ProcessInstance]:
    """Активные (``wait``/``exec``) дочерние ``approvalDocument`` проекта.

    Отбор — через индекс ``children_by_project`` (поле ``project`` или
    ``__parent.id`` → заявка → проект). Порядок — по ``created_at`` (старые
    первыми), затем по id.
    """
    children = [
        instance
        for instance in indexes.children_by_project.get(project.project_id, ())
        if instance.state in ACTIVE_PROCESS_STATES
    ]
    children.sort(
        key=lambda instance: (
            instance.created_at is None,
            instance.created_at.timestamp() if instance.created_at is not None else 0.0,
            instance.instance_id,
        ),
    )
    return children


def _process_payload_other(
    selected: ProcessInstance,
    non_cancelled: Sequence[ProcessInstance],
) -> dict[str, Any]:
    """Старый блок ``process`` (категория ``other``): выбранный экземпляр и цепочка."""
    chain = [
        {
            "kind": item.kind,
            "instance_id": item.instance_id,
            "state": item.state,
        }
        for item in sorted(non_cancelled, key=_process_sort_key)
        if item.instance_id != selected.instance_id
    ]
    return {
        "present": True,
        "kind": selected.kind,
        "instance_id": selected.instance_id,
        "state": selected.state,
        "current_step": selected.current_step,
        "current_step_since": iso_or_none(selected.current_step_since),
        "open_tasks": _open_tasks(selected),
        "history_tail": _history_tail(selected),
        "chain": chain,
    }


def _tc_process_payload(
    *,
    selected: ProcessInstance | None,
    process_found: bool,
    chain: Sequence[dict[str, Any]],
    main_tasks: Sequence[ProcessTask],
    children: Sequence[dict[str, Any]],
    child_tasks: Sequence[ProcessTask],
    now: datetime,
) -> dict[str, Any]:
    """Блок ``process`` категории ``tc`` по схеме §6 спецификации.

    Все ключи присутствуют всегда. При ``present=false`` старые поля — null/[],
    ``risks=["Процесс ТП не найден"]``, ``note="Процесс ТП не найден"``.

    ``stage_since`` — минимальный ``created_at`` задач этапа (открытых и
    закрытых, не cancel) main+children; если таких дат нет, fallback на
    ``selected.current_step_since`` для основного этапа (для
    ``CHILD_STAGE_NAME`` fallback не берётся: дочерняя задача без даты не
    даёт начала этапа). ``stage_days`` = ``(now - stage_since)`` в днях.
    """
    present = bool(selected is not None or children)
    open_main = [task for task in main_tasks if is_open_state(task.state)]
    open_child = [task for task in child_tasks if is_open_state(task.state)]
    open_all = [*open_main, *open_child]

    stage = stage_for_open_tasks(main_tasks, child_tasks)
    since = stage_since_for(stage, main_tasks, child_tasks)
    if since is None and stage is not None and stage != CHILD_STAGE_NAME:
        if selected is not None and selected.current_step_since is not None:
            since = selected.current_step_since
    days = elapsed_stage_days(now, since)

    has_open_tasks = bool(open_all)
    stuck = present and not has_open_tasks
    note = process_note(
        present=present,
        process_found=process_found,
        has_open_tasks=has_open_tasks,
    )
    risks = process_risks(
        present=present,
        process_found=process_found,
        stuck=stuck,
        note=note,
    )

    # Лента: только заявка + процесс ТП, без отменённых, хвост последних 25
    # (сортировка по возрастанию — новые снизу). Задачи дочерних в ленту не
    # входят — они показываются в ``children[].open_tasks``.
    feed_source = [
        task
        for task in sorted_tasks(main_tasks)
        if not is_cancelled_state(task.state)
    ]
    tasks_feed = [task.payload for task in feed_source[-TASKS_FEED_LIMIT:]]
    current_tasks = [task.payload for task in sorted_tasks(open_all)]

    if selected is None:
        return {
            "present": present,
            "kind": None,
            "process_found": process_found,
            "instance_id": None,
            "state": None,
            "current_step": None,
            "current_step_since": None,
            "open_tasks": [],
            "history_tail": [],
            "chain": [],
            "stage": stage,
            "stage_since": iso_or_none(since),
            "stage_days": days,
            "current_tasks": current_tasks,
            "tasks_feed": tasks_feed,
            "children": [dict(item) for item in children],
            "stuck": stuck,
            "error": STUCK_ERROR_TEXT if stuck else None,
            "risks": risks,
            "note": note,
        }
    return {
        "present": present,
        "kind": selected.kind,
        "process_found": process_found,
        "instance_id": selected.instance_id,
        "state": selected.state,
        "current_step": selected.current_step,
        "current_step_since": iso_or_none(selected.current_step_since),
        "open_tasks": _open_tasks(selected),
        "history_tail": _history_tail(selected),
        "chain": [dict(item) for item in chain],
        "stage": stage,
        "stage_since": iso_or_none(since),
        "stage_days": days,
        "current_tasks": current_tasks,
        "tasks_feed": tasks_feed,
        "children": [dict(item) for item in children],
        "stuck": stuck,
        "error": STUCK_ERROR_TEXT if stuck else None,
        "risks": risks,
        "note": note,
    }


def _open_tasks(instance: ProcessInstance) -> list[dict[str, Any]]:
    """Открытые задачи экземпляра процесса (state не closed/cancel)."""
    result: list[dict[str, Any]] = []
    for raw in instance.open_tasks:
        if not isinstance(raw, Mapping):
            continue
        state = str(raw.get("state") or "").strip()
        if state.casefold() in {"closed", "cancel", "cancelled"}:
            continue
        item: dict[str, Any] = {
            "name": raw.get("name"),
            "state": raw.get("state"),
            "due_date": raw.get("due_date"),
        }
        result.append(item)
        if len(result) >= MAX_OPEN_TASKS:
            break
    return result


def _history_tail(instance: ProcessInstance) -> list[dict[str, Any]]:
    """Последние шаги истории процесса (до 15)."""
    items: list[dict[str, Any]] = []
    for raw in instance.history_tail:
        if not isinstance(raw, Mapping):
            continue
        created_at = raw.get("created_at")
        if isinstance(created_at, datetime):
            created_at = iso_or_none(created_at)
        items.append(
            {
                "type": raw.get("type"),
                "name": raw.get("name"),
                "created_at": created_at,
            },
        )
    return items[-HISTORY_TAIL_LIMIT:]


def _documents_payload(
    project: Project,
    indexes: _Indexes,
) -> tuple[dict[str, Any], int, dict[str, list[dict[str, Any]]]]:
    """Блок ``documents`` отчёта и компактные списки для пакета LLM."""
    linked: list[ProjectDocument] = []
    seen: set[str] = set()

    def _add(document: ProjectDocument | None) -> None:
        if document is None or not document.document_id:
            return
        if document.document_id in seen:
            return
        seen.add(document.document_id)
        linked.append(document)

    for document in indexes.documents_by_project.get(project.project_id, ()):
        _add(document)

    generic: list[ProjectDocument] = []
    incoming: list[ProjectDocument] = []
    outgoing: list[ProjectDocument] = []
    offers: list[ProjectDocument] = []
    addendums: list[ProjectDocument] = []
    letters: list[ProjectDocument] = []
    for document in linked:
        if document.kind == DOC_KIND_GENERIC:
            generic.append(document)
        elif document.kind == DOC_KIND_INCOMING_CONTRACT:
            incoming.append(document)
        elif document.kind == DOC_KIND_OUTGOING_CONTRACT:
            outgoing.append(document)
        elif document.kind == DOC_KIND_OFFER:
            offers.append(document)
        elif document.kind == DOC_KIND_ADDENDUM:
            addendums.append(document)
        elif document.kind == DOC_KIND_LETTER:
            letters.append(document)

    budget: list[dict[str, Any]] = []
    budget_names: dict[str, str] = {
        document.document_id: document.name
        for document in linked
        if document.kind == DOC_KIND_BUDGET and document.name
    }
    seen_budget: set[str] = set()
    for file_id in project.budget_file_ids:
        if not file_id or file_id in seen_budget:
            continue
        seen_budget.add(file_id)
        budget.append({"id": file_id, "name": budget_names.get(file_id, file_id)})

    generic_payload = [_generic_document_payload(item) for item in _sorted_documents(generic)]
    incoming_payload = [
        _contract_document_payload(item)
        for item in _sorted_documents(incoming)
    ]
    outgoing_payload = [
        _contract_document_payload(item)
        for item in _sorted_documents(outgoing)
    ]
    offers_payload = [_offer_document_payload(item) for item in _sorted_documents(offers)]
    addendums_payload = [
        _addendum_document_payload(item)
        for item in _sorted_documents(addendums)
    ]
    letters_payload = [_letter_document_payload(item) for item in _sorted_documents(letters)]

    total = (
        len(generic_payload)
        + len(incoming_payload)
        + len(outgoing_payload)
        + len(offers_payload)
        + len(addendums_payload)
        + len(letters_payload)
        + len(budget)
    )
    payload: dict[str, Any] = {
        "total": total,
        "generic": generic_payload,
        "incoming_contracts": incoming_payload,
        "outgoing_contracts": outgoing_payload,
        "offers": offers_payload,
        "addendums": addendums_payload,
        "letters": letters_payload,
        "budget": budget,
    }
    compact: dict[str, list[dict[str, Any]]] = {}
    if generic_payload:
        compact["generic"] = [
            _compact(
                {
                    "name": item["name"],
                    "status": item.get("status_name"),
                    "date": item.get("created_at"),
                },
            )
            for item in generic_payload[:MAX_DOCS_PER_TYPE_FOR_LLM]
        ]
    if incoming_payload:
        compact["incoming_contracts"] = [
            _compact(
                {
                    "name": item["name"],
                    "number": item.get("number"),
                    "status": item.get("status_name"),
                    "date": item.get("date"),
                },
            )
            for item in incoming_payload[:MAX_DOCS_PER_TYPE_FOR_LLM]
        ]
    if outgoing_payload:
        compact["outgoing_contracts"] = [
            _compact(
                {
                    "name": item["name"],
                    "number": item.get("number"),
                    "status": item.get("status_name"),
                    "date": item.get("date"),
                },
            )
            for item in outgoing_payload[:MAX_DOCS_PER_TYPE_FOR_LLM]
        ]
    if offers_payload:
        compact["offers"] = [
            _compact(
                {
                    "name": item["name"],
                    "status": item.get("status_name"),
                    "date": item.get("created_at"),
                },
            )
            for item in offers_payload[:MAX_DOCS_PER_TYPE_FOR_LLM]
        ]
    if addendums_payload:
        compact["addendums"] = [
            _compact(
                {
                    "name": item["name"],
                    "number": item.get("number"),
                    "status": item.get("status_name"),
                    "date": item.get("date"),
                },
            )
            for item in addendums_payload[:MAX_DOCS_PER_TYPE_FOR_LLM]
        ]
    if letters_payload:
        compact["letters"] = [
            _compact(
                {
                    "name": item["name"],
                    "subject": item.get("subject"),
                    "direction": item.get("direction"),
                    "date": item.get("created_at"),
                },
            )
            for item in letters_payload[:MAX_DOCS_PER_TYPE_FOR_LLM]
        ]
    if budget:
        compact["budget"] = budget[:MAX_DOCS_PER_TYPE_FOR_LLM]
    return payload, total, compact


def _generic_document_payload(document: ProjectDocument) -> dict[str, Any]:
    """Общий документ проекта в отчёте."""
    return {
        "id": document.document_id,
        "name": document.name,
        "status_name": document.status_name,
        "created_at": iso_or_none(document.created_at or document.date),
        "url": document.url,
    }


def _contract_document_payload(document: ProjectDocument) -> dict[str, Any]:
    """Договор проекта в отчёте."""
    return {
        "id": document.document_id,
        "name": document.name,
        "number": document.number,
        "status_name": document.status_name,
        "amount_rub": cents_to_rub(document.amount_cents),
        "date": iso_or_none(document.date or document.created_at),
        "url": document.url,
    }


def _offer_document_payload(document: ProjectDocument) -> dict[str, Any]:
    """КП проекта в отчёте."""
    return {
        "id": document.document_id,
        "name": document.name,
        "status_name": document.status_name,
        "created_at": iso_or_none(document.created_at or document.date),
        "url": document.url,
    }


def _addendum_document_payload(document: ProjectDocument) -> dict[str, Any]:
    """Доп. соглашение проекта в отчёте."""
    return {
        "id": document.document_id,
        "name": document.name,
        "number": document.number,
        "status_name": document.status_name,
        "date": iso_or_none(document.date or document.created_at),
        "url": document.url,
    }


def _letter_document_payload(document: ProjectDocument) -> dict[str, Any]:
    """Письмо проекта в отчёте."""
    return {
        "id": document.document_id,
        "name": document.name,
        "subject": document.subject,
        "direction": document.direction,
        "created_at": iso_or_none(document.created_at or document.date),
        "url": document.url,
    }


def _vector_payload(
    project: Project,
    indexes: _Indexes,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Блок ``vector_docs`` отчёта и компактные фрагменты для пакета LLM."""
    linked_documents = indexes.documents_by_project.get(project.project_id, [])
    names: dict[str, str] = {}
    for document in linked_documents:
        if document.name:
            names[document.document_id] = document.name
    ordered_ids: list[str] = []
    for document in linked_documents:
        if document.document_id not in ordered_ids:
            ordered_ids.append(document.document_id)
    for document_id in project.budget_file_ids:
        if document_id and document_id not in ordered_ids:
            ordered_ids.append(document_id)

    docs: list[dict[str, Any]] = []
    compact: list[dict[str, Any]] = []
    for document_id in ordered_ids:
        vector_doc = indexes.vector_by_id.get(document_id)
        if vector_doc is None:
            continue
        text = (vector_doc.content or "").strip()
        if not text:
            continue
        text = _clip(text, MAX_VECTOR_TEXT_LEN)
        name = names.get(document_id) or vector_doc.name
        doc_kind = vector_doc.doc_kind or _linked_doc_kind(document_id, indexes)
        docs.append(
            {
                "document_id": document_id,
                "name": name,
                "doc_kind": doc_kind,
                "text": text,
            },
        )
        compact.append(
            _compact(
                {
                    "document_id": document_id,
                    "name": name,
                    "doc_kind": doc_kind,
                    "text": text,
                },
            ),
        )
        if len(docs) >= MAX_VECTOR_DOCS_FOR_LLM:
            break
    payload = {"count": len(docs), "docs": docs}
    return payload, compact


def _linked_doc_kind(document_id: str, indexes: _Indexes) -> str | None:
    """Вид документа по индексу документов проекта."""
    document = indexes.documents_by_id.get(document_id)
    return document.kind if document is not None else None


# ──────────────────────────────────────────────
# Длительности этапа, медианы и сравнение
# ──────────────────────────────────────────────


def _duration_reference(
    project: Project,
    selected_process: ProcessInstance | None,
    elements: Sequence[PlanElement],
) -> tuple[str | None, datetime | None]:
    """Опорный момент и основание длительности этапа.

    Приоритет: последний шаг активного процесса → начало активного
    (незавершённого) элемента плана → дата старта/создания проекта.
    """
    if selected_process is not None and selected_process.current_step_since is not None:
        return BASIS_PROCESS, selected_process.current_step_since
    for element in elements:
        progress = element.progress if element.progress is not None else 0.0
        if progress >= 100:
            continue
        if element.start_date is not None:
            return BASIS_PLAN, element.start_date
    if project.start_date is not None:
        return BASIS_PROJECT_STAGE, project.start_date
    if project.created_at is not None:
        return BASIS_PROJECT_STAGE, project.created_at
    return None, None


def _apply_durations(views: list[_ProjectView]) -> None:
    """Считает медианы по группам и заполняет ``stage_duration``."""
    group_days: dict[str, list[int]] = {}
    for view in views:
        if view.duration_days is None:
            continue
        group_days.setdefault(view.duration_group, []).append(view.duration_days)

    medians: dict[str, float] = {}
    samples: dict[str, int] = {}
    for group, days in group_days.items():
        medians[group] = float(statistics.median(days))
        samples[group] = len(days)

    for view in views:
        if view.duration_days is None:
            median: float | None = None
            sample = 0
            long_flag = False
        else:
            median = medians.get(view.duration_group)
            sample = samples.get(view.duration_group, 0)
            long_flag = bool(
                median is not None
                and sample >= LONG_STAGE_MIN_SAMPLE
                and view.duration_days > LONG_STAGE_FACTOR * median,
            )
        view.duration_median = median
        view.duration_sample = sample
        view.duration_long = long_flag
        view.stage_duration = {
            "days": view.duration_days,
            "median_days": _median_value(median),
            "sample_size": sample,
            "long": long_flag,
            "basis": view.duration_basis,
            "label": _duration_label(
                view.duration_days,
                _median_value(median),
                long_flag,
            ),
        }


def _duration_label(
    days: int | None,
    median_days: int | float | None,
    long_flag: bool,
) -> str:
    """Человекочитаемая подпись длительности этапа."""
    if days is None:
        return "Нет данных о длительности этапа"
    parts = [f"{days} дн. на этапе"]
    if median_days is not None:
        parts.append(f"медиана {median_days} дн.")
    label = ", ".join(parts)
    if long_flag:
        label += " — дольше медианы"
    return label


def _presence_features(
    *,
    project: Project,
    plan_present: bool,
    process_present: bool,
    tasks: Sequence[ProjectTask],
    documents: Mapping[str, Any],
) -> dict[str, bool]:
    """Признаки наличия плана, процесса, документов и активных задач."""
    active_tasks = any(
        task.status_code in (PROJECT_TASK_STATUS_IN_PROGRESS, PROJECT_TASK_STATUS_CONTROL)
        for task in tasks
    )
    return {
        "plan": plan_present,
        "process": process_present,
        "active_tasks": active_tasks,
        DOC_KIND_GENERIC: bool(documents.get("generic")),
        DOC_KIND_INCOMING_CONTRACT: bool(documents.get("incoming_contracts")),
        DOC_KIND_OUTGOING_CONTRACT: bool(documents.get("outgoing_contracts")),
        DOC_KIND_BUDGET: bool(project.budget_file_ids or documents.get("budget")),
    }


def _apply_similarity(views: list[_ProjectView]) -> None:
    """Сравнение каждого проекта с типичным набором своей группы."""
    groups: dict[str, list[_ProjectView]] = {}
    for view in views:
        groups.setdefault(view.similar_group, []).append(view)

    for group_name, members in groups.items():
        group_size = len(members)
        missing_by_project: dict[str, dict[str, list[str]]] = {}
        if group_size < MIN_SIMILAR_GROUP_SIZE:
            for view in members:
                missing_by_project[view.project.project_id] = {
                    "missing_docs": [],
                    "missing_stages": [],
                }
        else:
            for view in members:
                missing_docs: list[str] = []
                for feature, label in SIMILAR_DOC_FEATURES:
                    present_count = sum(
                        1 for member in members if member.features.get(feature)
                    )
                    typical = (
                        present_count * SIMILAR_TYPICAL_DENOMINATOR >= group_size
                    )
                    if typical and not view.features.get(feature):
                        missing_docs.append(label)
                missing_stages: list[str] = []
                for feature, label in SIMILAR_STAGE_FEATURES:
                    present_count = sum(
                        1 for member in members if member.features.get(feature)
                    )
                    typical = (
                        present_count * SIMILAR_TYPICAL_DENOMINATOR >= group_size
                    )
                    if typical and not view.features.get(feature):
                        missing_stages.append(label)
                missing_by_project[view.project.project_id] = {
                    "missing_docs": missing_docs,
                    "missing_stages": missing_stages,
                }
        for view in members:
            missing = missing_by_project[view.project.project_id]
            view.similar = {
                "group": group_name,
                "group_size": group_size,
                "missing_docs": missing["missing_docs"],
                "missing_stages": missing["missing_stages"],
            }


# ──────────────────────────────────────────────
# Блок категории и пакет для LLM
# ──────────────────────────────────────────────


def _category_block(category: str, views: list[_ProjectView]) -> dict[str, Any]:
    """Блок одной категории отчёта (``tc`` или ``other``)."""
    active_views = [view for view in views if is_active(view.project)]
    completed_views = [view for view in views if is_completed(view.project)]
    projects_payload = [_report_project_payload(view) for view in active_views]
    completed_payload = [_completed_project_payload(view) for view in completed_views]
    long_views = [view for view in views if view.duration_long]
    long_views.sort(key=_long_stage_sort_key)
    long_stage_payload = [
        {
            "project_id": view.project.project_id,
            "name": view.project.name,
            "stage": _long_stage_name(view),
            "days": view.duration_days,
            "median_days": _median_value(view.duration_median),
        }
        for view in long_views
    ]
    stats: dict[str, Any] = {
        "projects_total": len(views),
        "active": len(active_views),
        "draft": sum(
            1 for view in views if view.project.status_code == 1
        ),
        "current": sum(
            1 for view in views if view.project.status_code == 2
        ),
        "completed": len(completed_views),
        "without_plan": sum(1 for view in views if not view.plan_present),
        "with_process": sum(1 for view in views if view.process_present),
        "without_process": sum(1 for view in views if not view.process_present),
        "stuck_processes": sum(
            1
            for view in views
            if view.category == CATEGORY_TC and view.process.get("stuck")
        ),
        "long_stage": len(long_views),
        "overdue_tasks": sum(view.tasks_overdue for view in views),
        "docs_total": sum(view.documents_total for view in views),
        "ai_ok": 0,
        "ai_error": 0,
        "ai_pending": len(active_views),
    }
    return {
        "title": CATEGORY_TITLES.get(category, category),
        "stats": stats,
        "overview": "",
        "key_risks": [],
        "recommendations": [],
        "ai_status": AI_PENDING if active_views else AI_SKIPPED,
        "long_stage": long_stage_payload,
        "managers": _managers_payload(views),
        "projects": projects_payload,
        "completed": completed_payload,
    }


def _long_stage_name(view: _ProjectView) -> str:
    """Название этапа для ``long_stage``: для ``tc`` — бизнес-этап процесса.

    Для ``other`` блок процесса не меняется — там по-прежнему стадия проекта.
    """
    if view.category == CATEGORY_TC and view.process_stage:
        return view.process_stage
    return view.stage_name or ""


def _report_project_payload(view: _ProjectView) -> dict[str, Any]:
    """Детальная карточка активного проекта в отчёте."""
    project = view.project
    return {
        "project_id": project.project_id,
        "name": project.name,
        "url": project.url,
        "category": view.category,
        "status_code": project.status_code,
        "status_name": project_display_status(project),
        "stage_name": view.stage_name,
        "activity": list(view.activity),
        "manager_id": view.manager_id,
        "manager_name": view.manager_name,
        "counterparty_name": view.counterparty_name,
        "is_individual": view.is_individual,
        "created_at": iso_or_none(project.created_at),
        "start_date": iso_or_none(project.start_date),
        "end_date": iso_or_none(project.end_date),
        "updated_at": iso_or_none(project.updated_at),
        "plan_present": view.plan_present,
        "plan_status": view.plan_status,
        "plan_elements": view.plan_elements,
        "tasks": view.tasks,
        "process": view.process,
        "stage_duration": view.stage_duration,
        "documents": view.documents,
        "vector_docs": view.vector_payload,
        "similar": view.similar,
        "ai": {
            "status": AI_PENDING,
            "stage": "",
            "stage_assessment": "",
            "summary": "",
            "risks": [],
            "recommendations": [],
            "error": None,
        },
    }


def _completed_project_payload(view: _ProjectView) -> dict[str, Any]:
    """Карточка завершённого проекта (вкладка «Завершённые», без ИИ)."""
    project = view.project
    return {
        "project_id": project.project_id,
        "name": project.name,
        "url": project.url,
        "category": view.category,
        "status_code": project.status_code,
        "status_name": project_display_status(project),
        "stage_name": view.stage_name,
        "activity": list(view.activity),
        "manager_id": view.manager_id,
        "manager_name": view.manager_name,
        "counterparty_name": view.counterparty_name,
        "created_at": iso_or_none(project.created_at),
        "start_date": iso_or_none(project.start_date),
        "end_date": iso_or_none(project.end_date),
        "plan_present": view.plan_present,
        "plan_elements": view.plan_elements,
        "tasks": view.tasks,
        "documents": view.documents,
    }


def _managers_payload(views: Sequence[_ProjectView]) -> list[dict[str, Any]]:
    """Группировка проектов категории по менеджерам."""
    groups: dict[str, dict[str, Any]] = {}
    for view in views:
        manager_id = view.manager_id or ""
        manager_name = view.manager_name or "Ответственный не указан"
        key = manager_id or manager_name
        group = groups.get(key)
        if group is None:
            group = groups[key] = {
                "manager_id": view.manager_id,
                "manager_name": manager_name,
                "projects_total": 0,
                "active": 0,
                "completed": 0,
                "long_stage": 0,
                "overdue_tasks": 0,
                "project_ids": [],
            }
        group["projects_total"] += 1
        if is_active(view.project):
            group["active"] += 1
        if is_completed(view.project):
            group["completed"] += 1
        if view.duration_long:
            group["long_stage"] += 1
        group["overdue_tasks"] += view.tasks_overdue
        group["project_ids"].append(view.project.project_id)
    result = list(groups.values())
    for group in result:
        group["project_ids"].sort()
    result.sort(
        key=lambda item: (
            -int(item["projects_total"]),
            str(item["manager_name"]).casefold(),
            str(item["manager_id"] or ""),
        ),
    )
    return result


def _package(view: _ProjectView) -> dict[str, Any]:
    """Компактный пакет фактов по проекту для LLM-выжимки."""
    project = view.project
    plan_items = [
        _compact(
            {
                "name": item.get("name"),
                "start_date": item.get("start_date"),
                "end_date": item.get("end_date"),
                "progress": item.get("progress"),
                "responsible": item.get("responsible"),
            },
        )
        for item in view.plan_items_raw[:MAX_PLAN_ELEMENTS_FOR_LLM]
    ]
    if view.plan_present:
        plan: dict[str, Any] = {
            "present": True,
            "status": view.plan_status,
            "total": view.plan_elements.get("total", 0),
            "done": view.plan_elements.get("done", 0),
            "in_progress": view.plan_elements.get("in_progress", 0),
            "overdue": view.plan_elements.get("overdue", 0),
            "items": plan_items,
        }
    else:
        plan = {"present": False, "note": PLAN_MISSING_NOTE}

    task_items = [
        _compact(
            {
                "name": item.get("name"),
                "status": item.get("status"),
                "start_date": item.get("start_date"),
                "end_date": item.get("end_date"),
                "end_date_fact": item.get("end_date_fact"),
                "overdue": True if item.get("overdue") else None,
                "responsible": item.get("responsible"),
            },
        )
        for item in view.tasks_items_raw[:MAX_TASKS_FOR_LLM]
    ]
    tasks_payload: dict[str, Any] = {
        "total": view.tasks_total,
        "in_progress": view.tasks.get("in_progress", 0),
        "done": view.tasks.get("done", 0),
        "overdue": view.tasks_overdue,
        "items": task_items,
    }

    process_payload: dict[str, Any] | None = None
    if view.process_present:
        process_payload = _compact(
            {
                "present": True,
                "kind": view.process.get("kind"),
                "instance_id": view.process.get("instance_id"),
                "state": view.process.get("state"),
                "current_step": view.process.get("current_step"),
                "current_step_since": view.process.get("current_step_since"),
                "history_tail": [
                    _compact(item) for item in view.process.get("history_tail") or ()
                ],
                "open_tasks": [
                    _compact(item) for item in view.process.get("open_tasks") or ()
                ],
                "chain": [
                    _compact(item) for item in view.process.get("chain") or ()
                ],
            },
        )
    elif view.category == CATEGORY_TC:
        process_payload = {"present": False, "note": PROCESS_NOT_FOUND_NOTE}
    else:
        process_payload = {"present": False}

    dates = _compact(
        {
            "created_at": iso_or_none(project.created_at),
            "start_date": iso_or_none(project.start_date),
            "end_date": iso_or_none(project.end_date),
            "updated_at": iso_or_none(project.updated_at),
        },
    )
    package: dict[str, Any] = {
        "project_id": project.project_id,
        "name": _clip(project.name, MAX_NAME_LEN),
        "category": view.category,
        "status": project_display_status(project),
        "stage": view.stage_name,
        "activity": list(view.activity),
        "manager": view.manager_name,
        "dates": dates,
        "plan": plan,
        "tasks": tasks_payload,
        "process": process_payload,
        "documents": view.documents_compact,
        "vector_docs": view.vector_compact,
        "similar": view.similar,
        "stage_duration": view.stage_duration,
    }
    return _compact(package)


# ──────────────────────────────────────────────
# Служебные помощники
# ──────────────────────────────────────────────


def _project_created_sort_key(project: Project) -> tuple[float, str, str]:
    """Сортировка проектов: новые первыми (``__createdAt`` desc)."""
    created = project.created_at
    return (
        -(created.timestamp()) if created is not None else float("inf"),
        (project.name or "").casefold(),
        project.project_id,
    )


def _long_stage_sort_key(view: _ProjectView) -> tuple[float, str, str]:
    """Сортировка «Долго на этапе»: больше дней — выше."""
    return (
        -float(view.duration_days or 0),
        (view.project.name or "").casefold(),
        view.project.project_id,
    )


def _plan_element_sort_key(element: PlanElement) -> tuple[Any, ...]:
    """Сортировка элементов плана: по старту, затем сроку и названию."""
    start = element.start_date.timestamp() if element.start_date is not None else None
    end = element.end_date.timestamp() if element.end_date is not None else None
    return (
        start is None,
        start or 0.0,
        end is None,
        end or 0.0,
        (element.name or "").casefold(),
        element.element_id,
    )


def _task_sort_key(task: ProjectTask) -> tuple[Any, ...]:
    """Сортировка проектных задач: по сроку, затем названию и id."""
    end = task.end_date.timestamp() if task.end_date is not None else None
    return (
        end is None,
        end or 0.0,
        (task.name or "").casefold(),
        task.task_id,
    )


def _process_sort_key(instance: ProcessInstance) -> tuple[Any, ...]:
    """Сортировка экземпляров процесса: по ``__createdAt``, затем id."""
    created = instance.created_at.timestamp() if instance.created_at is not None else 0.0
    kind_priority = 1 if instance.kind == TC_PROCESS_CODE else 0
    return (created, kind_priority, instance.instance_id)


def _sorted_documents(documents: Sequence[ProjectDocument]) -> list[ProjectDocument]:
    """Детерминированная сортировка документов: новые первыми, затем имя."""
    return sorted(
        documents,
        key=lambda document: (
            -(
                (document.date or document.created_at).timestamp()
                if (document.date or document.created_at) is not None
                else float("-inf")
            ),
            (document.name or "").casefold(),
            document.document_id,
        ),
    )


def _user_name(user_id: str | None, users: Mapping[str, User]) -> str | None:
    """Имя пользователя по id или ``None``."""
    if not user_id:
        return None
    user = users.get(user_id)
    return user.name if user is not None else None


def _counterparty_name(
    project: Project,
    companies: Mapping[str, Company],
) -> str | None:
    """Название основного контрагента проекта."""
    for company_id in project.counterparty_ids:
        company = companies.get(company_id)
        if company is not None and company.name:
            return company.name
    return None


def _median_value(value: float | None) -> int | float | None:
    """Медиана для JSON: целое — int, иначе округление до 0.1."""
    if value is None:
        return None
    if float(value).is_integer():
        return int(value)
    return round(float(value), 1)


def _summary_error(summary: Mapping[str, Any]) -> str | None:
    """Текст ошибки LLM-выжимки."""
    error = summary.get("error")
    if isinstance(error, str) and error.strip():
        return error.strip()
    return None


def _text(value: Any) -> str:
    """Текст поля (не строка → пусто)."""
    return str(value).strip() if isinstance(value, str) else ""


def _str_list(value: Any) -> list[str]:
    """Список строк из произвольного значения."""
    if not isinstance(value, (list, tuple)):
        return []
    return [str(item).strip() for item in value if str(item).strip()]


def _clip(value: str | None, limit: int) -> str:
    """Обрезка строки до предела."""
    text = str(value or "")
    return text if len(text) <= limit else text[:limit]


def _compact(value: Any) -> Any:
    """Убирает пустые поля (None, '', [], {}) рекурсивно; False и 0 остаются."""
    if isinstance(value, Mapping):
        cleaned: dict[str, Any] = {}
        for key, item in value.items():
            if item is None:
                continue
            if isinstance(item, str) and not item.strip():
                continue
            if isinstance(item, (list, tuple, Mapping)) and len(item) == 0:
                continue
            cleaned[str(key)] = _compact(item)
        return cleaned
    if isinstance(value, (list, tuple)):
        return [
            _compact(item)
            for item in value
            if item is not None
            and not (isinstance(item, str) and not item.strip())
            and not (isinstance(item, (list, tuple, Mapping)) and len(item) == 0)
        ]
    if isinstance(value, datetime):
        return value.isoformat()
    return value


__all__ = [
    "AI_ERROR",
    "AI_OK",
    "AI_PENDING",
    "AI_SKIPPED",
    "MAX_DOCS_PER_TYPE_FOR_LLM",
    "MAX_PLAN_ELEMENTS_FOR_LLM",
    "MAX_TASKS_FOR_LLM",
    "MAX_VECTOR_DOCS_FOR_LLM",
    "MAX_VECTOR_TEXT_LEN",
    "ProjectFacts",
    "ProjectReportBundle",
    "STATE_ERROR",
    "STATE_FORMING",
    "STATE_READY",
    "apply_project_ai_results",
    "build_project_packages",
    "build_project_report",
    "build_project_report_bundle",
    "filter_report_categories",
    "linked_documents_for_project",
    "project_ai_status",
    "project_document_ids",
    "select_projects_for_category",
]
