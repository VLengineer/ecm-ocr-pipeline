"""Подстановка ссылки на скачивание документа.

В ELMA365 поле ``url`` — обычное поле приложения, и у части записей оно
``null``. Генератор фикстур не знает адреса мока (имя контейнера задаётся в
``docker-compose.demo.yml``), поэтому ссылка собирается здесь, на стороне мока,
из переменной ``ECM_PUBLIC_BASE_URL``.

Правило: если у записи есть файлы (``__file``), а ``url`` пуст — подставляется
ссылка на первый файл. Без неё ``ocr_service`` отказывается создавать задачу по
входящему документу: его клиент требует непустой ``url``.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol


class FileLinkBuilder(Protocol):
    """Источник presigned-ссылки на файл."""

    def link(self, file_id: str) -> str:
        """Ссылка на скачивание файла."""
        ...


class DownloadUrlInjector:
    """Добавляет поле ``url`` записям, у которых есть файл."""

    def __init__(self, file_store: FileLinkBuilder) -> None:
        self._file_store = file_store

    def enrich(self, record: Mapping[str, Any]) -> dict[str, Any]:
        """Копия записи с непустым ``url``, если файл известен."""
        existing = record.get("url")
        if isinstance(existing, str) and existing:
            return dict(record)
        file_id = self._first_file_id(record)
        if file_id is None:
            return dict(record)
        enriched = dict(record)
        enriched["url"] = self._file_store.link(file_id)
        return enriched

    @staticmethod
    def _first_file_id(record: Mapping[str, Any]) -> str | None:
        """Первый id файла из ``__file``."""
        raw = record.get("__file")
        if isinstance(raw, str) and raw:
            return raw
        if isinstance(raw, list):
            for item in raw:
                if isinstance(item, str) and item:
                    return item
                if isinstance(item, Mapping):
                    candidate = item.get("__id") or item.get("id")
                    if isinstance(candidate, str) and candidate:
                        return candidate
        return None
