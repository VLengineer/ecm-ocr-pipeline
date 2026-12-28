"""
Порты (интерфейсы) домена sync_service.

Домен объявляет, что ему нужно от внешнего мира. Реализации живут в
``app/infrastructure``. Ни один порт не упоминает SQLAlchemy, httpx или FastAPI —
это позволяет подменять зависимости в тестах без поднятия БД и сети.
"""

from __future__ import annotations

from types import TracebackType
from typing import Any, AsyncContextManager, Protocol, Sequence, runtime_checkable

from app.domain.models.document_ref import (
    ElmaApp,
    ElmaDocument,
    JournalEntry,
    SkipReason,
    TaskDraft,
)


@runtime_checkable
class ElmaDocumentsPort(Protocol):
    """Источник документов ELMA365 (адаптер внешней системы)."""

    async def fetch_documents(self, app: ElmaApp) -> Sequence[ElmaDocument]:
        """Возвращает ПОЛНЫЙ список документов приложения.

        Реализация обязана выполнять постраничный обход и НЕ терять документы:
        одиночный запрос с большим ``size`` молча обрезает выдачу (контракт §9,
        ``ELMA_PAGE_SIZE``).

        Raises:
            ElmaApiError: если ни одна попытка обхода не удалась.
        """
        ...


@runtime_checkable
class SyncJournalReadPort(Protocol):
    """Чтение журнала ``document_index_journal``."""

    async def list_entries(self) -> Sequence[JournalEntry]:
        """Возвращает ВСЕ строки журнала.

        Журнал ограничен числом документов контура (единицы тысяч), поэтому
        полная выборка дешевле, чем запрос «какие из нескольких тысяч id уже indexed»:
        один round-trip вместо передачи всего списка id в SQL.
        """
        ...


@runtime_checkable
class SyncJournalWritePort(Protocol):
    """Запись журнала ``document_index_journal`` (идемпотентный UPSERT)."""

    async def upsert_pending(self, document_id: str, doc_kind: str) -> None:
        """UPSERT ``status='pending'``. Повторный запуск не создаёт дубль (§3)."""
        ...

    async def upsert_skipped(
        self,
        document_id: str,
        doc_kind: str,
        reason: SkipReason,
    ) -> None:
        """UPSERT ``status='skipped'`` c ``skip_reason`` (§3, §7)."""
        ...


@runtime_checkable
class TaskQueueWritePort(Protocol):
    """Запись очереди ``task``. sync_service только наполняет очередь (§2)."""

    async def enqueue(self, draft: TaskDraft) -> bool:
        """Вставляет задачу в ``task`` со ``state='waiting'``.

        Returns:
            ``True``, если строка действительно вставлена; ``False``, если для
            документа уже есть незавершённая задача и постановка пропущена.
        """
        ...


@runtime_checkable
class SyncUnitOfWorkPort(Protocol):
    """Единица работы синхронизации.

    Транзакция открывается на уровне use case (§ задание). Одна транзакция —
    один документ: задача в ``task`` и строка журнала коммитятся вместе, иначе
    при сбое посередине журнал разъедется с очередью.
    """

    @property
    def journal_read(self) -> SyncJournalReadPort:
        """Чтение журнала в текущем соединении."""
        ...

    @property
    def journal_write(self) -> SyncJournalWritePort:
        """Запись журнала."""
        ...

    @property
    def tasks(self) -> TaskQueueWritePort:
        """Очередь задач."""
        ...

    def transaction(self) -> AsyncContextManager[None]:
        """Открывает транзакцию: commit на выходе, rollback при исключении."""
        ...

    def savepoint(self) -> AsyncContextManager[None]:
        """Открывает SAVEPOINT внутри текущей транзакции.

        Нужен, чтобы ошибка на одном документе не откатывала уже записанные
        документы пачки: исключение откатывает только savepoint.
        """
        ...

    async def __aenter__(self) -> "SyncUnitOfWorkPort":
        ...

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        ...


@runtime_checkable
class SyncUnitOfWorkFactoryPort(Protocol):
    """Фабрика единиц работы. Позволяет use case не знать про сессии SQLAlchemy."""

    def create(self) -> SyncUnitOfWorkPort:
        """Создаёт новую единицу работы (сессию БД)."""
        ...


@runtime_checkable
class JsonLoggerPort(Protocol):
    """Минимальный интерфейс логгера, чтобы use case не зависел от stdlib logging."""

    def info(self, event: str, **fields: Any) -> None:
        """Структурная запись уровня INFO."""
        ...

    def warning(self, event: str, **fields: Any) -> None:
        """Структурная запись уровня WARNING."""
        ...

    def error(self, event: str, **fields: Any) -> None:
        """Структурная запись уровня ERROR."""
        ...

    def debug(self, event: str, **fields: Any) -> None:
        """Структурная запись уровня DEBUG."""
        ...


@runtime_checkable
class SettingsPort(Protocol):
    """Параметры цикла сверки, нужные use case (без доступа к секретам)."""

    @property
    def max_tasks_per_cycle(self) -> int:
        """Предохранитель ``SYNC_MAX_TASKS_PER_CYCLE`` (§9)."""
        ...

    @property
    def max_attempts(self) -> int:
        """Порог ``attempts`` для исключения ``failed`` документов (§7)."""
        ...
