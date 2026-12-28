"""
Эндпоинты для проксирования запросов распознавания документов через n8n.
"""

import logging

from fastapi import APIRouter, Depends, HTTPException, status

from app.presentation.api.deps import (
    get_current_user,
    get_n8n_client,
    get_document_converter,
)
from app.application.use_cases.recognition_proxy_use_case import RecognitionProxyUseCase
from app.infrastructure.external.n8n_client import N8nClient
from app.infrastructure.converters.document_converter import DocumentConverter
from app.presentation.schemas.schemas import RecognitionRequest, RecognitionResponse

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/ocr", tags=["OCR"])

#: Безопасные сообщения об ошибках (без внутренних деталей).
INVALID_DOCUMENT_DETAIL = "Invalid document"
RECOGNITION_FAILED_DETAIL = "Recognition failed"


@router.post(
    "/recognize",
    response_model=RecognitionResponse,
    status_code=status.HTTP_200_OK,
    summary="Распознавание документа (только текст)",
    description=(
        "Проксирует запрос распознавания документа в n8n и возвращает только распознанный текст. "
        "Принимает документ в base64, тип определяется внутри сервиса. "
        "Требует JWT-авторизацию."
    ),
)
async def recognize_document(
    request: RecognitionRequest,
    n8n_client: N8nClient = Depends(get_n8n_client),
    document_converter: DocumentConverter = Depends(get_document_converter),
    current_user: dict = Depends(get_current_user),
) -> RecognitionResponse:
    # Диагностическое логирование размера входного пейлоада.
    # Логируем только длину base64-строки, без содержимого и PII.
    logger.info(
        "Запрос распознавания принят: base64_size=%d B",
        len(request.document_base64),
    )
    try:
        use_case = RecognitionProxyUseCase(n8n_client, document_converter)
        extracted_text = await use_case.execute(request.document_base64)
        logger.info(
            "Распознавание документа завершено: text_length=%d",
            len(extracted_text),
        )
        return RecognitionResponse(extracted_text=extracted_text)

    except ValueError:
        logger.warning(
            "Некорректный документ или ответ распознавания",
            exc_info=True,
        )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=INVALID_DOCUMENT_DETAIL,
        )
    except Exception:
        logger.exception(
            "Ошибка распознавания документа"
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=RECOGNITION_FAILED_DETAIL,
        )
