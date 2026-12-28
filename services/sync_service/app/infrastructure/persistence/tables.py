"""
Схемы таблиц, которыми пользуется sync_service, для сырого SQL.

Таблицы созданы миграциями ``services/init_db`` и являются ОБЩИМИ для
``ocr_service`` и ``worker_service``. sync_service их не создаёт и не меняет:
он только читает журнал и вставляет строки. Имена таблиц и колонок заданы
здесь один раз — чтобы не разбрасывать SQL-строки по репозиториям.

``document_index_journal`` — ``services/init_db/07_init_document_index_journal.sql``.
``task`` — ``services/init_db/01_init_task_table.sql`` + 03…08.
"""

from __future__ import annotations

from sqlalchemy import (
    Column,
    DateTime,
    Integer,
    JSON,
    MetaData,
    String,
    Table,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID

#: Метаданные только для описания чужих таблиц: ``create_all`` не вызывается.
metadata = MetaData()

#: Журнал индексации — источник правды для сверки (контракт §3).
document_index_journal = Table(
    "document_index_journal",
    metadata,
    Column("document_id", String(50), primary_key=True),
    Column("doc_kind", String(50), nullable=False),
    Column("status", String(16), nullable=False),
    Column("chunks_count", Integer, nullable=False),
    Column("skip_reason", String(64)),
    Column("attempts", Integer, nullable=False),
    Column("last_error", Text),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    Column("indexed_at", DateTime(timezone=True)),
)

#: Очередь задач (контракт §2).
task = Table(
    "task",
    metadata,
    Column("id", UUID(as_uuid=True), primary_key=True),
    Column("document_id", String, nullable=False),
    Column("document_type", String(50)),
    Column("state", String(16), nullable=False),
    Column("retry_count", Integer, nullable=False),
    Column("base64_document", JSON),
    Column("call_type", String(50), nullable=False),
    Column("metadata", JSONB),
    Column("next_retry_at", DateTime(timezone=True)),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
)


def upsert_pending_statement() -> object:
    """UPSERT журнала: ``status='pending'`` (контракт §3, §6).

    Идемпотентность обязательна: сервис может запускаться многократно, и
    повторный цикл не должен ни падать на конфликте первичного ключа, ни
    сбрасывать ``attempts`` (иначе документ, у которого исчерпаны попытки,
    бесконечно возвращался бы в работу).

    ``doc_kind`` и ``status`` обновляются; ``updated_at`` — всегда. Счётчики
    ``attempts``/``chunks_count``/``indexed_at``/``skip_reason`` не трогаются.
    """
    return text(
        """
        INSERT INTO document_index_journal
            (document_id, doc_kind, status, skip_reason, created_at, updated_at)
        VALUES
            (:document_id, :doc_kind, 'pending', NULL, now(), now())
        ON CONFLICT (document_id) DO UPDATE
        SET status      = 'pending',
            doc_kind    = EXCLUDED.doc_kind,
            skip_reason = NULL,
            updated_at  = now()
        """
    )


def upsert_skipped_statement() -> object:
    """UPSERT журнала: ``status='skipped'`` и ``skip_reason`` (контракт §3, §7).

    Повторная пометка skipped — не ошибка, но перезаписывать строку со статусом
    ``indexed`` нельзя: если документ уже в RAG, пометка «нет файла» его
    потеряет. Условие в ``WHERE`` защищает от этого.
    """
    return text(
        """
        INSERT INTO document_index_journal
            (document_id, doc_kind, status, skip_reason, created_at, updated_at)
        VALUES
            (:document_id, :doc_kind, 'skipped', :skip_reason, now(), now())
        ON CONFLICT (document_id) DO UPDATE
        SET status      = 'skipped',
            doc_kind    = EXCLUDED.doc_kind,
            skip_reason = EXCLUDED.skip_reason,
            updated_at  = now()
        WHERE document_index_journal.status <> 'indexed'
        """
    )


def insert_task_statement() -> object:
    """INSERT задачи в очередь ``task`` (контракт §2, §4, §5).

    ``state='waiting'``, ``retry_count=0``, ``metadata`` — JSONB. ``id``,
    ``created_at`` и ``updated_at`` заполняются значениями по умолчанию БД.

    Строка не пишется, если документ уже в работе у ``worker_service``.
    Признак «в работе» (контракт §7): ``waiting``, ``processing`` либо
    ``error`` с назначенным ``next_retry_at`` — во всех этих случаях воркер
    сам повторит задачу, и дублирующая постановка от sync_service не нужна.

    Задача в ``error`` БЕЗ ``next_retry_at`` — окончательно проваленная
    (``worker_service.mark_task_permanently_failed``): воркер её больше не
    возьмёт, поэтому повторная постановка обязана пройти, иначе документ
    зависнет навсегда.

    Идентификатор передаётся ДВУМЯ параметрами (``:document_id`` для вставки и
    ``:existing_document_id`` для проверки): один параметр в двух местах
    заставляет asyncpg выводить единый тип для позиции, и PostgreSQL отвечает
    ``inconsistent types deduced for parameter $1`` — проверено на живом контуре.

    ``ON CONFLICT DO NOTHING`` страхует гонку между двумя постановщиками:
    частичный уникальный индекс ``ux_task_one_active_per_document``
    (миграция 14) не даст вставить вторую активную задачу по документу, а
    синхронизация просто получит ``rowcount = 0`` вместо ошибки БД.
    """
    return text(
        """
        INSERT INTO task
            (document_id, document_type, state, retry_count, call_type, metadata)
        SELECT
            :document_id, :document_type, :state, 0, :call_type, CAST(:metadata AS jsonb)
        WHERE NOT EXISTS (
            SELECT 1
            FROM task
            WHERE document_id = :existing_document_id
              AND (
                    state IN ('waiting', 'processing')
                 OR (state = 'error' AND next_retry_at IS NOT NULL)
              )
        )
        ON CONFLICT DO NOTHING
        """
    )


def select_journal_entries_statement() -> object:
    """Полная выгрузка журнала: строк не больше, чем документов в контуре."""
    return text(
        """
        SELECT document_id, doc_kind, status, attempts
        FROM document_index_journal
        """
    )
