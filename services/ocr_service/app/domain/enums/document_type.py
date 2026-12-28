"""Тип документа (доменный enum).

Вынесен из инфраструктурного ``document_converter.py``, чтобы application-слой
(use case'ы) не зависел от infrastructure. Обратная совместимость сохранена:
``document_converter`` импортирует и реэкспортирует ``DocumentType``.
"""

from enum import Enum


class DocumentType(str, Enum):
    """Типы документов."""

    WORD = "word"
    PDF = "pdf"
    IMAGE = "image"
    XLSX = "xlsx"
    UNSUPPORTED = "unsupported"
