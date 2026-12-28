"""
Document vector repository implementation.

Инфраструктурный слой: реализация репозитория векторов документов через raw SQL.
Использует raw SQL через sqlalchemy.text(), потому что тип VECTOR(768)
не поддерживается SQLAlchemy без расширения pgvector.
"""

import json
import logging

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)

_DEFAULT_BATCH_SIZE = 100

_INSERT_SQL = text("""
    INSERT INTO document_vector_store
        (document_id, response_id, counterparty_id, content, embedding, metadata)
    VALUES
        (:document_id, :response_id, :counterparty_id, :content, CAST(:embedding AS vector), :metadata)
""")

_DELETE_BY_DOCUMENT_ID_SQL = text("""
    DELETE FROM document_vector_store
    WHERE document_id = :document_id
""")


_UPSERT_JOURNAL_SQL = text("""
    INSERT INTO document_index_journal
        (document_id, doc_kind, status, chunks_count, attempts, indexed_at, updated_at)
    VALUES
        (:document_id, :doc_kind, 'indexed', :chunks_count, 1, now(), now())
    ON CONFLICT (document_id) DO UPDATE SET
        doc_kind     = EXCLUDED.doc_kind,
        status       = 'indexed',
        chunks_count = EXCLUDED.chunks_count,
        attempts     = document_index_journal.attempts + 1,
        last_error   = NULL,
        skip_reason  = NULL,
        indexed_at   = now(),
        updated_at   = now()
""")

_MARK_SKIPPED_SQL = text("""
    UPDATE document_index_journal
       SET status      = 'skipped',
           skip_reason = :reason,
           last_error  = NULL,
           updated_at  = now()
     WHERE document_id = :document_id
""")


class DocumentVectorRepository:
    """Репозиторий для сохранения векторных представлений документов."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def delete_by_document_id(self, document_id: str) -> int:
        """
        Удаляет все чанки документа (идемпотентность векторизации).

        Вызывается ОДИН раз перед вставкой чанков документа, а не внутри
        save_all: save_all работает батчами, и удаление внутри него стёрло бы
        уже вставленные батчи того же документа.

        Без этого повторная векторизация документа добавляла бы вторую копию
        всех чанков. Именно так накопились дубли исходящих писем.

        Args:
            document_id: ID документа, чьи чанки нужно удалить.

        Returns:
            int: Количество удалённых строк.

        Raises:
            Exception: При ошибке БД (транзакция откатывается).
        """
        try:
            result = await self._session.execute(
                _DELETE_BY_DOCUMENT_ID_SQL, {"document_id": document_id}
            )
            await self._session.flush()
            deleted = result.rowcount or 0
            if deleted:
                logger.info(
                    "Удалены прежние чанки документа: document_id=%s, deleted=%d",
                    document_id,
                    deleted,
                )
            return deleted
        except Exception as exc:
            await self._session.rollback()
            logger.error(
                "Ошибка удаления прежних чанков: document_id=%s, error=%s",
                document_id,
                type(exc).__name__,
            )
            raise

    async def save_all(self, rows: list[dict], batch_size: int = _DEFAULT_BATCH_SIZE) -> int:
        """
        Сохраняет батч векторов в таблицу document_vector_store.

        Args:
            rows: Список словарей с ключами:
                - document_id (str, required)
                - response_id (str | None)
                - counterparty_id (str | None)
                - content (str | None)
                - embedding (str — строковое представление вектора, например "[0.1, 0.2, ...]")
                - metadata (dict | None)
            batch_size: Размер одного пакета для executemany (по умолчанию 100).

        Returns:
            int: Количество вставленных записей.
        """
        if not rows:
            return 0

        if batch_size <= 0:
            batch_size = _DEFAULT_BATCH_SIZE

        total_inserted = 0
        document_id = rows[0].get("document_id", "N/A")

        try:
            for batch_start in range(0, len(rows), batch_size):
                batch = rows[batch_start : batch_start + batch_size]
                params_list = [
                    {
                        "document_id": row["document_id"],
                        "response_id": row.get("response_id"),
                        "counterparty_id": row.get("counterparty_id"),
                        "content": row.get("content"),
                        "embedding": row["embedding"],
                        "metadata": json.dumps(row["metadata"]) if row.get("metadata") is not None else None,
                    }
                    for row in batch
                ]

                await self._session.execute(_INSERT_SQL, params_list)
                total_inserted += len(params_list)
                logger.info(
                    "Сохранён пакет векторов: document_id=%s, batch_size=%d, total_inserted=%d",
                    document_id,
                    len(params_list),
                    total_inserted,
                )

            await self._session.flush()
        except Exception as exc:
            # Откатываем транзакцию, чтобы соединение не осталось
            # в «грязном» состоянии и не удерживало ресурсы пула
            await self._session.rollback()
            logger.error(
                "Ошибка БД при сохранении векторов: document_id=%s, inserted=%d, error=%s",
                document_id,
                total_inserted,
                type(exc).__name__,
            )
            raise

        self._session.expire_all()
        logger.info(
            "Сохранено %d векторов для document_id=%s",
            total_inserted,
            document_id,
        )
        return total_inserted

    async def mark_indexed(
        self,
        document_id: str,
        doc_kind: str,
        chunks_count: int,
    ) -> None:
        """
        Отмечает документ проиндексированным в журнале document_index_journal.

        Уникальность «документ уже в RAG» обеспечивает именно журнал, а не
        векторное хранилище: там на документ приходится много чанков, и
        UNIQUE(document_id) схлопнул бы их в одну строку.

        Пустой текст (chunks_count = 0) — не ошибка: документ помечается
        indexed, чтобы его не пытались индексировать бесконечно.

        Args:
            document_id: ID документа в ELMA365.
            doc_kind: Тип документа (см. SYNC_CONTRACT.md §1).
            chunks_count: Сколько чанков записано в вектор.

        Raises:
            Exception: При ошибке БД (транзакция откатывается).
        """
        try:
            await self._session.execute(
                _UPSERT_JOURNAL_SQL,
                {
                    "document_id": document_id,
                    "doc_kind": doc_kind,
                    "chunks_count": chunks_count,
                },
            )
            await self._session.flush()
            logger.info(
                "Журнал обновлён: document_id=%s, doc_kind=%s, chunks=%d",
                document_id,
                doc_kind,
                chunks_count,
            )
        except Exception as exc:
            await self._session.rollback()
            logger.error(
                "Ошибка обновления журнала индексации: document_id=%s, error=%s",
                document_id,
                type(exc).__name__,
            )
            raise

    async def mark_skipped(self, document_id: str, reason: str) -> bool:
        """
        Помечает документ пропущенным: индексировать нечего.

        Строку журнала создаёт сверка вместе с постановкой задачи, поэтому
        здесь только UPDATE: если строки нет, документ ей неизвестен, и
        создавать её задним числом нельзя. Статус ``skipped`` удерживает
        документ от повторной постановки в очередь (см. SYNC_CONTRACT.md §3).

        Args:
            document_id: ID документа в ELMA365.
            reason: Причина пропуска (значение ``skip_reason``).

        Returns:
            bool: True, если строка журнала обновлена.

        Raises:
            Exception: При ошибке БД (транзакция откатывается).
        """
        try:
            result = await self._session.execute(
                _MARK_SKIPPED_SQL,
                {"document_id": document_id, "reason": reason},
            )
            await self._session.flush()
        except Exception as exc:
            await self._session.rollback()
            logger.error(
                "Ошибка пометки документа пропущенным: document_id=%s, error=%s",
                document_id,
                type(exc).__name__,
            )
            raise

        updated = bool(result.rowcount)
        logger.info(
            "Журнал обновлён: document_id=%s, status=skipped, reason=%s, updated=%s",
            document_id,
            reason,
            updated,
        )
        return updated
