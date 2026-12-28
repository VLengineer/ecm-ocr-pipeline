"""Application DTOs (Data Transfer Objects)."""

from app.application.dto.requests import (
    ProcessDocumentRequest,
    CreateTaskRequest,
    VectorizeDocumentRequest,
)
from app.application.dto.responses import (
    ProcessDocumentResponse,
    CreateTaskResponse,
    VectorizeDocumentResponse,
)

__all__ = [
    "ProcessDocumentRequest",
    "CreateTaskRequest",
    "VectorizeDocumentRequest",
    "ProcessDocumentResponse",
    "CreateTaskResponse",
    "VectorizeDocumentResponse",
]
