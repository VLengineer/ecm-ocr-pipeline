"""
Репозиторий очереди задач ``task``.

sync_service только наполняет очередь (контракт §2): он не переводит задачи
в ``processing`` и не вызывает n8n — это делает ``worker_service``.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncConnection

from app.domain.errors import PersistenceError
from app.domain.models.document_ref import TaskDraft
from app.infrastructure.persistence.statements import resolve_statement


class TaskQueueRepository:
    """Запись задач в очередь ``task``."""

    def __init__(
        self,
        connection: AsyncConnection,
        *,
        statement_provider: Callable[[str], Any] | None = None,
    ) -> None:
        """
        Args:
            connection: Активное соединение SQLAlchemy.
            statement_provider: Переопределение фабрики SQL-выражений для тестов.
        """
        self._connection = connection
        self._statements = statement_provider or resolve_statement

    async def enqueue(self, draft: TaskDraft) -> bool:
        """Вставляет задачу в ``task`` со ``state='waiting'``.

        Повторная постановка пропускается, если документ уже в работе у воркера
        (``waiting``, ``processing`` или ``error`` с назначенным ``next_retry_at``):
        воркер повторит такую задачу сам, и дубль только засорит очередь.
        Окончательно проваленная задача (``error`` без ``next_retry_at``) не
        блокирует повтор — иначе документ завис бы навсегда.

        Returns:
            ``True``, если строка вставлена; ``False``, если постановка пропущена.

        Raises:
            PersistenceError: при ошибке БД.
        """
        params: dict[str, Any] = {
            "document_id": draft.document_id,
            "existing_document_id": draft.document_id,
            "document_type": draft.document_type,
            "state": draft.state,
            "call_type": draft.call_type,
            "metadata": json.dumps(draft.metadata, ensure_ascii=False, default=str),
        }
        try:
            result = await self._connection.execute(
                self._statements("insert_task"),
                params,
            )
        except SQLAlchemyError as error:
            raise PersistenceError(
                f"постановка задачи {draft.document_id} ({draft.call_type}): {error}",
            ) from error
        return bool(result.rowcount)


__all__ = ["TaskQueueRepository"]
