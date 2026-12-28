"""
API endpoints для работы с исходящими документами из ELMA365.
"""
from typing import List

from fastapi import APIRouter, Depends, status

from app.application.use_cases.load_from_elma_use_case import LoadFromElmaUseCase
from app.infrastructure.external.elma_client import ElmaClient
from app.infrastructure.persistence.repositories.task_repository import TaskRepository
from app.presentation.api.deps import (
    get_current_user,
    get_elma_client,
    get_task_repository,
    get_load_from_elma_use_case,
)
from app.presentation.api.routes.elma_helpers import (
    OUTGOING_CORRESPONDENCE_TYPE,
    create_elma_document_task,
    fetch_elma_documents,
    load_elma_documents,
)
from app.presentation.schemas.schemas import ElmaDocument, Task

router = APIRouter(prefix="/api/v1/outgoing", tags=["Outgoing Documents"])

#: Безопасное сообщение об ошибке получения списка (без внутренних деталей).
LIST_ERROR_DETAIL = "Ошибка при получении списка исходящих документов"


@router.post(
    "/documents",
    response_model=List[ElmaDocument],
    status_code=status.HTTP_200_OK,
    summary="Получить список исходящих документов из ELMA365",
    description="Возвращает список исходящих документов из системы ELMA365. Требует JWT-авторизацию.",
)
async def get_outgoing_documents_list(
    elma_client: ElmaClient = Depends(get_elma_client),
    current_user: dict = Depends(get_current_user),
) -> List[ElmaDocument]:
    return await fetch_elma_documents(
        elma_client,
        outgoing=True,
        error_detail=LIST_ERROR_DETAIL,
    )


@router.post(
    "/{document_id}/process",
    response_model=Task,
    status_code=status.HTTP_200_OK,
    summary="Создать задачу на обработку исходящего документа из ELMA365",
    description=(
        "Скачивает документ из ELMA365 и создает задачу с типом FILL_RAG_OUTGOING_CORRESPONDENCE на его обработку. "
        "Требует JWT-авторизацию."
    ),
)
async def process_outgoing_document(
    document_id: str,
    elma_client: ElmaClient = Depends(get_elma_client),
    task_repository: TaskRepository = Depends(get_task_repository),
    current_user: dict = Depends(get_current_user),
) -> Task:
    return await create_elma_document_task(
        elma_client,
        task_repository,
        document_id,
        outgoing=True,
    )


@router.post(
    "/load",
    status_code=status.HTTP_200_OK,
    summary="Загрузить все исходящие документы из ELMA365",
    description=(
        "Загружает все исходящие документы из ELMA365 и создает задачи на их обработку. "
        "Для каждого документа создается задача с типом FILL_RAG_OUTGOING_CORRESPONDENCE. "
        "Требует JWT-авторизацию."
    ),
)
async def load_outgoing_documents_from_elma(
    load_from_elma_use_case: LoadFromElmaUseCase = Depends(get_load_from_elma_use_case),
    current_user: dict = Depends(get_current_user),
):
    """Загружает все исходящие документы из ELMA365 через Use Case."""
    return await load_elma_documents(load_from_elma_use_case, outgoing=True)


__all__ = [
    "OUTGOING_CORRESPONDENCE_TYPE",
    "LIST_ERROR_DETAIL",
    "router",
]
