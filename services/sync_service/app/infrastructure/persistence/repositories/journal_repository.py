"""
Репозиторий журнала индексации ``document_index_journal``.

SQL написан через ``sqlalchemy.text()``, потому что нужны ``ON CONFLICT``
и условное обновление — ORM выражает это неудобно и непрозрачно. Описание
схемы — в ``app/infrastructure/persistence/tables.py``.

Репозиторий не управляет транзакцией: commit/rollback делает единица работы,
которую открывает use case.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from typing import Any

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncConnection

from app.domain.errors import PersistenceError
from app.domain.models.document_ref import JournalEntry, JournalStatus, SkipReason
from app.infrastructure.persistence import tables
from app.infrastructure.persistence.statements import resolve_statement

logger = logging.getLogger(__name__)


class DocumentIndexJournalRepository:
    """Чтение и идемпотентная запись журнала."""

    def __init__(
        self,
        connection: AsyncConnection,
        *,
        statement_provider: Callable[[str], Any] | None = None,
    ) -> None:
        """
        Args:
            connection: Активное соединение SQLAlchemy.
            statement_provider: Переопределение фабрики SQL-выражений — точка
                подмены в тестах, которым не нужна реальная БД.
        """
        self._connection = connection
        self._statements = statement_provider or resolve_statement

    async def list_entries(self) -> Sequence[JournalEntry]:
        """Возвращает все строки журнала.

        Полная выгрузка дешевле, чем передача трёх тысяч id в SQL: строк в
        журнале ровно столько, сколько документов в контуре.

        Raises:
            PersistenceError: при ошибке БД.
        """
        try:
            result = await self._connection.execute(
                self._statements("select_journal_entries"),
            )
        except SQLAlchemyError as error:
            raise PersistenceError(f"чтение журнала: {error}") from error
        return [_to_journal_entry(row) for row in result.mappings()]

    async def upsert_pending(self, document_id: str, doc_kind: str) -> None:
        """UPSERT ``status='pending'`` — идемпотентно (контракт §3).

        Raises:
            PersistenceError: при ошибке БД.
        """
        await self._execute(
            "upsert_pending",
            {"document_id": document_id, "doc_kind": doc_kind},
        )

    async def upsert_skipped(
        self,
        document_id: str,
        doc_kind: str,
        reason: SkipReason,
    ) -> None:
        """UPSERT ``status='skipped'`` с ``skip_reason`` (контракт §3, §7).

        Raises:
            PersistenceError: при ошибке БД.
        """
        await self._execute(
            "upsert_skipped",
            {
                "document_id": document_id,
                "doc_kind": doc_kind,
                "skip_reason": reason.value,
            },
        )

    async def _execute(self, statement_name: str, params: dict[str, Any]) -> None:
        """Выполняет запись, оборачивая ошибку БД в ``PersistenceError``."""
        try:
            await self._connection.execute(self._statements(statement_name), params)
        except SQLAlchemyError as error:
            raise PersistenceError(f"{statement_name}: {error}") from error


def _to_journal_entry(row: Any) -> JournalEntry:
    """Маппит строку журнала в доменную модель.

    Неизвестный статус трактуется как ``pending``: безопаснее поставить задачу
    повторно, чем молча и навсегда исключить документ из сверки.
    """
    raw_status = row["status"]
    try:
        status = JournalStatus(raw_status)
    except ValueError:
        logger.warning(
            "Неизвестный статус журнала, трактую как pending: document_id=%s, status=%s",
            row["document_id"],
            raw_status,
        )
        status = JournalStatus.PENDING
    return JournalEntry(
        document_id=row["document_id"],
        status=status,
        attempts=int(row["attempts"] or 0),
        doc_kind=row["doc_kind"],
    )


__all__ = ["DocumentIndexJournalRepository"]
