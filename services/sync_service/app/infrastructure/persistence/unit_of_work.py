"""
Единица работы (Unit of Work) sync_service.

Зачем она нужна:

* Транзакция открывается на уровне use case, а не в репозитории — так требует
  задание. Use case получает порты и не знает, что под ними SQLAlchemy.
* ``SAVEPOINT`` на документ: ошибка записи одного документа не откатывает уже
  записанные документы пачки. Без savepoint первая же ошибка БД уничтожала бы
  весь батч из 100 документов.
* Ошибки драйвера заворачиваются в ``PersistenceError``: application слой
  ловит доменный тип и не зависит от ``sqlalchemy.exc``.

Работа идёт через ``AsyncConnection``, а не через ORM-сессию: сервис пишет
сырой SQL, ORM здесь не нужна. Это не стилистический выбор — проверено на
живой БД, что ``Session.begin_nested()`` оставляет внешнюю транзакцию в
состоянии «aborted», и после первой ошибки весь батч отваливается с
``current transaction is aborted``. ``AsyncConnection.begin_nested()``
откатывает ровно свой savepoint, и транзакция продолжает работать.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from types import TracebackType

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from app.domain.errors import PersistenceError
from app.infrastructure.persistence.repositories import (
    DocumentIndexJournalRepository,
    TaskQueueRepository,
)

logger = logging.getLogger(__name__)


class SyncUnitOfWork:
    """Единица работы, владеющая одним соединением SQLAlchemy."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine
        self._connection: AsyncConnection | None = None
        self._journal: DocumentIndexJournalRepository | None = None
        self._tasks: TaskQueueRepository | None = None

    async def __aenter__(self) -> "SyncUnitOfWork":
        """Открывает соединение с БД.

        Raises:
            PersistenceError: если соединение не установлено.
        """
        try:
            self._connection = await self._engine.connect()
        except SQLAlchemyError as error:
            self._connection = None
            raise PersistenceError(f"соединение с БД: {error}") from error
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        """Закрывает соединение. Незакоммиченное откатывается драйвером."""
        await self._safe_close()

    @property
    def journal_read(self) -> DocumentIndexJournalRepository:
        """Репозиторий чтения журнала."""
        return self._journal_repository

    @property
    def journal_write(self) -> DocumentIndexJournalRepository:
        """Репозиторий записи журнала."""
        return self._journal_repository

    @property
    def tasks(self) -> TaskQueueRepository:
        """Репозиторий очереди задач."""
        return self._task_repository

    @property
    def _journal_repository(self) -> DocumentIndexJournalRepository:
        """Ленивая инициализация репозитория журнала."""
        if self._journal is None:
            self._journal = DocumentIndexJournalRepository(self._require_connection())
        return self._journal

    @property
    def _task_repository(self) -> TaskQueueRepository:
        """Ленивая инициализация репозитория задач."""
        if self._tasks is None:
            self._tasks = TaskQueueRepository(self._require_connection())
        return self._tasks

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[None]:
        """Транзакция: commit при успехе, rollback при исключении.

        Raises:
            PersistenceError: при ошибке commit/rollback или вложенном вызове.
        """
        connection = self._require_connection()
        if connection.in_transaction():
            raise PersistenceError("транзакция уже открыта")
        try:
            async with connection.begin():
                yield
        except SQLAlchemyError as error:
            raise PersistenceError(f"транзакция: {error}") from error

    @asynccontextmanager
    async def savepoint(self) -> AsyncIterator[None]:
        """SAVEPOINT вокруг одного документа.

        Исключение откатывает только этот savepoint: остальные документы
        транзакции остаются записанными.
        """
        connection = self._require_connection()
        if not connection.in_transaction():
            # Запись вне транзакции недопустима: незакоммиченные строки
            # потерялись бы молча, и журнал разошёлся бы с очередью задач.
            raise PersistenceError("savepoint запрошен вне транзакции")
        try:
            async with connection.begin_nested():
                yield
        except SQLAlchemyError as error:
            raise PersistenceError(f"запись документа: {error}") from error

    def _require_connection(self) -> AsyncConnection:
        """Возвращает соединение или падает, если ``__aenter__`` не выполнялся."""
        if self._connection is None:
            raise PersistenceError("соединение с БД не открыто")
        return self._connection

    async def _safe_close(self) -> None:
        """Закрывает соединение, гася вторичные ошибки закрытия."""
        if self._connection is None:
            return
        connection, self._connection = self._connection, None
        try:
            await connection.close()
        except SQLAlchemyError as error:
            # Исходная ошибка важнее ошибки закрытия: сообщаем и продолжаем.
            logger.warning("Закрытие соединения с БД не удалось: %s", error)


class SyncUnitOfWorkFactory:
    """Фабрика единиц работы поверх ``AsyncEngine``."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    def create(self) -> SyncUnitOfWork:
        """Создаёт новую единицу работы."""
        return SyncUnitOfWork(self._engine)


__all__ = ["SyncUnitOfWork", "SyncUnitOfWorkFactory"]
