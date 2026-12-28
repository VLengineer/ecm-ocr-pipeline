"""
N8n HTTP client.

Инфраструктурный слой: HTTP-клиент для взаимодействия с n8n webhook'ами.
"""

import logging
from typing import Any

import httpx

from app.core.config import settings

logger = logging.getLogger(__name__)


class N8nClient:
    """HTTP-клиент для отправки запросов к n8n webhook'ам."""

    def __init__(self, timeout: float | None = None) -> None:
        """
        Инициализация клиента.

        Args:
            timeout: Таймаут HTTP-запросов в секундах.
        """
        self._timeout = timeout or settings.n8n_request_timeout_sec
        self._client: httpx.AsyncClient | None = None

    async def _get_client(self) -> httpx.AsyncClient:
        """Получает или создаёт HTTP клиент."""
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(timeout=self._timeout)
        return self._client

    async def close(self) -> None:
        """Закрывает HTTP клиент."""
        if self._client and not self._client.is_closed:
            await self._client.aclose()
            logger.debug("HTTP клиент закрыт")

    def _n8n_headers(self) -> dict[str, str]:
        """Возвращает заголовки для запросов к n8n webhook'ам."""
        return {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {settings.n8n_token}",
        }

    async def ocr_request(self, payload: dict[str, Any]) -> dict[str, Any]:
        """
        Отправляет запрос на OCR-обработку.

        Args:
            payload: Данные для OCR-обработки

        Returns:
            dict[str, Any]: Ответ от webhook

        Raises:
            httpx.HTTPError: При ошибке HTTP-запроса
        """
        client = await self._get_client()
        url = settings.n8n_ocr_webhook_url

        try:
            logger.info(
                f"Отправка OCR запроса: task_id={payload.get('task_id')}, "
                f"document_id={payload.get('document_id')}, "
                f"pages={len(payload.get('base64_document', []))}"
            )

            response = await client.post(
                url,
                json=payload,
                headers=self._n8n_headers(),
            )
            response.raise_for_status()

            result = response.json()
            logger.info(
                f"OCR запрос успешен: task_id={payload.get('task_id')}, "
                f"document_id={payload.get('document_id')}"
            )
            return result

        except httpx.TimeoutException as e:
            logger.error(
                f"Таймаут OCR запроса: task_id={payload.get('task_id')}, "
                f"document_id={payload.get('document_id')}, error={e}"
            )
            raise
        except httpx.HTTPStatusError as e:
            logger.error(
                f"HTTP ошибка OCR запроса: status={e.response.status_code}, "
                f"task_id={payload.get('task_id')}, error={e}"
            )
            raise
        except Exception as e:
            logger.error(
                f"Ошибка OCR запроса: task_id={payload.get('task_id')}, error={e}"
            )
            raise

    async def create_document(self, payload: dict[str, Any]) -> dict[str, Any]:
        """
        Отправляет запрос на создание документа.

        Args:
            payload: Данные документа

        Returns:
            dict[str, Any]: Ответ от webhook

        Raises:
            httpx.HTTPError: При ошибке HTTP-запроса
        """
        client = await self._get_client()
        url = settings.n8n_create_doc_webhook_url

        try:
            logger.info(
                f"Отправка запроса создания документа: "
                f"task_id={payload.get('task_id')}, "
                f"document_id={payload.get('document_id')}"
            )

            response = await client.post(
                url,
                json=payload,
                headers=self._n8n_headers(),
            )
            response.raise_for_status()

            result = response.json()
            logger.info(
                f"Создание документа успешно: task_id={payload.get('task_id')}, "
                f"document_id={payload.get('document_id')}"
            )
            return result

        except httpx.TimeoutException as e:
            logger.error(
                f"Таймаут запроса создания документа: "
                f"task_id={payload.get('task_id')}, error={e}"
            )
            raise
        except httpx.HTTPStatusError as e:
            logger.error(
                f"HTTP ошибка создания документа: "
                f"status={e.response.status_code}, "
                f"task_id={payload.get('task_id')}, error={e}"
            )
            raise
        except Exception as e:
            logger.error(
                f"Ошибка создания документа: "
                f"task_id={payload.get('task_id')}, error={e}"
            )
            raise

    async def recognize_document(self, payload: dict[str, Any]) -> dict[str, Any]:
        """
        Отправляет запрос на распознавание документа.

        Args:
            payload: Данные документа для распознавания

        Returns:
            dict[str, Any]: Ответ от webhook

        Raises:
            httpx.HTTPError: При ошибке HTTP-запроса
        """
        client = await self._get_client()
        url = settings.n8n_recognize_webhook_url

        try:
            logger.info(
                f"Отправка запроса распознавания документа: "
                f"document_id={payload.get('document_id')}, "
                f"document_type={payload.get('document_type')}"
            )

            response = await client.post(
                url,
                json=payload,
                headers=self._n8n_headers(),
            )
            response.raise_for_status()

            result = response.json()
            logger.info(
                f"Распознавание документа успешно: "
                f"document_id={payload.get('document_id')}"
            )
            return result

        except httpx.TimeoutException as e:
            logger.error(
                f"Таймаут запроса распознавания документа: "
                f"document_id={payload.get('document_id')}, error={e}"
            )
            raise
        except httpx.HTTPStatusError as e:
            logger.error(
                f"HTTP ошибка распознавания документа: "
                f"status={e.response.status_code}, "
                f"document_id={payload.get('document_id')}, error={e}"
            )
            raise
        except Exception as e:
            logger.error(
                f"Ошибка распознавания документа: "
                f"document_id={payload.get('document_id')}, error={e}"
            )
            raise
