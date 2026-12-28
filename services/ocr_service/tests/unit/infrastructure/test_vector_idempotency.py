"""
Unit-тесты идемпотентности векторизации и журнала индексации.

Проверяют ключевые гарантии из services/docs/SYNC_CONTRACT.md:
- §6: повторная векторизация перезаписывает документ, а не дублирует чанки;
- §3: журнал отмечает документ проиндексированным.
"""

from unittest.mock import AsyncMock

from app.infrastructure.persistence.repositories.document_vector_repository import (
    DocumentVectorRepository,
)


class TestDeleteByDocumentId:
    """Тесты удаления прежних чанков документа."""

    async def test_delete_returns_rowcount(self):
        """Возвращает число удалённых строк из rowcount."""
        mock_session = AsyncMock()
        mock_session.execute = AsyncMock()
        mock_session.execute.return_value.rowcount = 7

        repository = DocumentVectorRepository(session=mock_session)

        deleted = await repository.delete_by_document_id("doc-123")

        assert deleted == 7
        mock_session.flush.assert_awaited_once()

    async def test_delete_passes_document_id_as_parameter(self):
        """document_id уезжает параметром, а не склейкой строки (нет SQL-инъекции)."""
        mock_session = AsyncMock()
        mock_session.execute = AsyncMock()
        mock_session.execute.return_value.rowcount = 0

        repository = DocumentVectorRepository(session=mock_session)

        await repository.delete_by_document_id("doc-abc")

        _, params = mock_session.execute.call_args[0]
        assert params == {"document_id": "doc-abc"}

    async def test_delete_none_rowcount_is_zero(self):
        """rowcount=None (драйвер не сообщил) не превращается в исключение."""
        mock_session = AsyncMock()
        mock_session.execute = AsyncMock()
        mock_session.execute.return_value.rowcount = None

        repository = DocumentVectorRepository(session=mock_session)

        assert await repository.delete_by_document_id("doc-123") == 0

    async def test_delete_error_rolls_back_and_reraises(self):
        """Ошибка БД откатывает транзакцию и пробрасывается наверх."""
        mock_session = AsyncMock()
        mock_session.execute = AsyncMock(side_effect=RuntimeError("db down"))

        repository = DocumentVectorRepository(session=mock_session)

        try:
            await repository.delete_by_document_id("doc-123")
            raise AssertionError("ожидалось исключение")
        except RuntimeError:
            pass

        mock_session.rollback.assert_awaited_once()


class TestMarkIndexed:
    """Тесты записи в журнал document_index_journal."""

    async def test_mark_indexed_writes_chunk_count(self):
        """В журнал уезжают document_id, doc_kind и число чанков."""
        mock_session = AsyncMock()
        mock_session.execute = AsyncMock()

        repository = DocumentVectorRepository(session=mock_session)

        await repository.mark_indexed(
            document_id="doc-123",
            doc_kind="incoming_contract",
            chunks_count=14,
        )

        _, params = mock_session.execute.call_args[0]
        assert params == {
            "document_id": "doc-123",
            "doc_kind": "incoming_contract",
            "chunks_count": 14,
        }
        mock_session.flush.assert_awaited_once()

    async def test_mark_indexed_accepts_zero_chunks(self):
        """Пустой документ (0 чанков) — не ошибка, а валидная запись."""
        mock_session = AsyncMock()
        mock_session.execute = AsyncMock()

        repository = DocumentVectorRepository(session=mock_session)

        await repository.mark_indexed("doc-empty", "outgoing_correspondence", 0)

        _, params = mock_session.execute.call_args[0]
        assert params["chunks_count"] == 0

    async def test_mark_indexed_error_rolls_back_and_reraises(self):
        """Ошибка журнала откатывает транзакцию и пробрасывается наверх."""
        mock_session = AsyncMock()
        mock_session.execute = AsyncMock(side_effect=RuntimeError("db down"))

        repository = DocumentVectorRepository(session=mock_session)

        try:
            await repository.mark_indexed("doc-123", "incoming_contract", 3)
            raise AssertionError("ожидалось исключение")
        except RuntimeError:
            pass

        mock_session.rollback.assert_awaited_once()
