"""
Реестр SQL-выражений sync_service.

Все запросы собираются здесь, в одном месте: репозитории получают выражение
по имени. Так SQL не разбросан по коду, а тесты могут подменить весь набор
одной функцией, не поднимая PostgreSQL.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from app.infrastructure.persistence import tables

#: Карта «имя выражения → фабрика SQL».
_STATEMENT_BUILDERS: dict[str, Callable[[], Any]] = {
    "select_journal_entries": tables.select_journal_entries_statement,
    "upsert_pending": tables.upsert_pending_statement,
    "upsert_skipped": tables.upsert_skipped_statement,
    "insert_task": tables.insert_task_statement,
}


def resolve_statement(name: str) -> Any:
    """Возвращает SQL-выражение по имени.

    Raises:
        KeyError: если имя не зарегистрировано — это ошибка кода (опечатка),
            а не сбой данных, поэтому ошибка не маскируется.
    """
    return _STATEMENT_BUILDERS[name]()


def statement_names() -> tuple[str, ...]:
    """Список зарегистрированных имён — для проверки полноты реестра в тестах."""
    return tuple(_STATEMENT_BUILDERS)


__all__ = ["resolve_statement", "statement_names"]
