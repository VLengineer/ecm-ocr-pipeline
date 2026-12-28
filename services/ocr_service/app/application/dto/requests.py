"""Application request DTOs."""

from dataclasses import dataclass
from typing import Optional


@dataclass
class ProcessDocumentRequest:
    """
    Запрос на обработку документа.

    Атрибуты:
        document_id: ID документа из ELMA365.
        document_base64: Документ в формате base64.
        document_type: Тип документа (опционально).
    """

    document_id: str
    document_base64: str
    document_type: Optional[str] = None


@dataclass
class CreateTaskRequest:
    """
    Запрос на создание задачи.

    Атрибуты:
        document_id: ID документа из ELMA365.
        base64_document: Массив страниц в формате base64.
        document_type: Тип документа.
        call_type: Тип вызова.
        metadata: Дополнительные метаданные.
    """

    document_id: str
    base64_document: Optional[list[str]] = None
    document_type: Optional[str] = None
    call_type: str = "ocr"
    metadata: Optional[dict] = None


@dataclass
class VectorizeDocumentRequest:
    """
    Запрос на векторизацию документа.

    Атрибуты:
        document_id: ID документа.
        content: Текст документа для векторизации.
        response_id: ID ответа (опционально).
        counterparty_id: ID контрагента (опционально).
        metadata: Дополнительные метаданные.
    """

    document_id: str
    content: str
    response_id: Optional[str] = None
    counterparty_id: Optional[str] = None
    metadata: Optional[dict] = None


@dataclass
class LoadFromElmaRequest:
    """
    Запрос на загрузку документов из ELMA365.

    Атрибуты:
        call_type: Тип вызова для создаваемых задач.
        document_type: Тип документа (опционально).
        is_outgoing: Флаг для загрузки исходящих документов (False = входящие).
    """

    call_type: str = "fill_rag_incoming_correspondence"
    document_type: Optional[str] = None
    is_outgoing: bool = False
