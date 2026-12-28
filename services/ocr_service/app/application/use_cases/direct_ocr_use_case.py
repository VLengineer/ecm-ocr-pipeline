"""
Direct OCR Use Case.

Бизнес-логика прямой OCR-обработки документов (без очереди).
"""

import logging
from typing import Any

from app.domain.ports.services import DocumentConverterPort, RequestServicePort
from app.domain.enums.document_type import DocumentType

logger = logging.getLogger(__name__)


class DirectOCRUseCase:
    """
    Use Case для прямой OCR-обработки документов без очереди.

    Определяет тип документа, конвертирует его в изображения
    и напрямую отправляет запросы на OCR в n8n webhook.
    """

    def __init__(
        self,
        request_service: RequestServicePort,
        document_converter: DocumentConverterPort,
    ) -> None:
        """
        Инициализация Use Case.

        Args:
            request_service: Сервис HTTP-запросов к n8n.
            document_converter: Конвертер документов.
        """
        self._request_service = request_service
        self._document_converter = document_converter

    async def execute(
        self,
        document_id: str,
        document_base64: str,
        document_type: str | None = None,
    ) -> dict[str, Any]:
        """
        Выполняет прямую OCR-обработку документа.

        Args:
            document_id: ID документа.
            document_base64: Документ в формате base64.
            document_type: Тип документа (опционально).

        Returns:
            dict[str, Any]: Результат OCR-обработки от n8n.
        """
        try:
            logger.info(
                f"Начало прямой OCR-обработки документа: id={document_id}"
            )

            # Определяем тип документа
            doc_type = self._document_converter.detect_document_type(document_base64)
            logger.info(f"Тип документа: {doc_type}")

            # Конвертируем документ в изображения по unified pipeline
            images_base64 = self._convert_to_images(doc_type, document_base64)

            # Формируем payload для OCR-запроса
            payload = {
                "document_id": document_id,
                "base64_document": images_base64,
                "document_type": document_type,
            }

            # Прямая отправка на OCR
            result = await self._request_service.ocr_request(payload)

            logger.info(
                f"Документ успешно обработан через прямой OCR: "
                f"id={document_id}, страниц={len(images_base64)}"
            )
            return result

        except Exception as e:
            logger.error(
                f"Ошибка прямой OCR-обработки документа {document_id}: {e}"
            )
            raise

    def _convert_to_images(
        self, doc_type: DocumentType, document_base64: str
    ) -> list[str]:
        """
        Конвертирует документ в список изображений base64.

        Args:
            doc_type: Тип документа.
            document_base64: Документ в формате base64.

        Returns:
            list[str]: Список base64 изображений страниц.

        Raises:
            ValueError: Если тип документа не поддерживается.
        """
        if doc_type in (DocumentType.WORD, DocumentType.XLSX):
            logger.info("Конвертация Word документа в изображения")
            pdf_base64 = self._document_converter.convert_word_to_pdf(document_base64)
            return self._document_converter.convert_pdf_to_images(pdf_base64)

        if doc_type == DocumentType.PDF:
            logger.info("Конвертация PDF документа в изображения")
            return self._document_converter.convert_pdf_to_images(document_base64)

        if doc_type == DocumentType.IMAGE:
            logger.info("Подготовка изображения для OCR")
            return [document_base64]

        raise ValueError(f"Неподдерживаемый тип документа: {doc_type}")
