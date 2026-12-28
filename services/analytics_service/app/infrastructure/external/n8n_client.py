"""Адаптер вызова n8n webhook (порт ``WebhookPort``)."""

from __future__ import annotations

import logging

import httpx

from app.core.utils import sanitize_url
from app.domain.errors import ExternalServiceError

logger = logging.getLogger(__name__)

#: Заголовок с токеном сервиса (контракт refresh).
ANALYTICS_TOKEN_HEADER = "X-Analytics-Token"

#: Тело запроса (контракт).
REFRESH_BODY: dict[str, str] = {"source": "dashboard"}


class N8nWebhookClient:
    """POST на n8n webhook с заголовком ``X-Analytics-Token``."""

    def __init__(
        self,
        *,
        timeout_sec: float,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(
            timeout=httpx.Timeout(timeout_sec),
            follow_redirects=False,
        )

    async def aclose(self) -> None:
        """Закрывает собственный клиент."""
        if self._owns_client and not self._client.is_closed:
            await self._client.aclose()

    async def trigger(self, url: str, token: str) -> None:
        """Отправляет запрос; любой 2xx — успех.

        Raises:
            ExternalServiceError: сеть, таймаут или не-2xx ответ.
        """
        headers = {
            ANALYTICS_TOKEN_HEADER: token,
            "Content-Type": "application/json",
        }
        try:
            response = await self._client.post(url, headers=headers, json=REFRESH_BODY)
        except httpx.HTTPError as error:
            raise ExternalServiceError(
                f"n8n webhook недоступен ({sanitize_url(url)}): {error}",
            ) from error
        if not response.is_success:
            logger.warning(
                "n8n webhook вернул ошибку: url=%s, status=%s",
                sanitize_url(url),
                response.status_code,
            )
            raise ExternalServiceError(
                f"n8n webhook вернул HTTP {response.status_code}",
            )

    async def trigger_closed(self, url: str, token: str, run_id: str) -> None:
        """Запуск формирования закрытого отчёта: тело ``{"run_id": ...}``.

        Raises:
            ExternalServiceError: сеть, таймаут или не-2xx ответ.
        """
        await self._trigger_run(url, token, run_id, label="закрытого отчёта")

    async def trigger_project(self, url: str, token: str, run_id: str) -> None:
        """Запуск формирования отчёта по проектам: тело ``{"run_id": ...}``.

        Raises:
            ExternalServiceError: сеть, таймаут или не-2xx ответ.
        """
        await self._trigger_run(url, token, run_id, label="отчёта по проектам")

    async def _trigger_run(
        self,
        url: str,
        token: str,
        run_id: str,
        *,
        label: str,
    ) -> None:
        """POST ``{"run_id": ...}`` с заголовком ``X-Analytics-Token``."""
        headers = {
            ANALYTICS_TOKEN_HEADER: token,
            "Content-Type": "application/json",
        }
        try:
            response = await self._client.post(
                url,
                headers=headers,
                json={"run_id": run_id},
            )
        except httpx.HTTPError as error:
            raise ExternalServiceError(
                f"n8n webhook недоступен ({sanitize_url(url)}): {error}",
            ) from error
        if not response.is_success:
            logger.warning(
                "n8n webhook %s вернул ошибку: url=%s, status=%s",
                label,
                sanitize_url(url),
                response.status_code,
            )
            raise ExternalServiceError(
                f"n8n webhook вернул HTTP {response.status_code}",
            )
