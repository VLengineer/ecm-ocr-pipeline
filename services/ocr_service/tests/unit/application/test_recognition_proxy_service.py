"""
Unit-тесты для RecognitionProxyUseCase (application layer).
"""

import pytest
from unittest.mock import AsyncMock, MagicMock

from app.application.use_cases.recognition_proxy_use_case import RecognitionProxyUseCase
from app.infrastructure.converters.document_converter import DocumentConverter, DocumentType
from app.infrastructure.external.n8n_client import N8nClient


class TestRecognitionProxyUseCase:
    """Тесты для RecognitionProxyUseCase."""

    async def test_recognize_success(self):
        """Успешное распознавание документа."""
        # Arrange
        mock_request_service = AsyncMock(spec=N8nClient)
        mock_converter = MagicMock(spec=DocumentConverter)

        mock_converter.detect_document_type.return_value = DocumentType.PDF
        mock_request_service.recognize_document.return_value = {
            "raw_text": "Распознанный текст документа"
        }

        use_case = RecognitionProxyUseCase(
            request_service=mock_request_service,
            document_converter=mock_converter,
        )

        document_base64 = "pdf_base64_data"

        # Act
        result = await use_case.execute(document_base64)

        # Assert
        assert result == "Распознанный текст документа"
        mock_converter.detect_document_type.assert_called_once_with(document_base64)
        mock_request_service.recognize_document.assert_called_once()

    async def test_recognize_empty_response_raises_error(self):
        """Пустой ответ от webhook вызывает ValueError."""
        # Arrange
        mock_request_service = AsyncMock(spec=N8nClient)
        mock_converter = MagicMock(spec=DocumentConverter)

        mock_converter.detect_document_type.return_value = DocumentType.PDF
        mock_request_service.recognize_document.return_value = {}

        use_case = RecognitionProxyUseCase(
            request_service=mock_request_service,
            document_converter=mock_converter,
        )

        document_base64 = "pdf_base64_data"

        # Act & Assert
        with pytest.raises(ValueError, match="Ответ не содержит raw_text"):
            await use_case.execute(document_base64)

    async def test_recognize_http_error_raises_exception(self):
        """Ошибка HTTP-запроса вызывает исключение."""
        # Arrange
        mock_request_service = AsyncMock(spec=N8nClient)
        mock_converter = MagicMock(spec=DocumentConverter)

        mock_converter.detect_document_type.return_value = DocumentType.PDF
        mock_request_service.recognize_document.side_effect = Exception("HTTP error")

        use_case = RecognitionProxyUseCase(
            request_service=mock_request_service,
            document_converter=mock_converter,
        )

        document_base64 = "pdf_base64_data"

        # Act & Assert
        with pytest.raises(Exception, match="HTTP error"):
            await use_case.execute(document_base64)

    async def test_recognize_creates_payload_with_uuid(self):
        """Распознавание создаёт payload с UUID."""
        # Arrange
        mock_request_service = AsyncMock(spec=N8nClient)
        mock_converter = MagicMock(spec=DocumentConverter)

        mock_converter.detect_document_type.return_value = DocumentType.IMAGE
        mock_request_service.recognize_document.return_value = {
            "raw_text": "Текст"
        }

        use_case = RecognitionProxyUseCase(
            request_service=mock_request_service,
            document_converter=mock_converter,
        )

        document_base64 = "image_base64"

        # Act
        await use_case.execute(document_base64)

        # Assert
        call_args = mock_request_service.recognize_document.call_args
        payload = call_args[0][0]
        assert payload["document_base64"] == "image_base64"
        assert payload["document_type"] == DocumentType.IMAGE
        assert payload["document_id"] is not None  # UUID создан
