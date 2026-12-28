"""Task domain entity."""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional
from uuid import UUID, uuid4

from app.domain.enums.state import State
from app.domain.enums.call_type import CallType


@dataclass
class Task:
    """
    Доменная сущность задачи в очереди обработки.

    Атрибуты:
        id: Уникальный идентификатор задачи.
        document_id: ID документа из ELMA365.
        state: Текущее состояние задачи.
        call_type: Тип вызова (OCR, RAG и т.д.).
        retry_count: Количество попыток обработки.
        base64_document: Массив страниц в формате base64.
        document_type: Тип документа из ELMA365.
        metadata: Дополнительные метаданные задачи.
        created_at: Время создания задачи.
        updated_at: Время последнего обновления.
    """

    id: UUID = field(default_factory=uuid4)
    document_id: str = ""
    state: State = State.WAITING
    call_type: CallType = CallType.OCR
    retry_count: int = 0
    base64_document: list[str] = field(default_factory=list)
    document_type: Optional[str] = None
    metadata: Optional[dict] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None

    def mark_processing(self) -> None:
        """Переводит задачу в состояние обработки."""
        self.state = State.PROCESSING

    def mark_completed(self) -> None:
        """Переводит задачу в состояние завершено."""
        self.state = State.COMPLETED

    def mark_error(self) -> None:
        """Переводит задачу в состояние ошибки и увеличивает счётчик попыток."""
        self.state = State.ERROR
        self.retry_count += 1

    def is_waiting(self) -> bool:
        """Проверяет, находится ли задача в ожидании."""
        return self.state == State.WAITING

    def can_retry(self, max_retries: int = 3) -> bool:
        """Проверяет, можно ли повторить обработку."""
        return self.retry_count < max_retries
