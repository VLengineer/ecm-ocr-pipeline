"""
Unit-тесты для ProcessDocumentUseCase (application layer).
"""

import pytest
from unittest.mock import AsyncMock, MagicMock

from app.application.use_cases.process_document_use_case import ProcessDocumentUseCase
from app.application.dto.requests import ProcessDocumentRequest
from app.application.dto.responses import ProcessDocumentResponse
from app.infrastructure.converters.document_converter import DocumentConverter, DocumentType
from app.infrastructure.persistence.repositories.task_repository import TaskRepository


class TestProcessDocumentUseCase:
    """Тесты для ProcessDocumentUseCase."""

    async def test_processing_pdf_document_success(self):
        """Успешная обработка PDF документа."""
        # Arrange
        mock_task_repository = AsyncMock(spec=TaskRepository)
        mock_converter = MagicMock(spec=DocumentConverter)

        mock_converter.detect_document_type.return_value = DocumentType.PDF
        mock_converter.convert_pdf_to_images.return_value = ["page1", "page2"]
        mock_task_repository.add_task.return_value = MagicMock(id="task-123")

        use_case = ProcessDocumentUseCase(
            task_repository=mock_task_repository,
            document_converter=mock_converter,
        )

        request = ProcessDocumentRequest(
            document_id="doc-123",
            document_base64="pdf_base64_data",
            document_type="contract",
        )

        # Act
        result = await use_case.execute(request)

        # Assert
        mock_converter.detect_document_type.assert_called_once_with("pdf_base64_data")
        mock_converter.convert_pdf_to_images.assert_called_once_with("pdf_base64_data")
        mock_task_repository.add_task.assert_called_once()
        assert result.success is True
        assert result.task_id == "task-123"

    async def test_processing_word_document_success(self):
        """Успешная обработка Word документа."""
        # Arrange
        mock_task_repository = AsyncMock(spec=TaskRepository)
        mock_converter = MagicMock(spec=DocumentConverter)

        mock_converter.detect_document_type.return_value = DocumentType.WORD
        mock_converter.convert_word_to_pdf.return_value = "pdf_base64"
        mock_converter.convert_pdf_to_images.return_value = ["page1"]
        mock_task_repository.add_task.return_value = MagicMock(id="task-123")

        use_case = ProcessDocumentUseCase(
            task_repository=mock_task_repository,
            document_converter=mock_converter,
        )

        request = ProcessDocumentRequest(
            document_id="doc-123",
            document_base64="word_base64_data",
        )

        # Act
        result = await use_case.execute(request)

        # Assert
        mock_converter.convert_word_to_pdf.assert_called_once_with("word_base64_data")
        mock_converter.convert_pdf_to_images.assert_called_once_with("pdf_base64")
        assert result.success is True

    async def test_processing_image_document_success(self):
        """Успешная обработка изображения."""
        # Arrange
        mock_task_repository = AsyncMock(spec=TaskRepository)
        mock_converter = MagicMock(spec=DocumentConverter)

        mock_converter.detect_document_type.return_value = DocumentType.IMAGE
        mock_task_repository.add_task.return_value = MagicMock(id="task-123")

        use_case = ProcessDocumentUseCase(
            task_repository=mock_task_repository,
            document_converter=mock_converter,
        )

        request = ProcessDocumentRequest(
            document_id="doc-123",
            document_base64="image_base64_data",
        )

        # Act
        result = await use_case.execute(request)

        # Assert
        mock_task_repository.add_task.assert_called_once()
        call_args = mock_task_repository.add_task.call_args
        assert call_args[1]["base64_document"] == ["image_base64_data"]
        assert result.success is True

    async def test_processing_conversion_error_returns_failed_response(self):
        """Ошибка конвертации документа возвращает failed response."""
        # Arrange
        mock_task_repository = AsyncMock(spec=TaskRepository)
        mock_converter = MagicMock(spec=DocumentConverter)

        mock_converter.detect_document_type.return_value = DocumentType.PDF
        mock_converter.convert_pdf_to_images.side_effect = Exception("Conversion failed")

        use_case = ProcessDocumentUseCase(
            task_repository=mock_task_repository,
            document_converter=mock_converter,
        )

        request = ProcessDocumentRequest(
            document_id="doc-123",
            document_base64="invalid_data",
        )

        # Act
        result = await use_case.execute(request)

        # Assert
        assert result.success is False
        assert "Conversion failed" in result.message
        mock_task_repository.add_task.assert_not_called()

    async def test_processing_database_error_returns_failed_response(self):
        """Ошибка создания задачи в БД возвращает failed response."""
        # Arrange
        mock_task_repository = AsyncMock(spec=TaskRepository)
        mock_converter = MagicMock(spec=DocumentConverter)

        mock_converter.detect_document_type.return_value = DocumentType.PDF
        mock_converter.convert_pdf_to_images.return_value = ["page1"]
        mock_task_repository.add_task.side_effect = Exception("Database error")

        use_case = ProcessDocumentUseCase(
            task_repository=mock_task_repository,
            document_converter=mock_converter,
        )

        request = ProcessDocumentRequest(
            document_id="doc-123",
            document_base64="pdf_base64_data",
        )

        # Act
        result = await use_case.execute(request)

        # Assert
        assert result.success is False
        assert "Database error" in result.message

    async def test_processing_unsupported_document_type_returns_failed_response(self):
        """Неподдерживаемый тип документа возвращает failed response."""
        # Arrange
        mock_task_repository = AsyncMock(spec=TaskRepository)
        mock_converter = MagicMock(spec=DocumentConverter)

        # Возвращаем MagicMock, который не равен ни одному из поддерживаемых типов
        unsupported_type = MagicMock()
        unsupported_type.__eq__ = lambda self, other: False
        mock_converter.detect_document_type.return_value = unsupported_type

        use_case = ProcessDocumentUseCase(
            task_repository=mock_task_repository,
            document_converter=mock_converter,
        )

        request = ProcessDocumentRequest(
            document_id="doc-123",
            document_base64="data",
        )

        # Act
        result = await use_case.execute(request)

        # Assert
        assert result.success is False
        assert "Неподдерживаемый тип документа" in result.message
