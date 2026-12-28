"""
Тестовые двойники портов sync_service.

Двойники живут в памяти: use case тестируется без PostgreSQL, сети и ELMA365.
Транзакции и savepoint эмулируются максимально просто — как счётчики, потому
что проверяется логика отбора документов, а не поведение SQLAlchemy (для этого
есть отдельные интеграционные проверки на живом контуре).
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, Sequence

from app.domain.models.document_ref import (
    ElmaApp,
    ElmaDocument,
    JournalEntry,
    JournalStatus,
    SkipReason,
    TaskDraft,
)


class FakeElma:
    """``ElmaDocumentsPort``: отдаёт заранее заданные документы по приложениям."""

    def __init__(self, documents_by_kind: dict[str, list[ElmaDocument]]) -> None:
        self._by_kind = documents_by_kind
        self.fetched: list[str] = []

    async def fetch_documents(self, app: ElmaApp) -> Sequence[ElmaDocument]:
        """Возвращает документы приложения; порядок сохраняется."""
        self.fetched.append(app.doc_kind.value)
        return list(self._by_kind.get(app.doc_kind.value, []))


class FakeJournalRead:
    """``SyncJournalReadPort``: журнал из словаря, пополняемый между циклами."""

    def __init__(self, entries: dict[str, JournalEntry] | None = None) -> None:
        self._entries = dict(entries or {})

    async def list_entries(self) -> Sequence[JournalEntry]:
        """Все строки журнала."""
        return list(self._entries.values())

    def put(self, entry: JournalEntry) -> None:
        """Добавляет/заменяет строку журнала (эмуляция работы воркера)."""
        self._entries[entry.document_id] = entry


class FakeJournalWrite:
    """``SyncJournalWritePort``: запоминает вызовы upsert."""

    def __init__(self) -> None:
        self.pending: list[tuple[str, str]] = []
        self.skipped: list[tuple[str, str, SkipReason]] = []

    async def upsert_pending(self, document_id: str, doc_kind: str) -> None:
        """Фиксирует перевод документа в ``pending``."""
        self.pending.append((document_id, doc_kind))

    async def upsert_skipped(
        self,
        document_id: str,
        doc_kind: str,
        reason: SkipReason,
    ) -> None:
        """Фиксирует пропуск документа."""
        self.skipped.append((document_id, doc_kind, reason))


class FakeTasks:
    """``TaskQueueWritePort``: повторяет семантику ``insert_task_statement``.

    Реальная вставка пропускается, если по документу уже есть незавершённая
    задача (``waiting``/``processing``). Двойник это воспроизводит: пока задача
    не «обработана» (``complete``), повторная постановка возвращает ``False``.
    Без этого тест на несколько циклов был бы неверным — настоящий контур
    защищён именно условием ``WHERE NOT EXISTS`` в SQL, а не журналом.
    """

    def __init__(self, already_in_progress: set[str] | None = None) -> None:
        self.enqueued: list[TaskDraft] = []
        self._busy = set(already_in_progress or ())

    async def enqueue(self, draft: TaskDraft) -> bool:
        """Вставляет задачу, если документ не занят незавершённой задачей."""
        if draft.document_id in self._busy:
            return False
        self._busy.add(draft.document_id)
        self.enqueued.append(draft)
        return True

    def complete(self, document_id: str) -> None:
        """Эмуляция завершения задачи воркером: документ больше не занят."""
        self._busy.discard(document_id)


class FakeUnitOfWork:
    """``SyncUnitOfWorkPort``: собран из двойников, транзакции — no-op."""

    def __init__(self, journal_write, tasks) -> None:
        self._journal_write = journal_write
        self._tasks = tasks
        self.journal_read = FakeJournalRead()

    @property
    def journal_write(self) -> FakeJournalWrite:
        """Порт записи журнала."""
        return self._journal_write

    @property
    def tasks(self) -> FakeTasks:
        """Порт очереди задач."""
        return self._tasks

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[None]:
        """Транзакция-заглушка."""
        yield

    @asynccontextmanager
    async def savepoint(self) -> AsyncIterator[None]:
        """Savepoint-заглушка."""
        yield

    async def __aenter__(self) -> "FakeUnitOfWork":
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        return None


class FakeUnitOfWorkFactory:
    """``SyncUnitOfWorkFactoryPort``: выдаёт двойник, помнящий журнал."""

    def __init__(self, entries: dict[str, JournalEntry] | None = None) -> None:
        self.journal_read = FakeJournalRead(entries)
        self.journal_write = FakeJournalWrite()
        self.tasks = FakeTasks()
        self.units = 0

    def create(self) -> FakeUnitOfWork:
        """Создаёт единицу работы, разделяя журнал чтения между вызовами."""
        self.units += 1
        uow = FakeUnitOfWork(self.journal_write, self.tasks)
        uow.journal_read = self.journal_read
        return uow


class FakeConfig:
    """``SettingsPort``: параметры цикла задаются прямо в тесте."""

    def __init__(self, max_tasks_per_cycle: int = 500, max_attempts: int = 3) -> None:
        self._max_tasks_per_cycle = max_tasks_per_cycle
        self._max_attempts = max_attempts

    @property
    def max_tasks_per_cycle(self) -> int:
        """Предохранитель на цикл."""
        return self._max_tasks_per_cycle

    @property
    def max_attempts(self) -> int:
        """Порог attempts для исключения failed."""
        return self._max_attempts


class RecordingLogger:
    """``JsonLoggerPort``: складывает события, чтобы проверять их в тестах."""

    def __init__(self) -> None:
        self.events: list[tuple[str, str, dict[str, Any]]] = []

    def _record(self, level: str, event: str, fields: dict[str, Any]) -> None:
        self.events.append((level, event, fields))

    def info(self, event: str, **fields: Any) -> None:
        """Запись INFO."""
        self._record("info", event, fields)

    def warning(self, event: str, **fields: Any) -> None:
        """Запись WARNING."""
        self._record("warning", event, fields)

    def error(self, event: str, **fields: Any) -> None:
        """Запись ERROR."""
        self._record("error", event, fields)

    def debug(self, event: str, **fields: Any) -> None:
        """Запись DEBUG."""
        self._record("debug", event, fields)

    def find(self, event: str) -> dict[str, Any] | None:
        """Поля первого события с указанным именем."""
        for _level, name, fields in self.events:
            if name == event:
                return fields
        return None


def build_document(
    app: ElmaApp,
    document_id: str,
    has_file: bool = True,
) -> ElmaDocument:
    """Собирает документ ELMA365 для теста."""
    raw: dict[str, Any] = {
        "__id": document_id,
        "__name": f"doc-{document_id}",
        "__createdAt": "2026-01-01T00:00:00Z",
        "url": f"https://elma.example.com/{app.location.code}/{document_id}",
    }
    if has_file:
        raw["__file"] = [f"file-{document_id}"]
    return ElmaDocument(document_id=document_id, app=app, raw=raw)


def build_journal_entry(
    document_id: str,
    doc_kind: str,
    status: JournalStatus,
    attempts: int = 0,
) -> JournalEntry:
    """Собирает строку журнала для теста."""
    return JournalEntry(
        document_id=document_id,
        status=status,
        attempts=attempts,
        doc_kind=doc_kind,
    )
