"""Repository interfaces for domain layer."""

from typing import Protocol, Optional
from uuid import UUID

from app.domain.entities.task import Task
from app.domain.entities.document import DocumentVector
from app.domain.enums.state import State
from app.domain.enums.call_type import CallType


class TaskRepositoryPort(Protocol):
    """
    Интерфейс репозитория задач.

    Определяет контракт для хранения и получения задач.
    Реализация находится в инфраструктурном слое.
    """

    async def add_task(
        self,
        document_id: str,
        base64_document: Optional[list[str]] = None,
        document_type: Optional[str] = None,
        state: State = State.WAITING,
        call_type: CallType = CallType.OCR,
        metadata: Optional[dict] = None,
    ) -> Task:
        """Создаёт новую задачу."""
        ...

    async def get_task_by_id(self, task_id: UUID) -> Optional[Task]:
        """Получает задачу по ID."""
        ...

    async def get_tasks_by_state(self, state: State, limit: int = 100) -> list[Task]:
        """Получает список задач по состоянию."""
        ...

    async def get_next_waiting_task(self) -> Optional[Task]:
        """Получает следующую задачу в состоянии waiting."""
        ...

    async def count_tasks_by_state(self, state: State) -> int:
        """Подсчитывает количество задач в указанном состоянии."""
        ...

    async def update_task_state(self, task_id: UUID, new_state: State) -> Optional[Task]:
        """Обновляет состояние задачи."""
        ...

    async def update_task_base64(self, task_id: UUID, base64_document: list[str]) -> Optional[Task]:
        """Обновляет массив страниц задачи."""
        ...

    async def remove_task(self, task_id: UUID) -> bool:
        """Удаляет задачу по ID."""
        ...

    async def skip_processing_tasks(
        self,
        max_attempts: int,
        task_id: UUID | None = None,
    ) -> list[dict]:
        """
        Снимает задачи из ``processing`` без права на повтор.

        Args:
            max_attempts: Порог, при котором задача считается исчерпанной.
            task_id: Точечный режим — только эта задача.

        Returns:
            list[dict]: Снятые задачи: ``task_id``, ``document_id``, ``call_type``.
        """
        ...


class DocumentVectorRepositoryPort(Protocol):
    """
    Интерфейс репозитория векторов документов.

    Определяет контракт для сохранения векторных представлений.
    Реализация находится в инфраструктурном слое.
    """

    async def save_all(self, rows: list[dict], batch_size: int = 100) -> int:
        """
        Сохраняет батч векторов в хранилище.

        Args:
            rows: Список словарей с данными векторов.
            batch_size: Размер одного пакета для вставки.

        Returns:
            int: Количество вставленных записей.
        """
        ...

    async def delete_by_document_id(self, document_id: str) -> int:
        """
        Удаляет все чанки документа — шаг идемпотентности векторизации.

        Вызывается один раз перед вставкой новых чанков, чтобы повторная
        векторизация перезаписывала документ, а не дублировала его.

        Args:
            document_id: ID документа, чьи чанки нужно удалить.

        Returns:
            int: Количество удалённых строк.
        """
        ...

    async def mark_indexed(
        self,
        document_id: str,
        doc_kind: str,
        chunks_count: int,
    ) -> None:
        """
        Отмечает документ проиндексированным в журнале document_index_journal.

        Args:
            document_id: ID документа в ELMA365.
            doc_kind: Тип документа.
            chunks_count: Сколько чанков записано в вектор.
        """
        ...

    async def mark_skipped(self, document_id: str, reason: str) -> bool:
        """
        Помечает документ пропущенным: индексировать нечего.

        Строку журнала создаёт сверка, поэтому здесь только обновление. Статус
        ``skipped`` удерживает документ от повторной постановки в очередь.

        Args:
            document_id: ID документа в ELMA365.
            reason: Причина пропуска (значение ``skip_reason``).

        Returns:
            bool: True, если строка журнала обновлена.
        """
        ...
