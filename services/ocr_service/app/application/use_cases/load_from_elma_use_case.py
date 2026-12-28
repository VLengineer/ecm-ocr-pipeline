"""Load documents from ELMA365 use case."""

import logging
from typing import Protocol

from app.application.dto.requests import CreateTaskRequest, LoadFromElmaRequest
from app.application.dto.responses import LoadFromElmaResponse
from app.domain.enums.call_type import CallType
from app.domain.ports.repositories import TaskRepositoryPort

logger = logging.getLogger(__name__)


class ElmaClientPort(Protocol):
    """Port for ELMA365 client."""

    async def get_documents_list(self) -> list[dict]:
        """Get list of incoming documents from ELMA365."""
        ...

    async def get_outgoing_documents_list(self) -> list[dict]:
        """Get list of outgoing documents from ELMA365."""
        ...


class LoadFromElmaUseCase:
    """
    Use case for loading documents from ELMA365 and creating tasks.

    Атрибуты:
        _elma_client: Клиент для работы с ELMA365 API.
        _task_repository: Репозиторий для работы с задачами.
    """

    def __init__(
        self,
        elma_client: ElmaClientPort,
        task_repository: TaskRepositoryPort,
    ) -> None:
        """
        Инициализация use case.

        Args:
            elma_client: Клиент ELMA365.
            task_repository: Репозиторий задач.
        """
        self._elma_client = elma_client
        self._task_repository = task_repository

    async def execute(self, request: LoadFromElmaRequest) -> LoadFromElmaResponse:
        """
        Загружает документы из ELMA365 и создаёт задачи на обработку.

        Args:
            request: Параметры загрузки.

        Returns:
            LoadFromElmaResponse: Статистика обработки.
        """
        logger.info("Начало загрузки документов из ELMA365")

        # Получаем список документов в зависимости от типа
        if request.is_outgoing:
            documents = await self._elma_client.get_outgoing_documents_list()
            logger.info(f"Загрузка исходящих документов")
        else:
            documents = await self._elma_client.get_documents_list()
            logger.info(f"Загрузка входящих документов")
        
        total_documents = len(documents)
        logger.info(f"Найдено {total_documents} документов в ELMA365")

        created_count = 0
        errors_count = 0

        # Определяем тип вызова
        try:
            call_type = CallType(request.call_type)
        except ValueError:
            logger.warning(
                f"Неизвестный call_type: {request.call_type}, используем default"
            )
            call_type = CallType.FILL_RAG_INCOMING_CORRESPONDENCE

        # Обрабатываем каждый документ
        for document in documents:
            doc_url = document.get("url")
            doc_id = document.get("__id", "unknown")

            # Для исходящих документов URL не обязателен
            if not request.is_outgoing and not doc_url:
                logger.warning(f"Документ {doc_id} не имеет URL, пропускаем")
                errors_count += 1
                continue

            try:
                # Формируем метаданные в зависимости от типа документа
                if request.is_outgoing:
                    metadata = {
                        "__id": doc_id,
                        "__name": document.get("__name"),
                        "subject": document.get("subject"),
                        "description": document.get("description"),
                        "__createdAt": document.get("__createdAt"),
                        "counterparty": document.get("counterparty"),
                        "legalEntity": document.get("legalEntity"),
                        "signer": document.get("signer"),
                        "contacts": document.get("contacts"),
                        "approvers": document.get("approvers"),
                        "documentContent": document.get("documentContent"),
                        "deliveryMethod": document.get("deliveryMethod"),
                        "requiresReply": document.get("requiresReply"),
                        "isApprovalRequired": document.get("isApprovalRequired"),
                        "__file": document.get("__file"),
                    }
                else:
                    metadata = {
                        "url": doc_url,
                        "__id": doc_id,
                        "__name": document.get("__name"),
                        "subject": document.get("subject"),
                        "description": document.get("description"),
                        "__createdAt": document.get("__createdAt"),
                        "counterparty": document.get("counterparty"),
                        "decisionMaker": document.get("decisionMaker"),
                        "__register_name": document.get("__register_name"),
                        "registrationDate": document.get("registrationDate"),
                        "__file": document.get("__file"),
                        "outgoingCorrespondence": document.get("outgoingCorrespondence"),
                    }

                # Создаём запрос на создание задачи
                create_request = CreateTaskRequest(
                    document_id=doc_id,
                    base64_document=None,
                    document_type=request.document_type or document.get("__register_name"),
                    call_type=call_type.value,
                    metadata=metadata,
                )

                # Создаём задачу через репозиторий
                await self._task_repository.add_task(
                    document_id=create_request.document_id,
                    base64_document=create_request.base64_document,
                    document_type=create_request.document_type,
                    call_type=call_type,
                    metadata=create_request.metadata,
                )

                created_count += 1
                logger.info(f"Создана задача для документа {doc_id}")

            except Exception as e:
                errors_count += 1
                logger.error(f"Ошибка обработки документа {doc_id}: {e}")
                continue

        logger.info(
            f"Загрузка завершена: создано {created_count} задач, "
            f"ошибок {errors_count}, всего документов {total_documents}"
        )

        return LoadFromElmaResponse(
            created_count=created_count,
            total_documents=total_documents,
            errors_count=errors_count,
        )
