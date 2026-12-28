"""Domain ports (interfaces) for OCR service."""

from app.domain.ports.repositories import TaskRepositoryPort, DocumentVectorRepositoryPort
from app.domain.ports.services import (
    RequestServicePort,
    DocumentConverterPort,
    EmbeddingServicePort,
    ChunkingServicePort,
)

__all__ = [
    "TaskRepositoryPort",
    "DocumentVectorRepositoryPort",
    "RequestServicePort",
    "DocumentConverterPort",
    "EmbeddingServicePort",
    "ChunkingServicePort",
]
