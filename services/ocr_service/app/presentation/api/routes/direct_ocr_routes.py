"""
Эндпоинты для прямой OCR-обработки документов (без очереди).
"""

import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status

from app.presentation.api.deps import get_current_user, get_document_type_registry, get_n8n_client, get_document_converter
from app.application.use_cases.direct_ocr_use_case import DirectOCRUseCase
from app.core.document_type_registry import DocumentTypeRegistry
from app.infrastructure.external.n8n_client import N8nClient
from app.infrastructure.converters.document_converter import DocumentConverter
from app.presentation.schemas.schemas import Document

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/ocr", tags=["OCR"])

#: Безопасные сообщения об ошибках: внутренние детали (текст исключения,
#: ответы n8n/LibreOffice) клиенту не раскрываются.
INVALID_DOCUMENT_TYPE_DETAIL = "Invalid document_type"
INVALID_DOCUMENT_DETAIL = "Invalid document"
DIRECT_OCR_FAILED_DETAIL = "Direct OCR processing failed"


async def _run_direct_ocr(
    document: Document,
    n8n_client: N8nClient,
    document_converter: DocumentConverter,
    registry: DocumentTypeRegistry,
    endpoint: str,
) -> dict[str, Any] | None:
    """Общая логика прямой OCR-обработки для всех трёх эндпоинтов.

    ``DirectOCRUseCase`` вызывается через имя модуля, чтобы тесты,
    патчащие ``direct_ocr_routes.DirectOCRUseCase``, продолжали работать.
    """
    if not registry.is_valid(document.document_type):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=INVALID_DOCUMENT_TYPE_DETAIL,
        )
    try:
        use_case = DirectOCRUseCase(n8n_client, document_converter)
        return await use_case.execute(
            document_id=document.document_id,
            document_base64=document.document_base64,
            document_type=document.document_type,
        )
    except ValueError:
        logger.warning(
            "Некорректный документ для %s: document_id=%s",
            endpoint,
            document.document_id,
            exc_info=True,
        )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=INVALID_DOCUMENT_DETAIL,
        )
    except Exception:
        logger.exception(
            "Ошибка прямой OCR-обработки (%s): document_id=%s",
            endpoint,
            document.document_id,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=DIRECT_OCR_FAILED_DETAIL,
        )


@router.post(
    "/image",
    response_model=dict[str, Any],
    status_code=status.HTTP_200_OK,
    summary="Прямая OCR изображения",
    description=(
        "Прямая OCR-обработка изображения без очереди. "
        "Принимает изображение и напрямую отправляет на OCR в n8n webhook, "
        "минуя очередь задач. Требует JWT-авторизацию."
    ),
)
async def direct_ocr_image(
    document: Document,
    n8n_client: N8nClient = Depends(get_n8n_client),
    document_converter: DocumentConverter = Depends(get_document_converter),
    current_user: dict = Depends(get_current_user),
    registry: DocumentTypeRegistry = Depends(get_document_type_registry),
) -> dict[str, Any]:
    return await _run_direct_ocr(
        document,
        n8n_client,
        document_converter,
        registry,
        endpoint="/image",
    )


@router.post(
    "/pdf-scan",
    response_model=dict[str, Any],
    status_code=status.HTTP_200_OK,
    summary="Прямая OCR PDF-скана",
    description=(
        "Прямая OCR-обработка PDF-скана без очереди. "
        "Принимает PDF-скан и напрямую отправляет все страницы на OCR в n8n webhook, "
        "минуя очередь задач. Требует JWT-авторизацию."
    ),
)
async def direct_ocr_pdf_scan(
    document: Document,
    n8n_client: N8nClient = Depends(get_n8n_client),
    document_converter: DocumentConverter = Depends(get_document_converter),
    current_user: dict = Depends(get_current_user),
    registry: DocumentTypeRegistry = Depends(get_document_type_registry),
) -> dict[str, Any]:
    return await _run_direct_ocr(
        document,
        n8n_client,
        document_converter,
        registry,
        endpoint="/pdf-scan",
    )


@router.post(
    "",
    response_model=dict[str, Any] | None,
    status_code=status.HTTP_200_OK,
    summary="Универсальная прямая OCR",
    description=(
        "Универсальная прямая OCR-обработка с автоопределением типа. "
        "Автоматически определяет тип документа и маршрутизирует: "
        "IMAGE → прямая OCR-обработка; "
        "PDF_SCAN → прямая OCR-обработка всех страниц; "
        "WORD/PDF_TEXT → извлечение текста и отправка в create_document. "
        "Требует JWT-авторизацию."
    ),
)
async def direct_ocr(
    document: Document,
    n8n_client: N8nClient = Depends(get_n8n_client),
    document_converter: DocumentConverter = Depends(get_document_converter),
    current_user: dict = Depends(get_current_user),
    registry: DocumentTypeRegistry = Depends(get_document_type_registry),
) -> dict[str, Any] | None:
    return await _run_direct_ocr(
        document,
        n8n_client,
        document_converter,
        registry,
        endpoint="",
    )
