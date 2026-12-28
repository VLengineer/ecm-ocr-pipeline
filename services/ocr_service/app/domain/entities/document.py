"""Document domain entities."""

from dataclasses import dataclass, field
from typing import Optional


@dataclass
class Document:
    """
    Доменная сущность документа для обработки.

    Атрибуты:
        document_id: ID документа из ELMA365.
        document_base64: Документ в формате base64.
        document_type: Тип документа (word, pdf, image).
    """

    document_id: str
    document_base64: str
    document_type: Optional[str] = None


@dataclass
class DocumentVector:
    """
    Доменная сущность векторного представления документа.

    Атрибуты:
        document_id: ID документа.
        response_id: ID ответа (опционально).
        counterparty_id: ID контрагента (опционально).
        content: Текстовое содержимое чанка.
        embedding: Векторное представление (список float).
        metadata: Дополнительные метаданные.
    """

    document_id: str
    content: str
    embedding: list[float] = field(default_factory=list)
    response_id: Optional[str] = None
    counterparty_id: Optional[str] = None
    metadata: Optional[dict] = None

    def to_dict(self) -> dict:
        """
        Конвертирует сущность в словарь для сохранения в БД.

        Returns:
            dict: Словарь с данными для вставки.
        """
        return {
            "document_id": self.document_id,
            "response_id": self.response_id,
            "counterparty_id": self.counterparty_id,
            "content": self.content,
            "embedding": str(self.embedding),
            "metadata": self.metadata,
        }
