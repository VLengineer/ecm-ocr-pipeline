"""
Сервис HTTP-запросов к n8n webhook'ам для worker_service.

Отправляет запросы на OCR-обработку, заполнение RAG по корреспонденции
(fill_rag_incoming/outgoing_correspondence), по договорам
(fill_rag_incoming/outgoing_contract) и по произвольным документам
(fill_rag_generic_document).

Вся работа с HTTP — клиент, таймауты, обработка ошибок и логирование —
сосредоточена в одном месте (_post_webhook). Публичные методы только выбирают
URL, payload и контекст лога, поэтому добавление нового call_type не требует
копирования блоков except.
"""

import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any, Mapping
from uuid import UUID

import httpx

from app.core.config import settings
from app.core.utils import sanitize_url
from app.schemas.schemas import (
    OCRRequest,
    FillRagIncomingCorrespondenceRequest,
    FillRagIncomingContractRequest,
    FillRagOutgoingCorrespondenceRequest,
    FillRagOutgoingContractRequest,
    FillRagGenericDocumentRequest,
)

logger = logging.getLogger(__name__)

_URL_PATTERN = re.compile(r"https?://[^\s'\"]+")


@dataclass(frozen=True)
class _WebhookLogContext:
    """
    Контекст логирования одного вызова n8n-вебхука.

    Attributes:
        operation: Имя операции в тексте лога (например, "OCR").
        task_id: ID задачи из очереди.
        record_label: Имя поля-идентификатора записи ("document_id" или "__id").
        record_id: Значение поля-идентификатора записи.
        send_details: Дополнительные поля лога отправки (key=value).
    """

    operation: str
    task_id: UUID | None
    record_label: str
    record_id: str
    send_details: Mapping[str, Any] = field(default_factory=dict)

    @property
    def fields(self) -> str:
        """Общие поля всех логов запроса: task_id и идентификатор записи."""
        return f"task_id={self.task_id}, {self.record_label}={self.record_id}"

    @property
    def send_details_suffix(self) -> str:
        """Дополнительные поля лога отправки в формате ', key=value'."""
        return "".join(f", {key}={value}" for key, value in self.send_details.items())


class RequestService:
    """Сервис для отправки HTTP-запросов к n8n webhook'ам."""

    def __init__(self) -> None:
        """Инициализация сервиса запросов."""
        self._client: httpx.AsyncClient | None = None

    async def _get_client(self) -> httpx.AsyncClient:
        """Получает или создаёт HTTP клиент."""
        if self._client is None or self._client.is_closed:
            logger.info(
                f"Создание HTTP клиента: timeout={settings.n8n_request_timeout_sec}s"
            )
            self._client = httpx.AsyncClient(
                timeout=httpx.Timeout(settings.n8n_request_timeout_sec)
            )
        return self._client

    async def close(self) -> None:
        """Закрывает HTTP клиент."""
        if self._client and not self._client.is_closed:
            await self._client.aclose()
            logger.debug("HTTP клиент закрыт")

    @staticmethod
    def _elapsed_ms(start_time: float) -> float:
        """Возвращает время, прошедшее с start_time, в миллисекундах."""
        return (time.monotonic() - start_time) * 1000

    @staticmethod
    def _describe_error(
        error: Exception,
        url: str,
        sanitized_url: str,
    ) -> str:
        """
        Возвращает безопасное описание ошибки для лога.

        Текст исключения httpx может содержать сырой URL с query/userinfo,
        а также токен n8n. Для HTTPStatusError используется только статус и
        причина; в остальных случаях сырой URL заменяется на sanitized_url,
        URL-подстроки очищаются (httpx может нормализовать адрес), а токен
        маскируется.
        """
        if isinstance(error, httpx.HTTPStatusError):
            response = error.response
            reason_phrase = getattr(response, "reason_phrase", "")
            if not isinstance(reason_phrase, str):
                reason_phrase = ""
            status = f"{response.status_code} {reason_phrase}".strip()
            return f"{type(error).__name__}: HTTP {status}"

        error_text = str(error)
        if url != sanitized_url:
            error_text = error_text.replace(url, sanitized_url)
        error_text = _URL_PATTERN.sub(
            lambda match: sanitize_url(match.group(0)),
            error_text,
        )
        token = settings.n8n_token
        if token:
            error_text = error_text.replace(token, "***redacted***")
        return error_text

    @staticmethod
    def _build_headers() -> dict[str, str]:
        """Собирает заголовки запроса к n8n."""
        return {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {settings.n8n_token}",
        }

    async def _post_webhook(
        self,
        url: str,
        payload: dict[str, Any],
        log_context: _WebhookLogContext,
    ) -> dict[str, Any]:
        """
        Отправляет POST на n8n-вебхук с единой обработкой ошибок и логированием.

        Args:
            url: Полный URL вебхука.
            payload: Тело запроса, готовое к сериализации в JSON.
            log_context: Контекст для логов (операция, task_id, идентификатор записи).

        Returns:
            dict[str, Any]: Ответ от webhook.

        Raises:
            httpx.HTTPError: При ошибке HTTP-запроса.
        """
        client = await self._get_client()
        sanitized_url = sanitize_url(url)
        fields = log_context.fields
        operation = log_context.operation

        logger.info(
            f"Отправка {operation} запроса: {fields}"
            f"{log_context.send_details_suffix}, url={sanitized_url}"
        )

        start_time = time.monotonic()
        try:
            response = await client.post(
                url,
                json=payload,
                headers=self._build_headers(),
            )
            response.raise_for_status()

            elapsed_ms = self._elapsed_ms(start_time)
            result = response.json()
            logger.info(
                f"{operation} запрос успешен: {fields}, "
                f"status_code={response.status_code}, elapsed_ms={elapsed_ms:.2f}"
            )
            logger.debug(
                f"{operation} ответ получен: {fields}, "
                f"status_code={response.status_code}, "
                f"body_type={type(result).__name__}"
            )
            return result

        except httpx.ConnectError as e:
            logger.error(
                f"Ошибка подключения {operation} запроса: {fields}, url={sanitized_url}, "
                f"elapsed_ms={self._elapsed_ms(start_time):.2f}, "
                f"error_type={type(e).__name__}, "
                f"error={self._describe_error(e, url, sanitized_url)}"
            )
            raise
        except httpx.TimeoutException as e:
            logger.error(
                f"Таймаут {operation} запроса: {fields}, url={sanitized_url}, "
                f"timeout={settings.n8n_request_timeout_sec}s, "
                f"elapsed_ms={self._elapsed_ms(start_time):.2f}, "
                f"error_type={type(e).__name__}, "
                f"error={self._describe_error(e, url, sanitized_url)}"
            )
            raise
        except httpx.HTTPStatusError as e:
            logger.error(
                f"HTTP ошибка {operation} запроса: {fields}, url={sanitized_url}, "
                f"status_code={e.response.status_code}, "
                f"elapsed_ms={self._elapsed_ms(start_time):.2f}, "
                f"error_type={type(e).__name__}, "
                f"error={self._describe_error(e, url, sanitized_url)}"
            )
            raise
        except Exception as e:
            logger.error(
                f"Ошибка {operation} запроса: {fields}, url={sanitized_url}, "
                f"elapsed_ms={self._elapsed_ms(start_time):.2f}, "
                f"error_type={type(e).__name__}, "
                f"error={self._describe_error(e, url, sanitized_url)}"
            )
            raise

    async def ocr_request(self, request: OCRRequest) -> dict[str, Any]:
        """
        Отправляет запрос на OCR-обработку.

        Args:
            request: Данные для OCR-обработки

        Returns:
            dict[str, Any]: Ответ от webhook

        Raises:
            httpx.HTTPError: При ошибке HTTP-запроса
        """
        return await self._post_webhook(
            url=settings.n8n_ocr_webhook_url,
            payload=request.model_dump(mode="json"),
            log_context=_WebhookLogContext(
                operation="OCR",
                task_id=request.task_id,
                record_label="document_id",
                record_id=request.document_id,
                send_details={"pages": len(request.base64_document)},
            ),
        )

    async def fill_rag_incoming_correspondence_request(
        self, request: FillRagIncomingCorrespondenceRequest
    ) -> dict[str, Any]:
        """
        Отправляет запрос на fill_rag_incoming_correspondence обработку.

        Args:
            request: Данные для fill_rag_incoming_correspondence обработки

        Returns:
            dict[str, Any]: Ответ от webhook

        Raises:
            httpx.HTTPError: При ошибке HTTP-запроса
        """
        return await self._post_webhook(
            url=settings.n8n_fill_rag_incoming_correspondence_webhook_url,
            # by_alias=True — n8n ожидает ключи с алиасами (__id, __name, __createdAt и т.д.)
            payload=request.model_dump(mode="json", by_alias=True),
            log_context=_WebhookLogContext(
                operation="fill_rag_incoming_correspondence",
                task_id=request.task_id,
                record_label="__id",
                record_id=request.id,
                send_details={"__name": request.name},
            ),
        )

    async def fill_rag_outgoing_correspondence_request(
        self, request: FillRagOutgoingCorrespondenceRequest
    ) -> dict[str, Any]:
        """
        Отправляет запрос на fill_rag_outgoing_correspondence обработку.

        Args:
            request: Данные для fill_rag_outgoing_correspondence обработки

        Returns:
            dict[str, Any]: Ответ от webhook

        Raises:
            httpx.HTTPError: При ошибке HTTP-запроса
        """
        return await self._post_webhook(
            url=settings.n8n_fill_rag_outgoing_correspondence_webhook_url,
            # by_alias=True — n8n ожидает ключи с алиасами (__id, __name, __createdAt и т.д.)
            payload=request.model_dump(mode="json", by_alias=True),
            log_context=_WebhookLogContext(
                operation="fill_rag_outgoing_correspondence",
                task_id=request.task_id,
                record_label="__id",
                record_id=request.id,
                send_details={"__name": request.name},
            ),
        )

    async def fill_rag_incoming_contract_request(
        self, request: FillRagIncomingContractRequest
    ) -> dict[str, Any]:
        """
        Отправляет запрос на fill_rag_incoming_contract обработку.

        Args:
            request: Данные для fill_rag_incoming_contract обработки

        Returns:
            dict[str, Any]: Ответ от webhook

        Raises:
            httpx.HTTPError: При ошибке HTTP-запроса
        """
        return await self._post_webhook(
            url=settings.n8n_fill_rag_incoming_contract_webhook_url,
            # by_alias=True — n8n ожидает ключи с алиасами (__id, __name, __createdAt и т.д.)
            payload=request.model_dump(mode="json", by_alias=True),
            log_context=_WebhookLogContext(
                operation="fill_rag_incoming_contract",
                task_id=request.task_id,
                record_label="__id",
                record_id=request.id,
                send_details={"__name": request.name},
            ),
        )

    async def fill_rag_outgoing_contract_request(
        self, request: FillRagOutgoingContractRequest
    ) -> dict[str, Any]:
        """
        Отправляет запрос на fill_rag_outgoing_contract обработку.

        Args:
            request: Данные для fill_rag_outgoing_contract обработки

        Returns:
            dict[str, Any]: Ответ от webhook

        Raises:
            httpx.HTTPError: При ошибке HTTP-запроса
        """
        return await self._post_webhook(
            url=settings.n8n_fill_rag_outgoing_contract_webhook_url,
            # by_alias=True — n8n ожидает ключи с алиасами (__id, __name, __createdAt и т.д.)
            payload=request.model_dump(mode="json", by_alias=True),
            log_context=_WebhookLogContext(
                operation="fill_rag_outgoing_contract",
                task_id=request.task_id,
                record_label="__id",
                record_id=request.id,
                send_details={"__name": request.name},
            ),
        )

    async def fill_rag_generic_document_request(
        self, request: FillRagGenericDocumentRequest
    ) -> dict[str, Any]:
        """
        Отправляет запрос на fill_rag_generic_document обработку.

        Args:
            request: Данные для fill_rag_generic_document обработки

        Returns:
            dict[str, Any]: Ответ от webhook

        Raises:
            httpx.HTTPError: При ошибке HTTP-запроса
        """
        return await self._post_webhook(
            url=settings.n8n_fill_rag_generic_document_webhook_url,
            # by_alias=True — n8n ожидает ключи с алиасами (__id, __name, __createdAt и т.д.)
            payload=request.model_dump(mode="json", by_alias=True),
            log_context=_WebhookLogContext(
                operation="fill_rag_generic_document",
                task_id=request.task_id,
                record_label="__id",
                record_id=request.id,
                send_details={"__name": request.name},
            ),
        )
