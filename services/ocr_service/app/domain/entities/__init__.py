"""Domain entities for OCR service."""

from app.domain.entities.task import Task
from app.domain.entities.document import Document, DocumentVector

__all__ = ["Task", "Document", "DocumentVector"]
