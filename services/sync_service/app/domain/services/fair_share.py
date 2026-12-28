"""
Справедливое распределение предохранителя цикла между приложениями.

Предохранитель ``SYNC_MAX_TASKS_PER_CYCLE`` (контракт §9) пропускает за цикл
ограниченное число документов. Если отбирать их по порядку обхода приложений,
приложения в хвосте списка голодают: одного типа документов на порядок больше,
чем другого, поэтому при обходе по порядку редкий тип не попадёт в цикл
НИКОГДА — каждую итерацию очередь заново заполняется массовым типом.

Поэтому лимит раздаётся приложениям по кругу (round-robin): пока в приложении
есть документы, оно получает долю в каждом цикле. Порядок внутри приложения
сохраняется, поэтому очередь остаётся FIFO — «свежие» и «старые» документы
внутри типа не переставляются.

Домен не знает ни о таблице ``task``, ни о переменных окружения: это чистая
функция над последовательностью, параметризованная ключом группировки.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import TypeVar

T = TypeVar("T")


class FairShareSelector:
    """Отбирает элементы, чередуя группы, чтобы ни одна из них не голодала."""

    @staticmethod
    def select(
        items: Sequence[T],
        limit: int,
        key: Callable[[T], str],
    ) -> list[T]:
        """Возвращает не более ``limit`` элементов, чередуя группы ``key``.

        За каждый проход берётся по одному элементу из каждой непустой группы;
        исчерпанные группы пропускаются, остальные продолжают отдавать
        элементы. Порядок групп — порядок первого появления в ``items``.

        Args:
            items: Исходная последовательность (например, документы к постановке).
            limit: Максимум элементов в результате. ``<= 0`` даёт пустой список.
            key: Ключ группировки (например, тип документа ELMA365).

        Returns:
            Список длиной ``min(limit, len(items))`` при непустом ``limit``.
        """
        if limit <= 0:
            return []
        return _interleave(_group_by_key(items, key), limit)


def _group_by_key(items: Sequence[T], key: Callable[[T], str]) -> dict[str, list[T]]:
    """Раскладывает элементы по группам, сохраняя порядок появления групп.

    ``dict`` в Python хранит порядок вставки, поэтому отдельный список
    «порядок групп» не нужен — и не может с ним разойтись.
    """
    buckets: dict[str, list[T]] = {}
    for item in items:
        buckets.setdefault(key(item), []).append(item)
    return buckets


def _interleave(buckets: dict[str, list[T]], limit: int) -> list[T]:
    """Чередует группы: по одному элементу из каждой за проход.

    ``position`` — номер элемента внутри каждой группы. Проход завершается,
    когда исчерпаны все группы: это же условие защищает от зацикливания,
    если ``limit`` больше общего числа элементов.
    """
    selected: list[T] = []
    position = 0
    while len(selected) < limit:
        added_this_pass = False
        for bucket in buckets.values():
            if position >= len(bucket):
                continue
            selected.append(bucket[position])
            added_this_pass = True
            if len(selected) == limit:
                break
        if not added_this_pass:
            break
        position += 1
    return selected


__all__ = ["FairShareSelector"]
