"""Единица работы analytics_service.

Транзакция открывается на уровне use case. Внешние вызовы (ELMA365, n8n)
выполняются ДО открытия транзакции — сети внутри транзакции нет.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from types import TracebackType

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from app.domain.errors import PersistenceError
from app.infrastructure.persistence.closed_repository import ClosedRunRepository
from app.infrastructure.persistence.project_repository import (
    ProjectRunRepository,
    ProjectVectorRepository,
)
from app.infrastructure.persistence.repository import AnalyticsRepository


class AnalyticsUnitOfWork:
    """Единица работы поверх ``AsyncConnection``."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine
        self._connection: AsyncConnection | None = None
        self._repository: AnalyticsRepository | None = None
        self._closed_repository: ClosedRunRepository | None = None
        self._project_repository: ProjectRunRepository | None = None
        self._project_vector_repository: ProjectVectorRepository | None = None

    async def __aenter__(self) -> "AnalyticsUnitOfWork":
        """Открывает соединение.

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
        """Закрывает соединение."""
        if self._connection is None:
            return
        connection, self._connection = self._connection, None
        try:
            await connection.close()
        except SQLAlchemyError:
            # Исходная ошибка важнее ошибки закрытия.
            pass

    @property
    def repository(self) -> AnalyticsRepository:
        """Репозиторий в текущем соединении."""
        if self._repository is None:
            self._repository = AnalyticsRepository(self._require_connection())
        return self._repository

    @property
    def closed_repository(self) -> ClosedRunRepository:
        """Репозиторий отчёта по закрытым сделкам в текущем соединении."""
        if self._closed_repository is None:
            self._closed_repository = ClosedRunRepository(self._require_connection())
        return self._closed_repository

    @property
    def project_repository(self) -> ProjectRunRepository:
        """Репозиторий отчёта по проектам в текущем соединении."""
        if self._project_repository is None:
            self._project_repository = ProjectRunRepository(
                self._require_connection(),
            )
        return self._project_repository

    @property
    def project_vector_repository(self) -> ProjectVectorRepository:
        """Чтение векторных текстов документов в текущем соединении."""
        if self._project_vector_repository is None:
            self._project_vector_repository = ProjectVectorRepository(
                self._require_connection(),
            )
        return self._project_vector_repository

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[None]:
        """Транзакция: commit на выходе, rollback при исключении.

        Raises:
            PersistenceError: при ошибке БД или вложенном вызове.
        """
        connection = self._require_connection()
        if connection.in_transaction():
            raise PersistenceError("транзакция уже открыта")
        try:
            async with connection.begin():
                yield
        except SQLAlchemyError as error:
            raise PersistenceError(f"транзакция: {error}") from error

    def _require_connection(self) -> AsyncConnection:
        """Соединение либо PersistenceError."""
        if self._connection is None:
            raise PersistenceError("соединение с БД не открыто")
        return self._connection


class AnalyticsUnitOfWorkFactory:
    """Фабрика единиц работы поверх ``AsyncEngine``."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    def create(self) -> AnalyticsUnitOfWork:
        """Создаёт новую единицу работы."""
        return AnalyticsUnitOfWork(self._engine)


__all__ = ["AnalyticsUnitOfWork", "AnalyticsUnitOfWorkFactory"]
