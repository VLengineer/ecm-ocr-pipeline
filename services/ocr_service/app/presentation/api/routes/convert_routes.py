"""
Эндпоинты для конвертации документов.
"""

import logging

from fastapi import APIRouter, Depends, HTTPException, status

from app.domain.errors import UnsupportedContainerError
from app.presentation.api.deps import get_current_user, get_document_converter
from app.application.use_cases.document_convert_use_case import DocumentConvertUseCase
from app.infrastructure.converters.document_converter import DocumentConverter
from app.presentation.schemas.schemas import DocumentConvertRequest, DocumentConvertResponse

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1", tags=["Convert"])

#: Безопасные сообщения об ошибках (без внутренних деталей).
INVALID_DOCUMENT_DETAIL = "Invalid document"
DOCUMENT_CONVERSION_FAILED_DETAIL = "Document conversion failed"
#: Маркер, по которому workflow n8n отличает «пропустить» от «повторить».
#: Менять только вместе с ветвлением в analyzis_corr_errors.
UNSUPPORTED_CONTAINER_DETAIL = "Unsupported container"


@router.post(
    "/convert",
    response_model=DocumentConvertResponse,
    status_code=status.HTTP_200_OK,
    summary="Конвертация документа",
    description=(
        "Конвертирует документ в унифицированный формат. "
        "Автоматически определяет тип документа и конвертирует: "
        "Word (docx, doc, RTF, ODT) и текст (txt) → LibreOffice → [base64, ...]; "
        "PDF-скан → конвертация страниц в изображения → [base64, ...]; "
        "Изображение → [base64_image]; "
        "XLSX → текст всех листов (строки через табуляцию, листы через "
        "'### Лист: <name>') → [text]. "
        "Требует JWT-авторизацию."
    ),
)
async def convert_document(
    request: DocumentConvertRequest,
    document_converter: DocumentConverter = Depends(get_document_converter),
    current_user: dict = Depends(get_current_user),
) -> DocumentConvertResponse:
    # Диагностическое логирование размера входного пейлоада.
    # Логируем только длину base64-строки, без содержимого и PII.
    logger.info(
        "Конвертация документа запрошена: base64_size=%d B",
        len(request.document_base64),
    )
    try:
        use_case = DocumentConvertUseCase(document_converter)
        result_dict = await use_case.execute(request.document_base64)
        result = DocumentConvertResponse(
            document_type=result_dict["document_type"],
            document_sheets=result_dict["document_sheets"],
        )
        logger.info(
            "Конвертация документа завершена: document_type=%s, pages=%d",
            result.document_type,
            len(result.document_sheets),
        )
        return result
    except UnsupportedContainerError:
        # Ожидаемый исход для вложения-архива: это не сбой конвертации.
        # 415 (а не 500) — сигнал n8n пометить документ пропущенным.
        logger.warning(
            "Документ не является документом (архив или медиафайл), "
            "конвертация не выполняется"
        )
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail=UNSUPPORTED_CONTAINER_DETAIL,
        )
    except ValueError:
        logger.warning(
            "Невалидный документ для конвертации",
            exc_info=True,
        )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=INVALID_DOCUMENT_DETAIL,
        )
    except Exception:
        logger.exception("Ошибка конвертации документа")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=DOCUMENT_CONVERSION_FAILED_DETAIL,
        )
