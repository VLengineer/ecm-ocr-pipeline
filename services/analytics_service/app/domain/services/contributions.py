"""Расчёт вклада сотрудников по сделке (доля завершённых задач).

Правило согласовано с заказчиком: вклад — это подсказка руководителю, а не
бухгалтерская формула. Считается доля завершённых задач (``state=closed``),
привязанных к сделке, по исполнителям: сумма процентов = 100.

* Задачи с несколькими исполнителями делят вес поровну — иначе один и тот
  же пункт учитывался бы каждому в полную силу.
* Отменённые и открытые задачи в расчёт не входят.
* Сделка без завершённых задач вклада не имеет (``None``) — руководитель
  видит «нет данных», а не выдуманный 100%.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from app.domain.models.analytics import Contribution, CrmTask, User

#: Состояние завершённой задачи.
STATE_CLOSED = "closed"


def contribution_status(has_closed_tasks: bool) -> str:
    """Статус вклада: ``ok`` если есть завершённые задачи, иначе ``no_data``."""
    return "ok" if has_closed_tasks else "no_data"


def build_contributions(
    tasks: Sequence[CrmTask],
    users: Mapping[str, User],
) -> list[Contribution]:
    """Вклад сотрудников по сделке: доля завершённых задач, сумма = 100.

    Args:
        tasks: все задачи сделки (любые шаблоны и состояния).
        users: пользователи ELMA365 для имён.

    Returns:
        Список вкладов по убыванию доли; пустой список, если завершённых
        задач нет.
    """
    weights = _performer_weights(tasks)
    total = sum(weight.share for weight in weights.values())
    if total <= 0:
        return []

    contributions: list[Contribution] = []
    for user_id, weight in weights.items():
        user = users.get(user_id)
        name = user.name if user is not None else f"Неизвестный сотрудник ({user_id})"
        contributions.append(
            Contribution(
                user_id=user_id,
                user_name=name,
                tasks_count=weight.count,
                percent=round(weight.share / total * 100.0, 1),
            ),
        )
    contributions.sort(key=_contribution_sort_key)
    return contributions


class _Weight:
    """Накопитель по сотруднику: число задач и дробный вес."""

    __slots__ = ("count", "share")

    def __init__(self) -> None:
        self.count = 0
        self.share = 0.0


def _performer_weights(tasks: Sequence[CrmTask]) -> dict[str, _Weight]:
    """Веса сотрудников по завершённым задачам."""
    weights: dict[str, _Weight] = {}
    for task in tasks:
        if task.state != STATE_CLOSED:
            continue
        performer_ids = _performers(task)
        if not performer_ids:
            continue
        share = 1.0 / len(performer_ids)
        for user_id in performer_ids:
            weight = weights.get(user_id)
            if weight is None:
                weight = weights[user_id] = _Weight()
            weight.count += 1
            weight.share += share
    return weights


def _performers(task: CrmTask) -> tuple[str, ...]:
    """Исполнители задачи без дублей; старый ``performer_id`` — запасной."""
    ids = tuple(dict.fromkeys(task.performer_ids or ()))
    if ids:
        return ids
    if task.performer_id:
        return (task.performer_id,)
    return ()


def _contribution_sort_key(contribution: Contribution) -> tuple[float, str]:
    """Сортировка: больший вклад выше, затем по имени."""
    return -contribution.percent, contribution.user_name


__all__ = ["STATE_CLOSED", "build_contributions", "contribution_status"]
