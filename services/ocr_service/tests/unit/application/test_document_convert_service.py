"""
Unit-тесты для DocumentConvertUseCase (application layer).
"""

import pytest
from unittest.mock import MagicMock

from app.application.use_cases.document_convert_use_case import DocumentConvertUseCase
from app.domain.errors import UnsupportedContainerError
from app.infrastructure.converters.document_converter import DocumentConverter, DocumentType


class TestDocumentConvertUseCase:
    """Тесты для DocumentConvertUseCase."""

    async def test_convert_pdf_document(self):
        """Конвертация PDF документа."""
        # Arrange
        mock_converter = MagicMock(spec=DocumentConverter)
        mock_converter.detect_document_type.return_value = DocumentType.PDF
        mock_converter.convert_pdf_to_images.return_value = ["page1", "page2"]

        use_case = DocumentConvertUseCase(document_converter=mock_converter)
        document_base64 = "pdf_base64_data"

        # Act
        result = await use_case.execute(document_base64)

        # Assert
        mock_converter.detect_document_type.assert_called_once_with(document_base64)
        mock_converter.convert_pdf_to_images.assert_called_once_with(document_base64)
        assert result["document_type"] == "pdf"
        assert result["document_sheets"] == ["page1", "page2"]

    async def test_convert_word_document(self):
        """Конвертация Word документа."""
        # Arrange
        mock_converter = MagicMock(spec=DocumentConverter)
        mock_converter.detect_document_type.return_value = DocumentType.WORD
        mock_converter.convert_word_to_pdf.return_value = "pdf_base64"
        mock_converter.convert_pdf_to_images.return_value = ["page1"]

        use_case = DocumentConvertUseCase(document_converter=mock_converter)
        document_base64 = "word_base64_data"

        # Act
        result = await use_case.execute(document_base64)

        # Assert
        mock_converter.detect_document_type.assert_called_once_with(document_base64)
        mock_converter.convert_word_to_pdf.assert_called_once_with(document_base64)
        mock_converter.convert_pdf_to_images.assert_called_once_with("pdf_base64")
        assert result["document_type"] == "word"
        assert result["document_sheets"] == ["page1"]

    async def test_convert_image_document(self):
        """Конвертация изображения."""
        # Arrange
        mock_converter = MagicMock(spec=DocumentConverter)
        mock_converter.detect_document_type.return_value = DocumentType.IMAGE
        # Возвращаем валидный base64 для декодирования
        mock_converter._clean_base64.return_value = "SGVsbG8="  # "Hello" in base64
        mock_converter.convert_image_to_base64.return_value = "image_base64"

        use_case = DocumentConvertUseCase(document_converter=mock_converter)
        document_base64 = "image_base64_data"

        # Act
        result = await use_case.execute(document_base64)

        # Assert
        mock_converter.detect_document_type.assert_called_once_with(document_base64)
        mock_converter._clean_base64.assert_called_once_with(document_base64)
        mock_converter.convert_image_to_base64.assert_called_once()
        assert result["document_type"] == "image"
        assert result["document_sheets"] == ["image_base64"]

    async def test_convert_document_error_raises_exception(self):
        """Ошибка конвертации документа вызывает исключение."""
        # Arrange
        mock_converter = MagicMock(spec=DocumentConverter)
        mock_converter.detect_document_type.side_effect = Exception("Conversion error")

        use_case = DocumentConvertUseCase(document_converter=mock_converter)
        document_base64 = "invalid_data"

        # Act & Assert
        with pytest.raises(Exception, match="Conversion error"):
            await use_case.execute(document_base64)

    async def test_convert_document_unsupported_type_raises_error(self):
        """Неподдерживаемый тип документа вызывает ValueError."""
        # Arrange
        mock_converter = MagicMock(spec=DocumentConverter)
        # Возвращаем MagicMock, который не равен ни одному из поддерживаемых типов
        unsupported_type = MagicMock()
        unsupported_type.__eq__ = lambda self, other: False
        mock_converter.detect_document_type.return_value = unsupported_type

        use_case = DocumentConvertUseCase(document_converter=mock_converter)
        document_base64 = "data"

        # Act & Assert
        with pytest.raises(ValueError, match="Неподдерживаемый тип документа"):
            await use_case.execute(document_base64)

    async def test_unsupported_container_is_not_converted(self):
        """Архив или медиафайл не отдаётся в LibreOffice — это пропуск, не сбой."""
        # Arrange
        mock_converter = MagicMock(spec=DocumentConverter)
        mock_converter.detect_document_type.return_value = DocumentType.UNSUPPORTED
        use_case = DocumentConvertUseCase(document_converter=mock_converter)

        # Act & Assert
        with pytest.raises(UnsupportedContainerError):
            await use_case.execute("archive_base64")

        mock_converter.convert_word_to_pdf.assert_not_called()
        mock_converter.convert_pdf_to_images.assert_not_called()

    async def test_pdf_without_pages_is_unsupported(self):
        """Ноль страниц — не успех: иначе n8n завершит workflow без callback'а.

        Живой случай 26.12.2026: файл без сигнатуры PDF конвертировался в 0
        страниц, ответ 200 с пустым ``document_sheets`` не запускал ни одного
        узла vision, workflow завершался «успешно», а задача висела в
        processing до реапера — 4 часа простоя очереди, дважды.
        """
        # Arrange
        mock_converter = MagicMock(spec=DocumentConverter)
        mock_converter.detect_document_type.return_value = DocumentType.PDF
        mock_converter.convert_pdf_to_images.return_value = []
        use_case = DocumentConvertUseCase(document_converter=mock_converter)

        # Act & Assert
        with pytest.raises(UnsupportedContainerError):
            await use_case.execute("pdf_base64_data")

    async def test_word_without_pages_is_unsupported(self):
        """Тот же случай для Word: PDF собрался, но страниц нет."""
        # Arrange
        mock_converter = MagicMock(spec=DocumentConverter)
        mock_converter.detect_document_type.return_value = DocumentType.WORD
        mock_converter.convert_word_to_pdf.return_value = "pdf_base64"
        mock_converter.convert_pdf_to_images.return_value = []
        use_case = DocumentConvertUseCase(document_converter=mock_converter)

        # Act & Assert
        with pytest.raises(UnsupportedContainerError):
            await use_case.execute("word_base64_data")
