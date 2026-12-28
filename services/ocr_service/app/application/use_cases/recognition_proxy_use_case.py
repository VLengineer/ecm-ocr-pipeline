"""
Recognition Proxy Use Case.

Бизнес-логика проксирования запросов распознавания документов.
"""

import logging
from uuid import uuid4

from app.domain.ports.services import DocumentConverterPort, RequestServicePort

logger = logging.getLogger(__name__)


class RecognitionProxyUseCase:
    """
    Use Case для проксирования запросов распознавания документов.

    Принимает документ в base64, определяет тип внутри,
    отправляет на распознавание и возвращает распознанный текст.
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
            document_converter: Конвертер документов для определения типа.
        """
        self._request_service = request_service
        self._document_converter = document_converter

    async def execute(self, document_base64: str) -> str:
        """
        Распознаёт документ и возвращает распознанный текст.

        Тип документа определяется автоматически из base64.

        Args:
            document_base64: Документ в формате base64.

        Returns:
            str: Распознанный текст из документа.

        Raises:
            ValueError: При некорректном ответе от webhook.
            Exception: При ошибке HTTP-запроса.
        """
        try:
            # Определяем тип документа из base64
            document_type_str = self._document_converter.detect_document_type(document_base64)

            # Формируем payload для отправки в webhook
            document_id = str(uuid4())
            payload = {
                "document_id": document_id,
                "document_base64": document_base64,
                "document_type": document_type_str,
            }

            logger.info(
                f"Запрос распознавания документа: "
                f"document_id={document_id}, "
                f"document_type={document_type_str}"
            )

            response_data = await self._request_service.recognize_document(payload)

            # Извлекаем текст из ответа
            extracted_text = response_data.get("raw_text", "")
            if not extracted_text:
                raise ValueError("Ответ не содержит raw_text")

            logger.info(
                f"Распознавание документа завершено: "
                f"document_id={document_id}, "
                f"text_length={len(extracted_text)}"
            )

            return extracted_text

        except ValueError as e:
            logger.error(
                f"Некорректный формат ответа распознавания: error={e}"
            )
            raise
        except Exception as e:
            logger.error(
                f"Ошибка распознавания документа: error={e}"
            )
            raise
