"""Правила задач CRM: привязка к сделке, окно, просрочка, обрезка.

Задачи берутся из ``tasks/list`` по шаблонам CRM-процессов. Привязка —
``task.__item.id`` (у задач с ``__item.code == "_leads"``); адаптер кладёт
этот id в ``CrmTask.deal_id``.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime

from app.domain.constants import (
    MAX_TASK_DESCRIPTION_LEN,
    MAX_TASKS_OPEN,
    MAX_TASKS_WINDOW,
    TASK_TEMPLATE_NAMES,
)
from app.domain.models.analytics import CrmTask, User
from app.domain.services.timestamps import iso_or_none

#: Состояние задачи «в работе».
STATE_IN_PROGRESS = "in_progress"

#: Допустимые состояния задачи в окне.
WINDOW_STATES: frozenset[str] = frozenset({"closed", "in_progress", "cancel"})


def task_template_name(template_ns_and_code: str | None) -> str:
    """Человекочитаемое имя шаблона (``Звонок``, ``Письмо``, …)."""
    if not template_ns_and_code:
        return ""
    return TASK_TEMPLATE_NAMES.get(template_ns_and_code, template_ns_and_code)


def link_tasks_to_deals(
    tasks: list[CrmTask],
    deal_ids: set[str],
) -> dict[str, list[CrmTask]]:
    """Группирует задачи по сделкам охвата; чужие сделки отбрасываются."""
    linked: dict[str, list[CrmTask]] = {deal_id: [] for deal_id in deal_ids}
    seen: set[str] = set()
    for task in tasks:
        if task.task_id in seen:
            continue
        if task.deal_id is None or task.deal_id not in deal_ids:
            continue
        seen.add(task.task_id)
        linked[task.deal_id].append(task)
    return linked


def is_in_window(task: CrmTask, window_start: datetime, window_end: datetime) -> bool:
    """Задача попала в окно: ``window_start <= updated_at < window_end``."""
    return (
        task.updated_at is not None
        and window_start <= task.updated_at < window_end
    )


def is_open(task: CrmTask) -> bool:
    """Открытая задача: ``state == in_progress``."""
    return task.state == STATE_IN_PROGRESS


def is_overdue(task: CrmTask, now: datetime) -> bool:
    """Просрочена: в работе и срок раньше ``now``."""
    if not is_open(task):
        return False
    if task.due_date is None:
        return False
    return task.due_date < now


def select_window_tasks(
    tasks: list[CrmTask],
    window_start: datetime,
    window_end: datetime,
    limit: int = MAX_TASKS_WINDOW,
) -> list[CrmTask]:
    """Задачи окна: все состояния, свежие сверху; не больше ``limit``."""
    window_tasks = [
        task
        for task in tasks
        if is_in_window(task, window_start, window_end)
        and task.state in WINDOW_STATES
    ]
    window_tasks.sort(key=_window_sort_key, reverse=True)
    return window_tasks[:limit]


def select_open_tasks(
    tasks: list[CrmTask],
    now: datetime,
    limit: int = MAX_TASKS_OPEN,
) -> list[CrmTask]:
    """Открытые задачи: просроченные раньше, затем по сроку; до ``limit``."""
    open_tasks = [task for task in tasks if is_open(task)]
    open_tasks.sort(key=lambda task: _open_sort_key(task, now))
    return open_tasks[:limit]


def task_payload(
    task: CrmTask,
    users: Mapping[str, User],
    now: datetime,
    *,
    include_description: bool = True,
) -> dict[str, object]:
    """Пакет задачи для JSON отчёта/пакета."""
    performer = users.get(task.performer_id) if task.performer_id else None
    payload: dict[str, object] = {
        "id": task.task_id,
        "name": task.name,
        "template": task_template_name(task.template),
        "state": task.state,
        "due_date": iso_or_none(task.due_date),
        "overdue": is_overdue(task, now),
        "performer_name": performer.name if performer is not None else None,
        "updated_at": iso_or_none(task.updated_at),
    }
    if include_description:
        payload["description"] = truncate_description(task.description)
    return payload


def truncate_description(text: str | None) -> str:
    """Описание задачи не длиннее 600 символов (контракт)."""
    if not text:
        return ""
    if len(text) <= MAX_TASK_DESCRIPTION_LEN:
        return text
    return text[:MAX_TASK_DESCRIPTION_LEN]


def _window_sort_key(task: CrmTask) -> tuple[float, str]:
    """Ключ сортировки задач окна: новые ``updated_at`` первыми."""
    timestamp = task.updated_at.timestamp() if task.updated_at else 0.0
    return timestamp, task.task_id


def _open_sort_key(task: CrmTask, now: datetime) -> tuple[int, float, str]:
    """Ключ открытых: просроченные, затем ближайший срок, затем id."""
    overdue_rank = 0 if is_overdue(task, now) else 1
    due = task.due_date.timestamp() if task.due_date else float("inf")
    return overdue_rank, due, task.task_id
