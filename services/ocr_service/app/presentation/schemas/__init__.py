"""Presentation schemas package."""

from app.presentation.schemas.schemas import (
    MAX_BASE64_DOCUMENT_LENGTH,
    MAX_BASE64_DOCUMENT_PAGES,
    State,
    CallType,
    ElmaDocument,
    Task,
    Document,
    CallbackResponse,
    OCRRequest,
    DocumentRequest,
    DocumentVectorizeRequest,
    DocumentVectorizeResponse,
    DocumentConvertRequest,
    DocumentConvertResponse,
    RecognitionRequest,
    RecognitionResponse,
)

__all__ = [
    "MAX_BASE64_DOCUMENT_LENGTH",
    "MAX_BASE64_DOCUMENT_PAGES",
    "State",
    "CallType",
    "ElmaDocument",
    "Task",
    "Document",
    "CallbackResponse",
    "OCRRequest",
    "DocumentRequest",
    "DocumentVectorizeRequest",
    "DocumentVectorizeResponse",
    "DocumentConvertRequest",
    "DocumentConvertResponse",
    "RecognitionRequest",
    "RecognitionResponse",
]
