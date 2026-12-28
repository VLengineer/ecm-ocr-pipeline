"""
Create Task Use Case.

Бизнес-логика создания задачи в очереди обработки.
"""

import logging
from uuid import UUID

from app.domain.entities.task import Task
from app.domain.enums.state import State
from app.domain.enums.call_type import CallType
from app.domain.ports.repositories import TaskRepositoryPort
from app.application.dto.requests import CreateTaskRequest
from app.application.dto.responses import CreateTaskResponse

logger = logging.getLogger(__name__)


class CreateTaskUseCase:
    """
    Use Case для создания задачи в очереди обработки.

    Атрибуты:
        _task_repository: Репозиторий для работы с задачами.
    """

    def __init__(self, task_repository: TaskRepositoryPort) -> None:
        """
        Инициализация Use Case.

        Args:
            task_repository: Репозиторий задач (инъекция зависимости).
        """
        self._task_repository = task_repository

    async def execute(self, request: CreateTaskRequest) -> CreateTaskResponse:
        """
        Выполняет создание задачи.

        Args:
            request: Запрос на создание задачи.

        Returns:
            CreateTaskResponse: Ответ с ID созданной задачи.
        """
        logger.info(
            f"Создание задачи: document_id={request.document_id}, "
            f"call_type={request.call_type}"
        )

        # Маппинг строкового call_type в enum
        call_type = CallType(request.call_type)

        # Создаём задачу через репозиторий
        task = await self._task_repository.add_task(
            document_id=request.document_id,
            base64_document=request.base64_document,
            document_type=request.document_type,
            state=State.WAITING,
            call_type=call_type,
            metadata=request.metadata,
        )

        logger.info(
            f"Задача создана: task_id={task.id}, "
            f"document_id={task.document_id}, state={task.state}"
        )

        return CreateTaskResponse(
            task_id=task.id,
            document_id=task.document_id,
            state=task.state.value,
        )

    async def get_task(self, task_id: UUID) -> Task | None:
        """
        Получает задачу по ID.

        Args:
            task_id: ID задачи.

        Returns:
            Task | None: Задача или None если не найдена.
        """
        return await self._task_repository.get_task_by_id(task_id)
