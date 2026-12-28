"""Сборка текста документа для «распознавания» и векторизации.

Мок не выполняет OCR. Текст берётся в таком порядке:

1. из фикстуры ``n8n_documents.json`` по ``document_id`` — так «распознавание»
   демо-документа возвращает именно его содержимое;
2. из полей самого запроса (``__name``, ``subject``, ``description``) — так
   обрабатывается документ, которого нет в фикстуре;
3. из шаблона ``n8n_responses.json`` — последний резерв.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.fixtures import DocumentTextCatalog, ResponseTemplates


class DocumentTextBuilder:
    """Собирает текст документа из фикстуры или из полей запроса."""

    #: Поля запроса, из которых собирается текст, если документа нет в фикстуре.
    DESCRIPTIVE_FIELDS: tuple[tuple[str, str], ...] = (
        ("__name", "Наименование"),
        ("subject", "Тема"),
        ("title", "Заголовок"),
        ("shortTitle", "Краткое название"),
        ("description", "Описание"),
        ("documentContent", "Содержание"),
    )

    def __init__(
        self,
        catalog: DocumentTextCatalog,
        templates: ResponseTemplates,
    ) -> None:
        self._catalog = catalog
        self._templates = templates

    def build(self, document_id: str | None, payload: Mapping[str, Any]) -> str:
        """Возвращает текст документа."""
        known = self._catalog.by_id(document_id)
        if known is not None and known.raw_text.strip():
            return known.raw_text
        assembled = self._from_payload(payload)
        return assembled or self._templates.default_text

    def doc_kind(self, document_id: str | None, declared_kind: str | None) -> str:
        """Тип документа для журнала индексации.

        Приоритет у типа, объявленного вызывающей стороной: контракт задаёт
        ``call_type = 'fill_rag_' || doc_kind``, поэтому ветка workflow (а
        значит, и значение журнала) известна из маршрута. Тип из фикстуры —
        только запас, когда маршрут его не задаёт (``/webhook/ocr``,
        ``/webhook/recognize_document``).

        Если взять тип из фикстуры вместо маршрута, журнал получил бы
        ``doc_kind``, не совпадающий с ``task.call_type``, и сверка
        ``sync_service`` считала бы документ отсутствующим в RAG.
        """
        if declared_kind:
            return declared_kind
        known = self._catalog.by_id(document_id)
        if known is not None and known.doc_kind:
            return known.doc_kind
        return "generic_document"

    def _from_payload(self, payload: Mapping[str, Any]) -> str:
        """Собирает текст из описательных полей запроса."""
        parts: list[str] = []
        for key, label in self.DESCRIPTIVE_FIELDS:
            value = payload.get(key)
            if isinstance(value, str) and value.strip():
                parts.append(f"{label}: {value.strip()}")
        if not parts:
            return ""
        return "Демонстрационный документ.\n" + "\n".join(parts)
