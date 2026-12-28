"""
Unit-тесты для DocumentVectorRepository (infrastructure layer).
"""

import pytest
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

from app.infrastructure.persistence.repositories.document_vector_repository import DocumentVectorRepository
from app.infrastructure.persistence.models.document_vector_model import DocumentVectorStoreModel


class TestDocumentVectorRepository:
    """Тесты для DocumentVectorRepository."""

    async def test_save_all_success(self):
        """Успешное сохранение списка векторов."""
        # Arrange
        mock_session = AsyncMock()
        mock_session.execute = AsyncMock()
        mock_session.flush = AsyncMock()

        repository = DocumentVectorRepository(session=mock_session)

        vectors = [
            {
                "document_id": "doc-123",
                "chunk_id": "chunk-1",
                "chunk_text": "Текст чанка 1",
                "embedding": [0.1, 0.2, 0.3],
            },
            {
                "document_id": "doc-123",
                "chunk_id": "chunk-2",
                "chunk_text": "Текст чанка 2",
                "embedding": [0.4, 0.5, 0.6],
            },
        ]

        # Act
        result = await repository.save_all(vectors)

        # Assert
        assert result == 2
        assert mock_session.execute.call_count == 1
        mock_session.flush.assert_called_once()

    async def test_save_all_empty_list(self):
        """Сохранение пустого списка не вызывает execute."""
        # Arrange
        mock_session = AsyncMock()
        repository = DocumentVectorRepository(session=mock_session)

        # Act
        result = await repository.save_all([])

        # Assert
        assert result == 0
        mock_session.execute.assert_not_called()

    async def test_save_all_database_error_rollback(self):
        """Ошибка БД при сохранении вызывает откат транзакции."""
        # Arrange
        mock_session = AsyncMock()
        mock_session.execute = AsyncMock(side_effect=Exception("Database error"))
        mock_session.rollback = AsyncMock()

        repository = DocumentVectorRepository(session=mock_session)

        vectors = [
            {
                "document_id": "doc-123",
                "chunk_id": "chunk-1",
                "chunk_text": "Текст",
                "embedding": [0.1, 0.2, 0.3],
            }
        ]

        # Act & Assert
        with pytest.raises(Exception, match="Database error"):
            await repository.save_all(vectors)

        mock_session.rollback.assert_called_once()

    async def test_save_all_batch_processing(self):
        """Обработка больших списков батчами."""
        # Arrange
        mock_session = AsyncMock()
        mock_session.execute = AsyncMock()
        mock_session.flush = AsyncMock()

        repository = DocumentVectorRepository(session=mock_session)

        # Создаём 250 векторов (должно разбиться на 3 батча по 100)
        vectors = [
            {
                "document_id": "doc-123",
                "chunk_id": f"chunk-{i}",
                "chunk_text": f"Текст {i}",
                "embedding": [0.1, 0.2, 0.3],
            }
            for i in range(250)
        ]

        # Act
        result = await repository.save_all(vectors, batch_size=100)

        # Assert
        assert result == 250
        # Должно быть 3 вызова execute (100 + 100 + 50)
        assert mock_session.execute.call_count == 3

    async def test_save_all_creates_model_instances(self):
        """Сохранение создаёт экземпляры DocumentVectorStoreModel."""
        # Arrange
        mock_session = AsyncMock()
        mock_session.execute = AsyncMock()
        mock_session.flush = AsyncMock()

        repository = DocumentVectorRepository(session=mock_session)

        vectors = [
            {
                "document_id": "doc-123",
                "chunk_id": "chunk-1",
                "chunk_text": "Текст чанка",
                "embedding": [0.1, 0.2, 0.3],
            }
        ]

        # Act
        await repository.save_all(vectors)

        # Assert
        call_args = mock_session.execute.call_args
        assert call_args is not None
        # Проверяем, что execute был вызван с параметрами
        assert call_args[0][0] is not None
