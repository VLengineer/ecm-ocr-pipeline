"""Адаптер загрузки файлов бюджета из ELMA365 (``ElmaClosedReportPort``).

Файлы бюджета в dev-контуре недоступны (presigned-ссылки отдают 404/403), но
id файлов в dev и prod совпадают: контуры развёрнуты из одного слепка. Поэтому
клиент умеет ходить за файлами в отдельный ELMA (настройки
``CLOSED_BUDGET_ELMA_BASE_URL`` / ``CLOSED_BUDGET_ELMA_TOKEN``), а если они не
заданы — в основной контур.

Методы чтения метаданных и ссылки используют API с Bearer-токеном; скачивание
идёт по presigned-ссылке без заголовка Authorization.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from typing import Any

import httpx

from app.core.config import Settings
from app.core.utils import sanitize_url
from app.domain.errors import ElmaApiError, ElmaResponseError

logger = logging.getLogger(__name__)

#: Повторяемые HTTP-статусы (сеть, таймаут, 429, 5xx).
_RETRYABLE_STATUS_CODES: frozenset[int] = frozenset({408, 425, 429, 500, 502, 503, 504})


class ElmaBudgetFileClient:
    """Скачивание файлов бюджета по id из ELMA365."""

    def __init__(
        self,
        settings: Settings,
        *,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._base_url = settings.budget_elma_api_base
        self._token = settings.budget_elma_token
        self._timeout = settings.elma_request_timeout_sec
        self._max_retries = settings.elma_max_retries
        self._retry_base_delay = settings.elma_retry_base_delay_sec
        self._retry_max_delay = settings.elma_retry_max_delay_sec
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(
            timeout=httpx.Timeout(settings.elma_request_timeout_sec),
            follow_redirects=False,
        )

    async def aclose(self) -> None:
        """Закрывает собственный HTTP-клиент."""
        if self._owns_client and not self._client.is_closed:
            await self._client.aclose()

    async def fetch_file_meta(self, file_id: str) -> Mapping[str, Any] | None:
        """Метаданные файла ``GET /disk/file/{id}`` (``__name`` и т.п.)."""
        data = await self._request_json("GET", f"{self._base_url}/disk/file/{file_id}")
        file_meta = data.get("file") if isinstance(data, dict) else None
        return file_meta if isinstance(file_meta, Mapping) else None

    async def fetch_file_link(self, file_id: str) -> str:
        """Presigned-ссылка ``GET /disk/file/{id}/get-link``.

        Raises:
            ElmaResponseError: ответ без ссылки.
        """
        data = await self._request_json(
            "GET",
            f"{self._base_url}/disk/file/{file_id}/get-link",
        )
        link = data.get("Link") if isinstance(data, dict) else None
        if not isinstance(link, str) or not link:
            raise ElmaResponseError(f"ELMA не вернула ссылку на файл {file_id}")
        return link

    async def download_file(self, url: str) -> bytes:
        """Скачивает файл по presigned-ссылке (без Authorization).

        Raises:
            ElmaApiError: сеть, таймаут или не-2xx ответ.
        """
        try:
            response = await self._client.get(url)
        except httpx.HTTPError as error:
            raise ElmaApiError(
                f"скачивание файла не удалось ({sanitize_url(url)}): {error}",
            ) from error
        if not response.is_success:
            raise ElmaApiError(
                f"файл вернул HTTP {response.status_code}",
                status_code=response.status_code,
            )
        return response.content

    async def _request_json(
        self,
        method: str,
        url: str,
        payload: dict[str, Any] | None = None,
    ) -> Any:
        """JSON-запрос с ретраями на сетевых ошибках, 429 и 5xx."""
        headers = {
            "Authorization": f"Bearer {self._token}",
            "Content-Type": "application/json",
        }
        last_error: Exception | None = None
        for attempt in range(1, self._max_retries + 1):
            try:
                if method == "GET":
                    response = await self._client.get(url, headers=headers)
                else:
                    response = await self._client.post(url, headers=headers, json=payload)
                if not response.is_success:
                    raise ElmaApiError(
                        f"ELMA365 вернула HTTP {response.status_code} "
                        f"для {sanitize_url(url)}: {response.text[:300]}",
                        status_code=response.status_code,
                    )
                try:
                    return response.json()
                except ValueError as error:
                    raise ElmaResponseError(
                        f"ответ ELMA365 не является JSON: {error}",
                    ) from error
            except ElmaResponseError:
                raise
            except httpx.HTTPError as error:
                last_error = error
            except ElmaApiError as error:
                if error.status_code not in _RETRYABLE_STATUS_CODES:
                    raise
                last_error = error
            if attempt < self._max_retries:
                delay = min(
                    self._retry_base_delay * (2 ** (attempt - 1)),
                    self._retry_max_delay,
                )
                await asyncio.sleep(delay)
        raise ElmaApiError(
            f"ELMA365 {sanitize_url(url)} не ответила за {self._max_retries} попыток: "
            f"{last_error}",
        )


__all__ = ["ElmaBudgetFileClient"]
