"""
Эндпоинты для векторизации документов.
"""

import asyncio
import logging

from fastapi import APIRouter, Depends, HTTPException, status

from app.presentation.api.deps import get_current_user, get_chunking_service, get_embedding_client, get_document_vector_repository
from app.application.dto.requests import VectorizeDocumentRequest
from app.application.use_cases.vectorize_document_use_case import VectorizeDocumentUseCase
from app.presentation.schemas.schemas import DocumentVectorizeRequest, DocumentVectorizeResponse

logger = logging.getLogger(__name__)

# Семафор для ограничения конкурентной векторизации.
# Ровно один документ одновременно: delete-then-insert и эмбеддинги не должны
# идти параллельно по разным документам — иначе GPU занят несколькими
# эмбеддингами и растёт память контейнера. Последовательность гарантирует и
# то, что по одному документу не выполняется две векторизации сразу.
_semaphore = asyncio.Semaphore(1)

router = APIRouter(
    prefix="/api/v1/vectors",
    tags=["Document Vectors"],
)


@router.post(
    "",
    response_model=DocumentVectorizeResponse,
    status_code=status.HTTP_200_OK,
    summary="Векторизация документа",
    description="Разбивает текст документа на чанки, векторизирует через Ollama и сохраняет в БД. Требует JWT-авторизацию.",
)
async def vectorize_document(
    request: DocumentVectorizeRequest,
    chunking_service = Depends(get_chunking_service),
    embedding_client = Depends(get_embedding_client),
    repository = Depends(get_document_vector_repository),
    _current_user: dict = Depends(get_current_user),
) -> DocumentVectorizeResponse:
    try:
        # Создаём Use Case и выполняем векторизацию
        use_case = VectorizeDocumentUseCase(chunking_service, embedding_client, repository)
        dto_request = VectorizeDocumentRequest(
            document_id=request.document_id,
            content=request.content,
            response_id=request.response_id,
            counterparty_id=request.counterparty_id,
            metadata=request.metadata,
        )
        async with _semaphore:
            result = await use_case.execute(dto_request)
        return result
    except ValueError:
        logger.warning(
            "Некорректный запрос векторизации документа %s",
            request.document_id,
            exc_info=True,
        )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid document",
        )
    except Exception as e:
        logger.exception(
            "Ошибка векторизации документа %s",
            request.document_id,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Ошибка при векторизации документа",
        ) from e
