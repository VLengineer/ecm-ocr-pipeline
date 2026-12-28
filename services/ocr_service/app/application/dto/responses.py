"""Application response DTOs."""

from dataclasses import dataclass
from typing import Optional
from uuid import UUID


@dataclass
class ProcessDocumentResponse:
    """
    Ответ после обработки документа.

    Атрибуты:
        success: Флаг успешной обработки.
        message: Сообщение о результате.
        task_id: ID созданной задачи (если есть).
    """

    success: bool
    message: str
    task_id: Optional[UUID] = None


@dataclass
class CreateTaskResponse:
    """
    Ответ после создания задачи.

    Атрибуты:
        task_id: ID созданной задачи.
        document_id: ID документа.
        state: Состояние задачи.
    """

    task_id: UUID
    document_id: str
    state: str


@dataclass
class VectorizeDocumentResponse:
    """
    Ответ после векторизации документа.

    Атрибуты:
        document_id: ID документа.
        chunks_count: Количество созданных чанков/векторов.
    """

    document_id: str
    chunks_count: int


@dataclass
class LoadFromElmaResponse:
    """
    Ответ после загрузки документов из ELMA365.

    Атрибуты:
        created_count: Количество созданных задач.
        total_documents: Общее количество найденных документов.
        errors_count: Количество ошибок при обработке.
    """

    created_count: int
    total_documents: int
    errors_count: int
