"""
Общие helper'ы для маршрутов входящих и исходящих документов ELMA365.

Маршруты ``incoming_routes`` и ``outgoing_routes`` почти одинаковы: различаются
только метод клиента ELMA, тип корреспонденции и набор полей метаданных.
Вынесение общей логики сюда убирает дублирование и гарантирует одинаковую
безопасную обработку ошибок (без утечки внутреннего текста исключений).
"""

from __future__ import annotations

import logging

from fastapi import HTTPException, status

from app.application.dto.requests import LoadFromElmaRequest
from app.application.dto.responses import LoadFromElmaResponse
from app.application.use_cases.load_from_elma_use_case import LoadFromElmaUseCase
from app.domain.enums.call_type import CallType
from app.domain.enums.state import State
from app.infrastructure.external.elma_client import ElmaClient
from app.infrastructure.persistence.repositories.task_repository import TaskRepository
from app.presentation.schemas.schemas import ElmaDocument, Task

logger = logging.getLogger(__name__)

#: Тип документа для входящей корреспонденции.
INCOMING_CORRESPONDENCE_TYPE = "incoming_correspondence"

#: Тип документа для исходящей корреспонденции.
OUTGOING_CORRESPONDENCE_TYPE = "outgoing_correspondence"


async def fetch_elma_documents(
    elma_client: ElmaClient,
    *,
    outgoing: bool,
    error_detail: str,
) -> list[ElmaDocument]:
    """Получает список документов из ELMA365 и валидирует модели.

    Raises:
        HTTPException: 500 с безопасным ``error_detail`` при любой ошибке
            клиента или разбора ответа; подробности пишутся в лог.
    """
    try:
        if outgoing:
            documents_data = await elma_client.get_outgoing_documents_list()
        else:
            documents_data = await elma_client.get_documents_list()
        return [ElmaDocument.model_validate(doc) for doc in documents_data]
    except Exception:
        logger.exception(
            "Ошибка при получении списка %s документов из ELMA365",
            "исходящих" if outgoing else "входящих",
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=error_detail,
        )


def _build_incoming_metadata(document: ElmaDocument) -> dict[str, Any]:
    """Метаданные задачи для входящего документа."""
    return {
        "url": document.url,
        "__id": document.id_,
        "__name": document.name_,
        "subject": document.subject,
        "description": document.description,
        "__createdAt": document.created_at,
        "counterparty": document.counterparty,
        "decisionMaker": document.decision_maker,
        "__register_name": document.register_name_,
        "registrationDate": document.registration_date,
        "__file": document.file_,
        "outgoingCorrespondence": document.outgoing_correspondence,
    }


def _build_outgoing_metadata(document: ElmaDocument) -> dict[str, Any]:
    """Метаданные задачи для исходящего документа."""
    return {
        "__id": document.id_,
        "__name": document.name_,
        "subject": document.subject,
        "description": document.description,
        "__createdAt": document.created_at,
        "counterparty": document.counterparty,
        "legalEntity": document.legal_entity,
        "signer": document.signer,
        "contacts": document.contacts,
        "approvers": document.approvers,
        "documentContent": document.document_content,
        "deliveryMethod": document.delivery_method,
        "requiresReply": document.requires_reply,
        "isApprovalRequired": document.is_approval_required,
        "__file": document.file_,
    }


async def create_elma_document_task(
    elma_client: ElmaClient,
    task_repository: TaskRepository,
    document_id: str,
    *,
    outgoing: bool,
) -> Task:
    """Создаёт задачу на обработку документа, найденного в ELMA365.

    Для входящих документов дополнительно проверяется наличие URL скачивания
    и сохраняется в метаданных; для исходящих URL не обязателен.
    """
    kind_label = "Исходящий" if outgoing else "Входящий"
    list_error_detail = (
        "Ошибка при получении списка исходящих документов"
        if outgoing
        else "Ошибка при получении списка входящих документов"
    )
    documents = await fetch_elma_documents(
        elma_client,
        outgoing=outgoing,
        error_detail=list_error_detail,
    )
    document = next((doc for doc in documents if doc.id_ == document_id), None)
    if document is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"{kind_label} документ {document_id} не найден в ELMA365",
        )

    if not outgoing and not document.url:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Документ {document_id} не имеет URL для скачивания",
        )

    metadata = (
        _build_outgoing_metadata(document)
        if outgoing
        else _build_incoming_metadata(document)
    )
    call_type = (
        CallType.FILL_RAG_OUTGOING_CORRESPONDENCE
        if outgoing
        else CallType.FILL_RAG_INCOMING_CORRESPONDENCE
    )
    document_type = (
        OUTGOING_CORRESPONDENCE_TYPE if outgoing else INCOMING_CORRESPONDENCE_TYPE
    )

    return await task_repository.add_task(
        document_id=document_id,
        base64_document=None,
        document_type=document_type,
        state=State.WAITING,
        call_type=call_type,
        metadata=metadata,
    )


async def load_elma_documents(
    load_from_elma_use_case: LoadFromElmaUseCase,
    *,
    outgoing: bool,
) -> LoadFromElmaResponse:
    """Запускает загрузку всех входящих/исходящих документов через use case."""
    request = LoadFromElmaRequest(
        call_type=(
            "fill_rag_outgoing_correspondence"
            if outgoing
            else "fill_rag_incoming_correspondence"
        ),
        document_type=(
            OUTGOING_CORRESPONDENCE_TYPE if outgoing else INCOMING_CORRESPONDENCE_TYPE
        ),
        is_outgoing=outgoing,
    )
    return await load_from_elma_use_case.execute(request)
