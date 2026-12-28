"""Разбор запроса списка ELMA365 и выдача страницы.

Один движок обслуживает и ``app/<ns>/<code>/list``, и ``/user/list``, и
``/tasks/list``, и ``/bpm/instance/bytemplate/.../list``: у них одинаковый
контракт запроса (``from``, ``size``, ``fields``, ``filter.tf``) и ответа
(``{"result": {"result": [...], "total": N}}``).

Порядок обработки: отсев удалённых → фильтр → подстановка ``url`` → проекция
полей → страница. ``total`` считается по отфильтрованному набору до пагинации:
по нему клиенты (``sync_service``, ``analytics_service``) определяют конец
выдачи.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from app.field_filter import FilterMatcher
from app.url_injector import DownloadUrlInjector

#: Значения ``from``/``size`` по умолчанию, если клиент их не прислал.
DEFAULT_PAGE_SIZE = 100
DEFAULT_OFFSET = 0

#: Ключ фильтра в теле запроса ELMA365.
FILTER_KEY = "tf"


@dataclass(frozen=True)
class ListQuery:
    """Разобранный запрос списка."""

    offset: int
    size: int
    active: bool
    fields: tuple[str, ...] | None
    filters: dict[str, Any]

    @classmethod
    def from_payload(
        cls,
        payload: Mapping[str, Any] | None,
        *,
        default_size: int = DEFAULT_PAGE_SIZE,
        max_size: int,
    ) -> "ListQuery":
        """Разбирает тело запроса, устойчиво к отсутствующим полям."""
        body = payload or {}
        size = cls._positive_int(body.get("size"), default_size)
        size = min(size, max_size)
        offset = cls._non_negative_int(body.get("from"), DEFAULT_OFFSET)
        raw_fields = body.get("fields")
        fields = tuple(raw_fields.keys()) if isinstance(raw_fields, Mapping) else None
        raw_filter = body.get("filter")
        filters = (
            dict(raw_filter.get(FILTER_KEY) or {})
            if isinstance(raw_filter, Mapping)
            else {}
        )
        return cls(
            offset=offset,
            size=size,
            active=bool(body.get("active", False)),
            fields=fields,
            filters=filters,
        )

    @staticmethod
    def _positive_int(value: Any, fallback: int) -> int:
        """Положительное целое или значение по умолчанию."""
        if isinstance(value, bool):
            return fallback
        if isinstance(value, int) and value > 0:
            return value
        if isinstance(value, str) and value.strip().isdigit() and int(value) > 0:
            return int(value)
        return fallback

    @staticmethod
    def _non_negative_int(value: Any, fallback: int) -> int:
        """Неотрицательное целое или значение по умолчанию."""
        if isinstance(value, bool):
            return fallback
        if isinstance(value, int) and value >= 0:
            return value
        if isinstance(value, str) and value.strip().isdigit():
            return int(value)
        return fallback


class ListEngine:
    """Выдаёт страницу записей по :class:`ListQuery`."""

    def __init__(
        self,
        *,
        matcher: FilterMatcher,
        url_injector: DownloadUrlInjector,
    ) -> None:
        self._matcher = matcher
        self._url_injector = url_injector

    def execute(
        self,
        records: Sequence[Mapping[str, Any]],
        query: ListQuery,
    ) -> tuple[list[dict[str, Any]], int]:
        """Возвращает страницу записей и общее число подходящих."""
        filtered = [record for record in records if self._keep(record, query)]
        projected = [self._project(record, query) for record in filtered]
        page = projected[query.offset : query.offset + query.size]
        return page, len(filtered)

    def _keep(self, record: Mapping[str, Any], query: ListQuery) -> bool:
        """Проходит ли запись отсев удалённых и фильтр."""
        if query.active and record.get("__deletedAt"):
            return False
        if query.filters and not self._matcher.matches(record, query.filters):
            return False
        return True

    def _project(
        self,
        record: Mapping[str, Any],
        query: ListQuery,
    ) -> dict[str, Any]:
        """Подставляет ``url`` и оставляет только запрошенные поля."""
        enriched = self._url_injector.enrich(record)
        if query.fields is None:
            return enriched
        return {
            name: enriched[name] for name in query.fields if name in enriched
        }


def list_response(
    page: Sequence[Mapping[str, Any]],
    total: int,
) -> dict[str, Any]:
    """Ответ списка в форме ELMA365."""
    return {"success": True, "result": {"result": list(page), "total": total}}
