"""Доменные константы analytics_service."""

from __future__ import annotations

#: Часовой пояс недельного окна (контракт: Europe/Moscow).
MOSCOW_TZ_NAME = "Europe/Moscow"

#: Активный прогон блокирует новый запуск не дольше 6 часов.
ACTIVE_RUN_TTL_HOURS = 6

#: Ограничения пакета сделки и отчёта (контракт).
MAX_TASK_DESCRIPTION_LEN = 600
MAX_TASKS_WINDOW = 15
MAX_TASKS_OPEN = 15
MAX_REPORT_TASK_ITEMS = 20

#: Названия статусов сделки из перечисления status.
DEAL_STATUS_NAMES: dict[str, str] = {
    "active": "Активна",
    "deferred": "Отложен",
    "closed_success": "Закрыта успешно",
    "closed_failure": "Закрыта неуспешно",
}

#: Открытые __status id сделок (для диагностики data_quality).
OPEN_LEAD_STATUS_IDS: frozenset[int] = frozenset({1, 8, 9, 11, 12})

#: Текст ошибки по сделке, анализ которой не завершён к моменту complete.
INCOMPLETE_ANALYSIS_ERROR = "анализ не завершён"

#: Человекочитаемые названия шаблонов задач CRM.
TASK_TEMPLATE_NAMES: dict[str, str] = {
    "_clients._leads:_call": "Звонок",
    "_clients._leads:_letter": "Письмо",
    "_clients._leads:_meeting": "Встреча",
    "_clients._leads:_webinar": "Вебинар",
    "_clients._leads:_crm_task_quest": "Вопрос",
}
