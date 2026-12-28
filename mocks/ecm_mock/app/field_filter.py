"""Сопоставление записей ELMA365 фильтрам ``filter.tf``.

Публичный Web API ELMA365 принимает в ``filter.tf`` три формы значения:

* скаляр — точное совпадение (``{"status": "closed_success"}``);
* массив — вхождение (``{"status": ["active", "deferred"]}``);
* объект с ``min``/``max`` — диапазон (``{"__updatedAt": {"min": "...", "max": null}}``).

Значения полей в ответе тоже разнородны: ENUM приходит массивом объектов
(``[{"code": "active", "name": "Активна"}]``), числовой статус — объектом
(``{"status": 5, "name": "..."}``), привязка — массивом id, обычное поле —
скаляром. Класс :class:`FieldValueExtractor` приводит это к списку скаляров, а
:class:`FilterMatcher` сравнивает его с предикатом.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

#: Ключи, из которых берётся значение при разборе объекта ELMA. Порядок важен:
#: у ENUM сначала ``code``, у ``__status`` — ``status``.
OBJECT_VALUE_KEYS: tuple[str, ...] = (
    "code",
    "status",
    "id",
    "__id",
    "value",
    "name",
)

#: Ключи границ диапазона.
RANGE_MIN_KEYS: tuple[str, ...] = ("min", "from", "gte")
RANGE_MAX_KEYS: tuple[str, ...] = ("max", "to", "lte")


class FieldValueExtractor:
    """Приводит значение поля записи к списку сопоставимых скаляров."""

    def extract(self, record: Mapping[str, Any], field: str) -> list[Any]:
        """Значения поля записи (пустой список, если поля нет)."""
        if field not in record:
            return []
        return self._scalars(record[field])

    def _scalars(self, raw: Any) -> list[Any]:
        """Разворачивает значение в список скаляров."""
        if raw is None:
            return []
        if isinstance(raw, Mapping):
            return self._from_object(raw)
        if isinstance(raw, (list, tuple)):
            result: list[Any] = []
            for item in raw:
                result.extend(self._scalars(item))
            return result
        return [raw]

    def _from_object(self, raw: Mapping[str, Any]) -> list[Any]:
        """Берёт значение из объекта ELMA по известным ключам."""
        for key in OBJECT_VALUE_KEYS:
            if key in raw and raw[key] is not None:
                return self._scalars(raw[key])
        return []


class FilterMatcher:
    """Проверяет, проходит ли запись фильтр ``filter.tf``."""

    def __init__(self, extractor: FieldValueExtractor) -> None:
        self._extractor = extractor

    def matches(self, record: Mapping[str, Any], filters: Mapping[str, Any]) -> bool:
        """``True``, если запись удовлетворяет всем условиям фильтра."""
        for field, predicate in filters.items():
            if not self._field_matches(record, field, predicate):
                return False
        return True

    def _field_matches(
        self,
        record: Mapping[str, Any],
        field: str,
        predicate: Any,
    ) -> bool:
        """Одно условие фильтра."""
        values = self._extractor.extract(record, field)
        if isinstance(predicate, Mapping):
            return self._within_range(values, predicate)
        if isinstance(predicate, (list, tuple, set)):
            return any(
                self._equal(value, expected)
                for value in values
                for expected in predicate
            )
        return any(self._equal(value, predicate) for value in values)

    def _within_range(
        self,
        values: Sequence[Any],
        bounds: Mapping[str, Any],
    ) -> bool:
        """Диапазонное условие: значение внутри ``min``/``max``."""
        low = self._first_present(bounds, RANGE_MIN_KEYS)
        high = self._first_present(bounds, RANGE_MAX_KEYS)
        if low is None and high is None:
            return True
        for value in values:
            if low is not None and self._compare(value, low) < 0:
                continue
            if high is not None and self._compare(value, high) > 0:
                continue
            return True
        return False

    @staticmethod
    def _first_present(bounds: Mapping[str, Any], keys: Sequence[str]) -> Any:
        """Первое непустое значение среди ключей границы."""
        for key in keys:
            if key in bounds and bounds[key] is not None:
                return bounds[key]
        return None

    @staticmethod
    def _equal(left: Any, right: Any) -> bool:
        """Сравнение с приведением к строке: фильтр может прийти строкой."""
        if left == right:
            return True
        return str(left) == str(right)

    def _compare(self, left: Any, right: Any) -> int:
        """Сравнение двух значений: число, если оба числа, иначе строка.

        Строковое сравнение корректно для ISO-дат (``2026-12-01T00:00:00Z``):
        их лексикографический порядок совпадает с хронологическим.
        """
        left_number = self._as_number(left)
        right_number = self._as_number(right)
        if left_number is not None and right_number is not None:
            return (left_number > right_number) - (left_number < right_number)
        left_text, right_text = str(left), str(right)
        return (left_text > right_text) - (left_text < right_text)

    @staticmethod
    def _as_number(value: Any) -> float | None:
        """Число из значения, если оно число или число-строка."""
        if isinstance(value, bool):
            return None
        if isinstance(value, (int, float)):
            return float(value)
        if isinstance(value, str):
            try:
                return float(value.strip())
            except ValueError:
                return None
        return None
