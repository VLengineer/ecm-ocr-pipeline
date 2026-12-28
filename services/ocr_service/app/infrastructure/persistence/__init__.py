"""Infrastructure persistence layer for OCR service."""

from app.infrastructure.persistence.repositories.task_repository import TaskRepository
from app.infrastructure.persistence.repositories.document_vector_repository import DocumentVectorRepository

__all__ = ["TaskRepository", "DocumentVectorRepository"]
