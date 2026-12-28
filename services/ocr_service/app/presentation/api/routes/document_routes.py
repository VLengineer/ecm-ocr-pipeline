"""
Эндпоинты для приёма документов на OCR-обработку (асинхронно, через очередь).
"""

import logging

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel

from app.presentation.api.deps import get_current_user, get_document_type_registry, get_task_repository, get_document_converter
from app.application.dto.requests import ProcessDocumentRequest
from app.application.use_cases.process_document_use_case import ProcessDocumentUseCase
from app.core.document_type_registry import DocumentTypeRegistry
from app.infrastructure.converters.document_converter import DocumentConverter
from app.infrastructure.persistence.repositories.task_repository import TaskRepository
from app.presentation.schemas.schemas import Document

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/ocr/documents", tags=["OCR"])

#: Безопасные сообщения об ошибках (без внутренних деталей).
INVALID_DOCUMENT_TYPE_DETAIL = "Invalid document_type"
INVALID_DOCUMENT_DETAIL = "Invalid document"
DOCUMENT_PROCESSING_FAILED_DETAIL = "Document processing failed"


class DocumentAcceptedResponse(BaseModel):
    """Ответ при успешном приёме документа на обработку."""
    status: str
    document_id: str


@router.post(
    "",
    response_model=DocumentAcceptedResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Принять документ на обработку",
    description=(
        "Принимает документ для асинхронной обработки. "
        "Определяет тип документа и маршрутизирует: "
        "Word/PDF с текстом → извлечение текста → отправка в n8n; "
        "Изображение/PDF-скан → создание OCR задачи. "
        "Требует JWT-авторизацию."
    ),
)
async def process_document(
    document: Document,
    task_repository: TaskRepository = Depends(get_task_repository),
    document_converter: DocumentConverter = Depends(get_document_converter),
    current_user: dict = Depends(get_current_user),
    registry: DocumentTypeRegistry = Depends(get_document_type_registry),
) -> DocumentAcceptedResponse:
    if not registry.is_valid(document.document_type):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=INVALID_DOCUMENT_TYPE_DETAIL,
        )
    # Диагностическое логирование размера входного пейлоада.
    # Логируем только длину base64-строки, без содержимого и PII.
    logger.info(
        "Документ принят на асинхронную обработку: "
        "document_id=%s, base64_size=%d B",
        document.document_id,
        len(document.document_base64),
    )
    try:
        # Создаём Use Case и выполняем обработку
        use_case = ProcessDocumentUseCase(task_repository, document_converter)
        request = ProcessDocumentRequest(
            document_id=document.document_id,
            document_base64=document.document_base64,
            document_type=document.document_type,
        )
        # Контракт маршрута не меняем: use case сам обрабатывает ошибки
        # конвертации и возвращает success=False, а маршрут отвечает 202.
        # Внутренний текст ошибки клиенту не возвращается.
        await use_case.execute(request)
        logger.info(
            "Документ поставлен в очередь на обработку: document_id=%s",
            document.document_id,
        )
        return DocumentAcceptedResponse(
            status="accepted",
            document_id=document.document_id,
        )
    except ValueError:
        logger.warning(
            "Некорректный документ для асинхронной обработки: document_id=%s",
            document.document_id,
            exc_info=True,
        )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=INVALID_DOCUMENT_DETAIL,
        )
    except Exception:
        logger.exception(
            "Ошибка обработки документа %s",
            document.document_id,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=DOCUMENT_PROCESSING_FAILED_DETAIL,
        )
