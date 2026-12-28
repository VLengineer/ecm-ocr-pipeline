"""Бизнес-этапы и задачи процесса ТП (категория ``tc``).

Спецификация: ``.tmp_analysis/tc_process_display_spec.md`` §2–§5.

Для пользователя заявка ТП (``technologicalConnect``), процесс ТП
(``tech_connect_process``) и дочерний процесс согласования
(``approvalDocument``) — один поток. Модуль даёт доменные правила:

* этапы в порядке продвижения и карту «короткое имя шага → этап»;
* нормализацию длинного ``__name`` задачи к короткому названию шага
  (``step_name`` из ``__flowHistory.flow`` приоритетнее);
* сборку задач процесса в JSON-представление (исполнитель, срок, просрочка);
* выбор этапа по открытым задачам, ``stage_since``/``stage_days``;
* тексты зависания/отсутствия процесса и детерминированные ``risks``/``note``.

Только домен: без FastAPI/SQLAlchemy/httpx.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from app.domain.models.analytics import ProcessInstance, User
from app.domain.services.project_scope import (
    PROCESS_NOT_FOUND_NOTE,
    TC_APPLICATION_CODE,
    TC_PROCESS_CODE,
)
from app.domain.services.timestamps import iso_or_none, parse_elma_datetime

#: Этап 1: первичная обработка заявки.
STAGE_APPLICATION = "Обработка заявки"
#: Этап 2: согласование заявки и документов.
STAGE_APPROVAL = "Согласование заявки"
#: Этап 3: выставление счёта.
STAGE_INVOICE = "Выставление счёта"
#: Этап 4: оповещение контрагента и письма.
STAGE_NOTIFICATION = "Оповещение"
#: Этап 5: подготовка к реализации (закупки, поставка, ведомость, смета).
STAGE_PREPARATION = "Подготовка к реализации"
#: Этап 6: строительно-монтажные и пусконаладочные работы.
STAGE_CONSTRUCTION = "СМР и ПНР"
#: Этап 7: закрывающие документы.
STAGE_CLOSING = "Закрывающие документы"
#: Этап 8: установка охранной зоны.
STAGE_SECURITY_ZONE = "Установка охранной зоны"

#: Отдельный этап, когда открыты ТОЛЬКО задачи дочернего ``approvalDocument``.
CHILD_STAGE_NAME = "Согласование документов"

#: Этапы в порядке продвижения: (номер, название).
TC_STAGES: tuple[tuple[int, str], ...] = (
    (1, STAGE_APPLICATION),
    (2, STAGE_APPROVAL),
    (3, STAGE_INVOICE),
    (4, STAGE_NOTIFICATION),
    (5, STAGE_PREPARATION),
    (6, STAGE_CONSTRUCTION),
    (7, STAGE_CLOSING),
    (8, STAGE_SECURITY_ZONE),
)

#: Номер этапа по названию (для выбора самого продвинутого открытого этапа).
TC_STAGE_ORDER: dict[str, int] = {name: number for number, name in TC_STAGES}

#: Короткие имена шагов/задач по этапам — строго таблица §2 спецификации.
#: Для имён из ``__name`` (fallback) используются нормализация и алиасы ниже.
TC_STAGE_STEPS: dict[str, tuple[str, ...]] = {
    STAGE_APPLICATION: (
        "Создать заявку на технологическое присоединение",
        "Проверить заявку",
        "Подготовить ТУ",
        "Редактировать файл ТУ",
    ),
    STAGE_APPROVAL: (
        "Согласование завершено",
        "Подготовить договор",
        "Проверить договор",
        "Завершено согласование",
        "Согласовать",
        "Подписать документ",
        "Корректировка",
    ),
    STAGE_INVOICE: ("Выписать счет",),
    STAGE_NOTIFICATION: (
        "Подготовить письмо",
        "Зарегистрировать письмо",
        "Отправить письмо",
        "Уведомить контрагента",
        "Подписать документы в ЛК",
        "Подтвердить получение оплаты",
        "Оплата получена",
        "Сменить статус",
        "Разместить документы в личном кабинете",
    ),
    STAGE_PREPARATION: (
        "Заполнить план закупок проекта",
        "Выполнить поставку оборудования",
        "Заполнить ведомость работ",
        "Составить смету",
    ),
    STAGE_CONSTRUCTION: ("Выполнить СМР и ПНР",),
    STAGE_CLOSING: (
        "Откорректировать смету проекта",
        "Подготовить документы",
        "Подготовить счет-фактура",
        "Разместить в ЛК",
        "Подписать и сменить статус заявки на ТП в личном кабинете",
        "Подать заявку на внесение изменений в договор",
    ),
    STAGE_SECURITY_ZONE: ("Установить охранную зону",),
}

#: Каноническое имя шага → этап.
TC_STEP_STAGES: dict[str, str] = {
    step: stage
    for stage, steps in TC_STAGE_STEPS.items()
    for step in steps
}

#: ``casefold`` имени шага → каноническое имя (поиск без учёта регистра/пробелов).
_STEP_BY_KEY: dict[str, str] = {
    step.casefold(): step for step in TC_STEP_STAGES
}

#: Канонические имена шагов от длинных к коротким — для префиксного fallback.
_STEP_PREFIX_ORDER: tuple[tuple[str, str], ...] = tuple(
    sorted(
        ((step.casefold(), step) for step in TC_STEP_STAGES),
        key=lambda pair: (-len(pair[0]), pair[0]),
    ),
)

#: Маркеры хвостов длинного ``__name`` задачи (casefold), от которых режем имя.
#: Порядок не важен: берётся самый ранний из найденных маркеров.
_NAME_CUT_MARKERS: tuple[str, ...] = (
    " по проекту",
    " для ",
    " от ",
    " с ",
    " по ",
    " №",
    " 26_",
    " (",
)

#: Точные алиасы: нормализованное имя задачи (casefold) → каноническое имя шага.
#: Нужны, когда ``__name`` в ELMA отличается от имени шага (императив,
#: сокращения, родительный падеж и т.п.), а ``step_name`` не сопоставился.
_STEP_ALIASES: dict[str, str] = {
    "оплата": "Оплата получена",
    "распечатать пакет документов": "Разместить в ЛК",
    "составить смету проекта": "Составить смету",
    "подготовить счет-фактуры": "Подготовить счет-фактура",
    "подготовить счет-фактуру": "Подготовить счет-фактура",
    "заполнить план закупок": "Заполнить план закупок проекта",
    "подписать документы в личном кабинете": "Подписать документы в ЛК",
    "подписать документы в лк": "Подписать документы в ЛК",
    "разместить документы в лк": "Разместить документы в личном кабинете",
    "сменить статус в личном кабинете": "Сменить статус",
    "подготовьте сопроводительное письмо": "Подготовить письмо",
    "отредактируйте ту": "Редактировать файл ТУ",
    "зарегистрируйте исходящее письмо": "Зарегистрировать письмо",
    "проверить исходящий договор": "Проверить договор",
    "проверить приложение": "Проверить договор",
}

#: Префиксные правила: (начало нормализованного имени, каноническое имя шага).
#: Проверяются по порядку; более специфичные — раньше общих.
_STEP_PREFIX_RULES: tuple[tuple[str, str], ...] = (
    ("подписать документы в личном кабинете", "Подписать документы в ЛК"),
    ("подписать документы в лк", "Подписать документы в ЛК"),
    (
        "подписать и сменить статус",
        "Подписать и сменить статус заявки на ТП в личном кабинете",
    ),
    ("подписать документ", "Подписать документ"),
    ("подписать", "Подписать документ"),
    ("согласовать", "Согласовать"),
    ("согласование завершено", "Согласование завершено"),
    ("завершено согласование", "Завершено согласование"),
    ("зарегистрируйте", "Зарегистрировать письмо"),
    ("зарегистрировать письмо", "Зарегистрировать письмо"),
    ("отредактируйте ту", "Редактировать файл ТУ"),
    ("отредактировать ту", "Редактировать файл ТУ"),
    ("редактировать файл ту", "Редактировать файл ТУ"),
    ("подготовьте сопроводительное письмо", "Подготовить письмо"),
    ("подготовить письмо", "Подготовить письмо"),
    ("отправить письмо", "Отправить письмо"),
    ("уведомить", "Уведомить контрагента"),
    ("оплата", "Оплата получена"),
    ("подтвердить получение оплаты", "Подтвердить получение оплаты"),
    ("сменить статус", "Сменить статус"),
    ("выписать счет", "Выписать счет"),
    ("заполнить план закупок", "Заполнить план закупок проекта"),
    ("заполнить ведомость работ", "Заполнить ведомость работ"),
    ("выполнить поставку оборудования", "Выполнить поставку оборудования"),
    ("составить смету", "Составить смету"),
    ("выполнить смр и пнр", "Выполнить СМР и ПНР"),
    ("откорректировать смету", "Откорректировать смету проекта"),
    ("откорректировать", "Корректировка"),
    ("подготовить счет-фактур", "Подготовить счет-фактура"),
    ("подготовить документы", "Подготовить документы"),
    ("разместить в лк", "Разместить в ЛК"),
    ("разместить документы в личном кабинете", "Разместить документы в личном кабинете"),
    ("разместить документы", "Разместить документы в личном кабинете"),
    ("распечатать пакет документов", "Разместить в ЛК"),
    (
        "подать заявку на внесение изменений в договор",
        "Подать заявку на внесение изменений в договор",
    ),
    ("установить охранную зону", "Установить охранную зону"),
    ("проверить заявку", "Проверить заявку"),
    ("проверить исходящий договор", "Проверить договор"),
    ("проверить приложение", "Проверить договор"),
    ("проверить договор", "Проверить договор"),
    ("подготовить ту", "Подготовить ТУ"),
    ("подготовить договор", "Подготовить договор"),
    (
        "создать заявку на технологическое присоединение",
        "Создать заявку на технологическое присоединение",
    ),
)

#: Основные процессы ТП проекта (дочерние ``approvalDocument`` в них не входят).
MAIN_PROCESS_KINDS: frozenset[str] = frozenset(
    {TC_APPLICATION_CODE, TC_PROCESS_CODE},
)

#: Короткое название дочернего процесса согласования.
CHILD_PROCESS_NAME = "Согласование документа"

#: Текст ошибки зависания процесса.
STUCK_ERROR_TEXT = "Процесс завис в ожидании: активных задач нет — требуется проверка"

#: Детерминированные риски процесса (строки для блока «Риски проекта»).
PROCESS_RISK_STUCK = STUCK_ERROR_TEXT
PROCESS_RISK_NOT_FOUND = PROCESS_NOT_FOUND_NOTE

#: Максимум задач в ленте ``tasks_feed`` (последние 25, новые снизу).
TASKS_FEED_LIMIT = 25

#: Состояния задачи, исключающие её из открытых и показывающие как отменённую.
CANCELLED_TASK_STATES: frozenset[str] = frozenset({"cancel", "cancelled"})
#: Состояния задачи, не считающиеся открытыми (выполнена/отменена).
CLOSED_TASK_STATES: frozenset[str] = frozenset({"closed"})
_TERMINAL_TASK_STATES: frozenset[str] = CLOSED_TASK_STATES | CANCELLED_TASK_STATES

#: Источники задач в JSON: заявка, процесс ТП, дочерний процесс.
SOURCE_APPLICATION = "application"
SOURCE_PROCESS = "process"
SOURCE_CHILD = "child"


def normalize_task_name(raw: str | None) -> str:
    """Короткое имя задачи из длинного ``__name`` ELMA.

    Убирает хвосты после ``:`` и типовые суффиксы «по проекту …», «для …»,
    «от …», «с …», «по …», «№…», «26_…», «(…)». Результат — начало названия
    без хвоста с данными контрагента/проекта; семантику уточняют алиасы и
    префиксные правила в ``_canonical_step_name``.
    """
    text = " ".join(str(raw or "").split())
    if not text:
        return ""
    if ":" in text:
        text = text.split(":", 1)[0].strip()
    if not text:
        return ""
    folded = text.casefold()
    cut_at = len(text)
    for marker in _NAME_CUT_MARKERS:
        index = folded.find(marker)
        if 0 < index < cut_at:
            cut_at = index
    return text[:cut_at].strip().rstrip(" .,;:-—").strip()


def _starts_with_word(text: str, prefix: str) -> bool:
    """Начинается ли ``text`` с ``prefix`` по границе слова."""
    if not text.startswith(prefix):
        return False
    if len(text) == len(prefix):
        return True
    return not text[len(prefix)].isalnum()


def _canonical_step_name(normalized: str) -> str | None:
    """Каноническое имя шага по нормализованному названию задачи (или None)."""
    key = normalized.casefold()
    if not key:
        return None
    exact = _STEP_BY_KEY.get(key)
    if exact is not None:
        return exact
    alias = _STEP_ALIASES.get(key)
    if alias is not None:
        return alias
    for prefix, canonical in _STEP_PREFIX_RULES:
        if _starts_with_word(key, prefix):
            return canonical
    for step_key, canonical in _STEP_PREFIX_ORDER:
        if _starts_with_word(key, step_key):
            return canonical
    return None


def stage_for_step(name: str | None) -> str | None:
    """Бизнес-этап по точному короткому имени шага (из ``__flowHistory``)."""
    if not isinstance(name, str):
        return None
    key = " ".join(name.split()).casefold()
    if not key:
        return None
    canonical = _STEP_BY_KEY.get(key)
    if canonical is None:
        return None
    return TC_STEP_STAGES.get(canonical)


def stage_for_task(task: Mapping[str, Any]) -> str | None:
    """Бизнес-этап задачи: ``step_name`` (точно), затем нормализованный ``name``."""
    step = task.get("step_name")
    if isinstance(step, str) and step.strip():
        stage = stage_for_step(step)
        if stage is not None:
            return stage
    raw = task.get("name") or task.get("__name") or task.get("title")
    if not isinstance(raw, str):
        return None
    normalized = normalize_task_name(raw)
    if not normalized:
        return None
    canonical = _canonical_step_name(normalized)
    if canonical is None:
        return None
    return TC_STEP_STAGES.get(canonical)


def short_task_name(task: Mapping[str, Any]) -> str:
    """Короткое название задачи для JSON.

    Приоритет — ``step_name`` из ``__flowHistory`` (0 несопоставленных на
    тесте и проде); fallback — нормализованный ``__name``, приведённый к
    каноническому имени шага, если оно распознано.
    """
    step = task.get("step_name")
    if isinstance(step, str) and step.strip():
        return " ".join(step.split())
    raw = task.get("name") or task.get("__name") or task.get("title")
    if not isinstance(raw, str):
        return ""
    normalized = normalize_task_name(raw)
    if not normalized:
        return ""
    return _canonical_step_name(normalized) or normalized


def task_state(raw: Mapping[str, Any]) -> str:
    """Сырое состояние задачи строкой (``Mapping`` → ``code``/``name``)."""
    value = raw.get("state")
    if isinstance(value, Mapping):
        value = value.get("code") or value.get("name")
    if value is None:
        return ""
    return str(value).strip()


def is_cancelled_state(state: str) -> bool:
    """True, если задача отменена (``cancel``/``cancelled``)."""
    return state.strip().casefold() in CANCELLED_TASK_STATES


def is_open_state(state: str) -> bool:
    """True, если задача открыта (state не ``closed``/``cancel``/``cancelled``)."""
    return state.strip().casefold() not in _TERMINAL_TASK_STATES


def task_performers(raw: Mapping[str, Any]) -> list[str]:
    """id исполнителей задачи: массив/строка/объект → ``list[str]``."""
    value = raw.get("performers")
    if isinstance(value, str):
        return [value] if value else []
    if isinstance(value, Mapping):
        raw_id = value.get("__id") or value.get("id")
        return [raw_id] if isinstance(raw_id, str) and raw_id else []
    if isinstance(value, list):
        result: list[str] = []
        for item in value:
            if isinstance(item, str) and item:
                result.append(item)
            elif isinstance(item, Mapping):
                raw_id = item.get("__id") or item.get("id")
                if isinstance(raw_id, str) and raw_id:
                    result.append(raw_id)
        return result
    return []


def task_due_date(raw: Mapping[str, Any]) -> datetime | None:
    """Срок задачи (``due_date``/``dueDate``/``deadline``/``endDate``/``__duedate``)."""
    return parse_elma_datetime(
        raw.get("due_date")
        or raw.get("dueDate")
        or raw.get("deadline")
        or raw.get("endDate")
        or raw.get("__duedate"),
    )


def task_created_at(raw: Mapping[str, Any]) -> datetime | None:
    """Момент создания задачи."""
    return parse_elma_datetime(raw.get("created_at") or raw.get("__createdAt"))


def task_id(raw: Mapping[str, Any]) -> str:
    """id задачи (для детерминированной сортировки)."""
    for key in ("task_id", "__id", "id"):
        value = raw.get(key)
        if isinstance(value, str) and value:
            return value
    return ""


@dataclass(frozen=True, slots=True)
class ProcessTask:
    """Задача процесса с внутренними полями для сортировки и расчёта этапа.

    ``payload`` — публичное представление в JSON (8 полей по спецификации);
    ``task_id``, ``state``, ``stage`` и ``created_at`` в JSON не выводятся.
    """

    task_id: str
    payload: dict[str, Any]
    state: str
    stage: str | None
    created_at: datetime | None


def build_task(
    raw: Mapping[str, Any],
    *,
    source: str,
    users: Mapping[str, User],
    now: datetime,
) -> ProcessTask:
    """Сырая задача экземпляра процесса → ``ProcessTask``."""
    state = task_state(raw)
    due = task_due_date(raw)
    created = task_created_at(raw)
    stage = stage_for_task(raw)
    name = short_task_name(raw)
    performers = task_performers(raw)
    assignee: str | None = None
    if performers:
        user = users.get(performers[0])
        if user is not None:
            assignee = user.name
    overdue = bool(
        due is not None
        and due < now
        and is_open_state(state),
    )
    payload: dict[str, Any] = {
        "name": name,
        "assignee": assignee,
        "due_date": iso_or_none(due),
        "state": state,
        "overdue": overdue,
        "created_at": iso_or_none(created),
        "source": source,
        "stage": stage,
    }
    return ProcessTask(
        task_id=task_id(raw),
        payload=payload,
        state=state,
        stage=stage,
        created_at=created,
    )


def process_tasks(
    instance: ProcessInstance,
    *,
    source: str,
    users: Mapping[str, User],
    now: datetime,
) -> list[ProcessTask]:
    """Все задачи экземпляра процесса (включая закрытые/отменённые)."""
    result: list[ProcessTask] = []
    for raw in instance.open_tasks:
        if not isinstance(raw, Mapping):
            continue
        result.append(build_task(raw, source=source, users=users, now=now))
    return result


def task_sort_key(task: ProcessTask) -> tuple[Any, ...]:
    """Сортировка задач: ``created_at`` asc (без даты — в конец), имя, id."""
    created = task.created_at
    return (
        created is None,
        created.timestamp() if created is not None else 0.0,
        str(task.payload.get("name") or "").casefold(),
        task.task_id,
    )


def sorted_tasks(tasks: Sequence[ProcessTask]) -> list[ProcessTask]:
    """Задачи в каноническом порядке (``task_sort_key``)."""
    return sorted(tasks, key=task_sort_key)


def stage_for_open_tasks(
    main_tasks: Sequence[ProcessTask],
    child_tasks: Sequence[ProcessTask],
) -> str | None:
    """Этап по открытым задачам заявки, процесса ТП и дочерних.

    Если открыты только задачи дочернего ``approvalDocument`` (в заявке и
    процессе ТП открытых нет) — ``CHILD_STAGE_NAME``. Если открытых задач нет
    вообще — ``None``. Иначе — этап с максимальным номером среди открытых.
    """
    open_main = [task for task in main_tasks if is_open_state(task.state)]
    open_child = [task for task in child_tasks if is_open_state(task.state)]
    if not open_main:
        return CHILD_STAGE_NAME if open_child else None
    stages = [
        task.stage
        for task in (*open_main, *open_child)
        if task.stage in TC_STAGE_ORDER
    ]
    if not stages:
        return None
    return max(stages, key=lambda name: TC_STAGE_ORDER[name])


def stage_since_for(
    stage: str | None,
    main_tasks: Sequence[ProcessTask],
    child_tasks: Sequence[ProcessTask],
) -> datetime | None:
    """Минимальный ``created_at`` задач этапа (открытых и закрытых, не cancel).

    Для ``CHILD_STAGE_NAME`` — среди задач дочерних процессов (их задачи
    относятся к этапу «Согласование заявки» по карте, но отдельный этап
    «Согласование документов» считается по дочерним задачам).
    """
    if stage is None:
        return None
    if stage == CHILD_STAGE_NAME:
        candidates = [
            task
            for task in child_tasks
            if not is_cancelled_state(task.state) and task.created_at is not None
        ]
    else:
        candidates = [
            task
            for task in (*main_tasks, *child_tasks)
            if not is_cancelled_state(task.state)
            and task.stage == stage
            and task.created_at is not None
        ]
    if not candidates:
        return None
    return min(task.created_at for task in candidates if task.created_at is not None)


def stage_days(now: datetime, since: datetime | None) -> int | None:
    """Сколько полных дней прошло с ``since`` (не меньше 0)."""
    if since is None:
        return None
    return max(0, int((now - since).total_seconds() // 86400))


def process_note(
    *,
    present: bool,
    process_found: bool,
    has_open_tasks: bool,
) -> str | None:
    """Пометка «Процесс ТП не найден» по правилам §5 спецификации.

    Выводится, когда активных процессов нет вообще ИЛИ когда есть активный
    процесс (заявка/дочерний), но нет активного ``tech_connect_process`` и нет
    открытых задач. Если открытые задачи есть — пометка не нужна.
    """
    if not present:
        return PROCESS_NOT_FOUND_NOTE
    if not process_found and not has_open_tasks:
        return PROCESS_NOT_FOUND_NOTE
    return None


def process_risks(
    *,
    present: bool,
    process_found: bool,
    stuck: bool,
    note: str | None,
) -> list[str]:
    """Детерминированные риски процесса (строки, не зависят от ИИ)."""
    if not present:
        return [PROCESS_RISK_NOT_FOUND]
    if not stuck:
        return []
    risks = [PROCESS_RISK_STUCK]
    if not process_found and note == PROCESS_RISK_NOT_FOUND:
        risks.append(PROCESS_RISK_NOT_FOUND)
    return risks


def child_process_name(instance: ProcessInstance) -> str:
    """Короткое название дочернего процесса (из ``__name`` до ``(``)."""
    raw = (instance.name or "").split("(", 1)[0].strip()
    return raw or CHILD_PROCESS_NAME


__all__ = [
    "CANCELLED_TASK_STATES",
    "CHILD_PROCESS_NAME",
    "CHILD_STAGE_NAME",
    "CLOSED_TASK_STATES",
    "MAIN_PROCESS_KINDS",
    "PROCESS_RISK_NOT_FOUND",
    "PROCESS_RISK_STUCK",
    "ProcessTask",
    "SOURCE_APPLICATION",
    "SOURCE_CHILD",
    "SOURCE_PROCESS",
    "STAGE_APPLICATION",
    "STAGE_APPROVAL",
    "STAGE_CLOSING",
    "STAGE_CONSTRUCTION",
    "STAGE_INVOICE",
    "STAGE_NOTIFICATION",
    "STAGE_PREPARATION",
    "STAGE_SECURITY_ZONE",
    "STUCK_ERROR_TEXT",
    "TASKS_FEED_LIMIT",
    "TC_STAGES",
    "TC_STAGE_ORDER",
    "TC_STAGE_STEPS",
    "TC_STEP_STAGES",
    "build_task",
    "child_process_name",
    "is_cancelled_state",
    "is_open_state",
    "normalize_task_name",
    "process_note",
    "process_risks",
    "process_tasks",
    "short_task_name",
    "sorted_tasks",
    "stage_days",
    "stage_for_open_tasks",
    "stage_for_step",
    "stage_for_task",
    "stage_since_for",
    "task_created_at",
    "task_due_date",
    "task_id",
    "task_performers",
    "task_sort_key",
    "task_state",
]
