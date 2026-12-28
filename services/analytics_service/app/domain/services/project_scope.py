"""Охват проектов и классификация категорий отчёта.

Охват — проекты ``_project_management/_project`` в статусах 1 «Черновик»,
2 «Текущий», 3 «Завершен». Статусы 6 «Ведение сделки» и 7 «Закрыто
(неуспех)» в отчёт не попадают.

Категория «ТП-физлица» (``tc``): контрагент — физлицо
(``subjectLegalForm == true``) И вид деятельности проекта
«Технологическое присоединение». Остальные проекты охвата — ``other``.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from app.domain.models.analytics import Company, Project, ProjectTask

#: Категория отчёта: ТП-физлица.
CATEGORY_TC = "tc"
#: Категория отчёта: остальные проекты.
CATEGORY_OTHER = "other"
#: Запрос отчёта сразу по обеим категориям.
CATEGORY_ALL = "all"

#: Допустимые категории отчёта.
CATEGORIES: tuple[str, ...] = (CATEGORY_TC, CATEGORY_OTHER)
#: Допустимые значения category в API.
REQUEST_CATEGORIES: tuple[str, ...] = (CATEGORY_ALL, CATEGORY_TC, CATEGORY_OTHER)

#: Статус проекта «Черновик».
PROJECT_STATUS_DRAFT = 1
#: Статус проекта «Текущий».
PROJECT_STATUS_CURRENT = 2
#: Статус проекта «Завершен».
PROJECT_STATUS_COMPLETED = 3
#: Статус проекта «Ведение сделки» (исключён из охвата).
PROJECT_STATUS_DEAL = 6
#: Статус проекта «Закрыто (неуспех)» (исключён из охвата).
PROJECT_STATUS_CLOSED_FAILURE = 7

#: Статусы проектов, попадающие в отчёт.
SCOPE_STATUSES: frozenset[int] = frozenset(
    {PROJECT_STATUS_DRAFT, PROJECT_STATUS_CURRENT, PROJECT_STATUS_COMPLETED},
)
#: Активные проекты (идут в ИИ-анализ и в пакеты LLM).
ACTIVE_STATUSES: frozenset[int] = frozenset(
    {PROJECT_STATUS_DRAFT, PROJECT_STATUS_CURRENT},
)
#: Завершённые проекты (вкладка «Завершённые», без ИИ).
COMPLETED_STATUSES: frozenset[int] = frozenset({PROJECT_STATUS_COMPLETED})

#: Названия статусов проекта по ``__status.status``.
PROJECT_STATUS_NAMES: dict[int, str] = {
    PROJECT_STATUS_DRAFT: "Черновик",
    PROJECT_STATUS_CURRENT: "Текущий",
    PROJECT_STATUS_COMPLETED: "Завершен",
    PROJECT_STATUS_DEAL: "Ведение сделки",
    PROJECT_STATUS_CLOSED_FAILURE: "Закрыто (неуспех)",
}

#: Названия стадий проекта по ``__status.status`` (fallback, если стадия
#: ``_current_stage`` не разрешилась в имя из справочника ``_project_stage``).
PROJECT_STAGE_NAMES_BY_STATUS: dict[int, str] = {
    PROJECT_STATUS_DRAFT: "Черновик",
    PROJECT_STATUS_CURRENT: "В работе",
    PROJECT_STATUS_COMPLETED: "Архив",
    PROJECT_STATUS_DEAL: "Ведение сделки",
}

#: Названия статусов проектных задач по ``__status.status``.
PROJECT_TASK_STATUS_NAMES: dict[int, str] = {
    1: "Черновик",
    2: "В работе",
    3: "Выполнена",
    4: "Отменена",
    5: "В архиве",
    6: "Контроль",
}

#: Статус проектной задачи «В работе».
PROJECT_TASK_STATUS_IN_PROGRESS = 2
#: Статус проектной задачи «Выполнена».
PROJECT_TASK_STATUS_DONE = 3
#: Статус проектной задачи «Отменена».
PROJECT_TASK_STATUS_CANCELLED = 4
#: Статус проектной задачи «В архиве».
PROJECT_TASK_STATUS_ARCHIVED = 5
#: Статус проектной задачи «Контроль».
PROJECT_TASK_STATUS_CONTROL = 6

#: Код процесса-заявки ТП (``technologicalConnectionApplication``).
TC_APPLICATION_CODE = "technologicalConnect"
#: Код процесса ТП проекта (``_project/tech_connect_process``).
TC_PROCESS_CODE = "tech_connect_process"
#: Код дочернего процесса согласования документа (``approvalDocument``).
TC_APPROVAL_CODE = "approvalDocument"
#: Шаблоны процессов ТП: (namespace, code) для ``bpm/instance/bytemplate``.
TC_APPLICATION_PROCESS: tuple[str, str] = (
    "technological_connection_1.technologicalConnectionApplication",
    TC_APPLICATION_CODE,
)
TC_PROJECT_PROCESS: tuple[str, str] = (
    "_project_management._project",
    TC_PROCESS_CODE,
)
#: Дочерний процесс согласования документа (шаблон заявки ТП).
TC_APPROVAL_PROCESS: tuple[str, str] = (
    "technological_connection_1.technologicalConnectionApplication",
    TC_APPROVAL_CODE,
)
#: Активные состояния экземпляра процесса (``__state``).
ACTIVE_PROCESS_STATES: frozenset[str] = frozenset({"wait", "exec"})
#: Текст, когда активный процесс ТП у проекта не найден.
PROCESS_NOT_FOUND_NOTE = "Процесс ТП не найден"
#: Текст, когда план проекта не заполнен.
PLAN_MISSING_NOTE = "План проекта не заполнен"

#: Виды документов проекта (``ProjectDocument.kind``).
DOC_KIND_GENERIC = "generic"
DOC_KIND_INCOMING_CONTRACT = "incoming_contract"
DOC_KIND_OUTGOING_CONTRACT = "outgoing_contract"
DOC_KIND_OFFER = "offer"
DOC_KIND_ADDENDUM = "addendum"
DOC_KIND_LETTER = "letter"
DOC_KIND_BUDGET = "budget"

#: Человекочитаемые названия видов документов.
DOC_KIND_LABELS: dict[str, str] = {
    DOC_KIND_GENERIC: "Общие документы",
    DOC_KIND_INCOMING_CONTRACT: "Входящий договор",
    DOC_KIND_OUTGOING_CONTRACT: "Исходящий договор",
    DOC_KIND_OFFER: "Коммерческое предложение",
    DOC_KIND_ADDENDUM: "Дополнительное соглашение",
    DOC_KIND_LETTER: "Письма",
    DOC_KIND_BUDGET: "Бюджет",
}

#: Название группы проектов без вида деятельности.
NO_ACTIVITY_GROUP = "Без вида деятельности"

#: Название вида деятельности, выделяющего проекты ТП.
TECH_CONNECTION_ACTIVITY = "Технологическое присоединение"

#: Заголовки категорий в отчёте.
CATEGORY_TITLES: dict[str, str] = {
    CATEGORY_TC: "Проекты технологического присоединения (физлица)",
    CATEGORY_OTHER: "Проекты (остальные)",
}


def is_in_scope(project: Project) -> bool:
    """True, если проект попадает в охват отчёта (статусы 1, 2, 3)."""
    return project.status_code in SCOPE_STATUSES


def is_active(project: Project) -> bool:
    """True, если проект активный (статус 1 или 2) — идёт в ИИ-анализ."""
    return project.status_code in ACTIVE_STATUSES


def is_completed(project: Project) -> bool:
    """True, если проект завершён (статус 3)."""
    return project.status_code in COMPLETED_STATUSES


def has_tech_connection_activity(
    project: Project,
    activities: Mapping[str, str],
) -> bool:
    """Есть ли у проекта вид деятельности «Технологическое присоединение»."""
    for activity_id in project.activity_ids:
        name = activities.get(activity_id)
        if name is None:
            continue
        if name.strip().casefold() == TECH_CONNECTION_ACTIVITY.casefold():
            return True
    return False


def is_individual_counterparty(
    project: Project,
    companies: Mapping[str, Company],
) -> bool:
    """Есть ли среди контрагентов проекта хотя бы одно физлицо.

    Физлицо определяется полем ``subjectLegalForm == true`` в
    ``_clients/_companies``; признак вычисляется адаптером ELMA при
    маппинге компании. Если контрагент проекта не найден в справочнике,
    он не считается физлицом.
    """
    if project.is_individual:
        return True
    for company_id in project.counterparty_ids:
        company = companies.get(company_id)
        if company is not None and company.is_individual:
            return True
    return False


def is_tc_individual(
    project: Project,
    companies: Mapping[str, Company],
    activities: Mapping[str, str],
) -> bool:
    """Категория ``tc``: контрагент-физлицо И вид деятельности ТП.

    Args:
        project: проект охвата.
        companies: справочник контрагентов ``_clients/_companies``.
        activities: справочник видов деятельности (id → name).
    """
    return is_individual_counterparty(project, companies) and (
        has_tech_connection_activity(project, activities)
    )


def classify_project(
    project: Project,
    companies: Mapping[str, Company],
    activities: Mapping[str, str],
) -> str:
    """Категория проекта: ``tc`` или ``other``."""
    if is_tc_individual(project, companies, activities):
        return CATEGORY_TC
    return CATEGORY_OTHER


def split_by_category(
    projects: Sequence[Project],
    companies: Mapping[str, Company],
    activities: Mapping[str, str],
) -> dict[str, list[Project]]:
    """Проекты охвата по категориям (порядок входа сохраняется)."""
    result: dict[str, list[Project]] = {CATEGORY_TC: [], CATEGORY_OTHER: []}
    for project in projects:
        if not is_in_scope(project):
            continue
        result[classify_project(project, companies, activities)].append(project)
    return result


def project_display_status(project: Project) -> str:
    """Человекочитаемый статус проекта."""
    if project.status_name:
        return project.status_name
    if project.status_code is not None:
        return PROJECT_STATUS_NAMES.get(project.status_code, str(project.status_code))
    return ""


def project_display_stage(project: Project) -> str | None:
    """Стадия проекта: имя ``_current_stage`` или fallback по статусу."""
    if project.stage_name:
        return project.stage_name
    if project.status_code is not None:
        return PROJECT_STAGE_NAMES_BY_STATUS.get(project.status_code)
    return None


def project_task_status_name(task: ProjectTask) -> str:
    """Человекочитаемый статус проектной задачи."""
    if task.status_name:
        return task.status_name
    if task.status_code is not None:
        return PROJECT_TASK_STATUS_NAMES.get(
            task.status_code,
            str(task.status_code),
        )
    return ""


def activity_names(
    project: Project,
    activities: Mapping[str, str],
) -> list[str]:
    """Названия видов деятельности проекта (без пустых и дублей).

    Имена берутся из справочника ``company_activities``; если справочник
    не содержит id, используется имя, пришедшее в поле проекта
    (``activity_names``).
    """
    names: list[str] = []
    fallback = list(project.activity_names)
    for index, activity_id in enumerate(project.activity_ids):
        name = (activities.get(activity_id) or "").strip()
        if not name and index < len(fallback):
            name = (fallback[index] or "").strip()
        if name and name not in names:
            names.append(name)
    if not project.activity_ids:
        for name in fallback:
            text = (name or "").strip()
            if text and text not in names:
                names.append(text)
    return names


def activity_group_name(
    project: Project,
    activities: Mapping[str, str],
) -> str:
    """Группа сравнения по видам деятельности (``companyActivities``)."""
    names = sorted(activity_names(project, activities))
    return ", ".join(names) if names else NO_ACTIVITY_GROUP


def parse_activity_names(value: Any) -> tuple[tuple[str, ...], list[str]]:
    """Разбирает поле ``companyActivities`` из ответа ELMA.

    ELMA может отдать массив id, массив объектов ``{__id, __name}`` или
    строку. Возвращает ``(ids, names)`` — имена нужны для групп сравнения,
    если справочник не подгружен.
    """
    ids: list[str] = []
    names: list[str] = []
    items = value if isinstance(value, (list, tuple)) else [value]
    for item in items:
        if isinstance(item, str) and item:
            ids.append(item)
        elif isinstance(item, Mapping):
            raw_id = item.get("__id") or item.get("id")
            if isinstance(raw_id, str) and raw_id:
                ids.append(raw_id)
            raw_name = item.get("__name") or item.get("name")
            if isinstance(raw_name, str) and raw_name.strip():
                names.append(raw_name.strip())
    return tuple(ids), names


__all__ = [
    "ACTIVE_PROCESS_STATES",
    "ACTIVE_STATUSES",
    "CATEGORIES",
    "CATEGORY_ALL",
    "CATEGORY_OTHER",
    "CATEGORY_TC",
    "CATEGORY_TITLES",
    "COMPLETED_STATUSES",
    "DOC_KIND_ADDENDUM",
    "DOC_KIND_BUDGET",
    "DOC_KIND_GENERIC",
    "DOC_KIND_INCOMING_CONTRACT",
    "DOC_KIND_LABELS",
    "DOC_KIND_LETTER",
    "DOC_KIND_OFFER",
    "DOC_KIND_OUTGOING_CONTRACT",
    "NO_ACTIVITY_GROUP",
    "PLAN_MISSING_NOTE",
    "PROCESS_NOT_FOUND_NOTE",
    "PROJECT_STATUS_COMPLETED",
    "PROJECT_STATUS_CURRENT",
    "PROJECT_STATUS_DEAL",
    "PROJECT_STATUS_DRAFT",
    "PROJECT_STATUS_CLOSED_FAILURE",
    "PROJECT_STATUS_NAMES",
    "PROJECT_STAGE_NAMES_BY_STATUS",
    "PROJECT_TASK_STATUS_ARCHIVED",
    "PROJECT_TASK_STATUS_CANCELLED",
    "PROJECT_TASK_STATUS_CONTROL",
    "PROJECT_TASK_STATUS_DONE",
    "PROJECT_TASK_STATUS_IN_PROGRESS",
    "PROJECT_TASK_STATUS_NAMES",
    "REQUEST_CATEGORIES",
    "SCOPE_STATUSES",
    "TC_APPLICATION_CODE",
    "TC_APPLICATION_PROCESS",
    "TC_APPROVAL_CODE",
    "TC_APPROVAL_PROCESS",
    "TC_PROCESS_CODE",
    "TC_PROJECT_PROCESS",
    "TECH_CONNECTION_ACTIVITY",
    "activity_group_name",
    "activity_names",
    "classify_project",
    "has_tech_connection_activity",
    "is_active",
    "is_completed",
    "is_in_scope",
    "is_individual_counterparty",
    "is_tc_individual",
    "parse_activity_names",
    "project_display_stage",
    "project_display_status",
    "project_task_status_name",
    "split_by_category",
]
