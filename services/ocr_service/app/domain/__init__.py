"""Domain layer for OCR service."""

from app.domain.entities import Task, Document, DocumentVector
from app.domain.enums import State, CallType, DocumentType
from app.domain.constants import EMBED_BATCH_SIZE
from app.domain.ports import (
    TaskRepositoryPort,
    DocumentVectorRepositoryPort,
    RequestServicePort,
    DocumentConverterPort,
    EmbeddingServicePort,
    ChunkingServicePort,
)

__all__ = [
    "Task",
    "Document",
    "DocumentVector",
    "State",
    "CallType",
    "DocumentType",
    "EMBED_BATCH_SIZE",
    "TaskRepositoryPort",
    "DocumentVectorRepositoryPort",
    "RequestServicePort",
    "DocumentConverterPort",
    "EmbeddingServicePort",
    "ChunkingServicePort",
]
