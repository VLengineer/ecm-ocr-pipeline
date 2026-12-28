"""
Адаптер ELMA365 (порт ``ElmaDocumentsPort``).

Что важно и почему именно так:

* **Постраничный обход обязателен.** Существующий ``ocr_service/elma_client.py``
  запрашивает ``size: 2000`` одним вызовом и молча теряет всё, что не влезло.
  Здесь ``from`` увеличивается на размер фактически полученной страницы, пока
  страница не вернёт меньше ``ELMA_PAGE_SIZE`` элементов (контракт §9).
* **Три формы ответа.** ELMA365 отдаёт ``{"result": {"result": [...], "total": N}}``,
  иногда ``{"result": [...]}``, иногда голый массив. Обрабатываются все
  (ср. ``ocr_service/app/infrastructure/external/elma_client.py``).
* **Страница повторяется целиком.** Если пагинация «поехала» (ELMA365 повторяет
  тот же блок), повторные id отбрасываются, а страница перезапрашивается
  со сдвигом — иначе обход зацикливается навсегда и висит в фоне.
* **Токен не попадает в лог** — ни в сообщения, ни в заголовки.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence
from typing import Any, Mapping

import httpx

from app.core.config import Settings
from app.core.utils import sanitize_url
from app.domain.errors import ElmaApiError, ElmaResponseError
from app.domain.models.document_ref import (
    COMMON_ELMA_FIELDS,
    ELMA_ID_FIELD,
    ElmaApp,
    ElmaDocument,
)

logger = logging.getLogger(__name__)

#: Заголовки, которые считаются «повторяемыми»: сеть, таймаут и 5xx.
RETRYABLE_STATUS_CODES: frozenset[int] = frozenset({408, 425, 429, 500, 502, 503, 504})

#: Максимальное число итераций обхода приложения — защита от вечного цикла.
MAX_PAGES_PER_APP = 1000


class ElmaClient:
    """HTTP-клиент ELMA365 с пагинацией, таймаутом и ретраями."""

    def __init__(
        self,
        settings: Settings,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        """
        Args:
            settings: Конфигурация с адресом, токеном и параметрами обхода.
            client: Внешний httpx-клиент (подменяется в тестах); если не задан,
                создаётся собственный с таймаутом из настроек.
        """
        self._base_url = settings.elma_base_url_normalized
        self._token = settings.elma_token
        self._page_size = settings.elma_page_size
        self._max_retries = settings.elma_max_retries
        self._retry_base_delay = settings.elma_retry_base_delay_sec
        self._retry_max_delay = settings.elma_retry_max_delay_sec
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(
            timeout=httpx.Timeout(settings.elma_request_timeout_sec),
            follow_redirects=False,
        )

    async def aclose(self) -> None:
        """Закрывает собственный HTTP-клиент. Внешний клиент не закрывается."""
        if self._owns_client and not self._client.is_closed:
            await self._client.aclose()

    # ──────────────────────────────────────────────
    # Порт
    # ──────────────────────────────────────────────

    async def fetch_documents(self, app: ElmaApp) -> Sequence[ElmaDocument]:
        """Возвращает ПОЛНЫЙ список документов приложения.

        Raises:
            ElmaApiError: если первая страница не получена ни после всех попыток
                либо обход не удалось завершить.
        """
        url = f"{self._base_url}{app.location.list_path}"
        documents: list[ElmaDocument] = []
        seen_ids: set[str] = set()
        offset = 0

        for _ in range(MAX_PAGES_PER_APP):
            page = await self._fetch_page(url, app, offset)
            new_items = self._new_items(page.items, seen_ids)
            documents.extend(self._to_documents(app, new_items))
            if len(page.items) < self._page_size:
                return documents
            if not new_items:
                # Страница не дала новых id — ELMA365 отдала тот же блок.
                # Сдвигаем курсор на размер страницы, чтобы не зациклиться.
                logger.warning(
                    "ELMA365 вернула страницу без новых id: doc_kind=%s, offset=%s",
                    app.doc_kind.value,
                    offset,
                )
                offset += self._page_size
                continue
            offset += len(page.items)

        raise ElmaApiError(
            f"обход {app.doc_kind.value} превысил {MAX_PAGES_PER_APP} страниц",
        )

    # ──────────────────────────────────────────────
    # Запрос одной страницы
    # ──────────────────────────────────────────────

    async def _fetch_page(self, url: str, app: ElmaApp, offset: int) -> "_Page":
        """Запрашивает одну страницу с ретраями на сетевых ошибках и 5xx."""
        payload = self._build_payload(app, offset)
        headers = self._auth_headers()
        last_error: Exception | None = None

        for attempt in range(1, self._max_retries + 1):
            try:
                response = await self._client.post(url, headers=headers, json=payload)
                self._raise_for_status(response, url)
                return self._parse_page(response)
            except httpx.HTTPError as error:
                last_error = error
                self._log_retry(app, offset, attempt, error)
            except ElmaApiError as error:
                if error.status_code not in RETRYABLE_STATUS_CODES:
                    raise
                last_error = error
                self._log_retry(app, offset, attempt, error)
            if attempt < self._max_retries:
                await self._sleep_backoff(attempt)

        raise ElmaApiError(
            f"страница {offset} приложения {app.doc_kind.value} не получена "
            f"за {self._max_retries} попыток: {last_error}",
        )

    def _build_payload(self, app: ElmaApp, offset: int) -> dict[str, Any]:
        """Тело запроса ``list``: только существующие поля приложения.

        Несуществующее имя в ``fields`` заставляет ELMA365 вернуть пустую
        выдачу с ``success: true`` (см. документацию ELMA365 API) — набор полей
        собран из контракта §5 и проверен на живом контуре.
        """
        fields = [*COMMON_ELMA_FIELDS, *app.specific_fields]
        return {
            "active": True,
            "size": self._page_size,
            "from": offset,
            "fields": {field: True for field in fields},
        }

    def _auth_headers(self) -> dict[str, str]:
        """Заголовки авторизации."""
        return {
            "Authorization": f"Bearer {self._token}",
            "Content-Type": "application/json",
        }

    @staticmethod
    def _raise_for_status(response: httpx.Response, url: str) -> None:
        """Превращает HTTP-ошибку в ``ElmaApiError`` без утечки токена.

        Собственный метод вместо ``response.raise_for_status()``: сообщение
        ``httpx.HTTPStatusError`` содержит URL, а текст ошибки ELMA365 попадает
        в лог обрезанным.
        """
        if response.is_success:
            return
        raise ElmaApiError(
            f"ELMA365 вернула HTTP {response.status_code} "
            f"для {sanitize_url(url)}: {_short_body(response)}",
            status_code=response.status_code,
        )

    def _parse_page(self, response: httpx.Response) -> "_Page":
        """Разбирает три известные формы ответа ELMA365."""
        try:
            data = response.json()
        except ValueError as error:
            raise ElmaResponseError(f"ответ ELMA365 не является JSON: {error}") from error

        items = _extract_items(data)
        if items is None:
            raise ElmaResponseError(
                f"неизвестная структура ответа ELMA365: {_describe(data)}",
            )
        return _Page(items=items)

    def _new_items(
        self,
        items: list[Mapping[str, Any]],
        seen_ids: set[str],
    ) -> list[Mapping[str, Any]]:
        """Отбрасывает элементы без ``__id`` и уже встречавшиеся id."""
        fresh: list[Mapping[str, Any]] = []
        for item in items:
            document_id = _extract_document_id(item)
            if document_id is None or document_id in seen_ids:
                continue
            seen_ids.add(document_id)
            fresh.append(item)
        return fresh

    @staticmethod
    def _to_documents(
        app: ElmaApp,
        items: list[Mapping[str, Any]],
    ) -> list[ElmaDocument]:
        """Маппит сырые элементы ELMA365 в доменные документы."""
        documents: list[ElmaDocument] = []
        for item in items:
            document_id = _extract_document_id(item)
            if document_id is None:
                continue
            documents.append(
                ElmaDocument(document_id=document_id, app=app, raw=item),
            )
        return documents

    # ──────────────────────────────────────────────
    # Ретраи
    # ──────────────────────────────────────────────

    async def _sleep_backoff(self, attempt: int) -> None:
        """Экспоненциальная задержка с потолком: base * 2^(attempt-1)."""
        delay = min(self._retry_base_delay * (2 ** (attempt - 1)), self._retry_max_delay)
        await asyncio.sleep(delay)

    @staticmethod
    def _log_retry(
        app: ElmaApp,
        offset: int,
        attempt: int,
        error: Exception,
    ) -> None:
        """Логирует неудачную попытку без секретов."""
        logger.warning(
            "Попытка %s не удалась: doc_kind=%s, offset=%s, error_type=%s, error=%s",
            attempt,
            app.doc_kind.value,
            offset,
            type(error).__name__,
            error,
        )


class _Page:
    """Одна страница выдачи ELMA365."""

    __slots__ = ("items",)

    def __init__(self, items: list[Mapping[str, Any]]) -> None:
        self.items = items


def _extract_items(data: Any) -> list[Mapping[str, Any]] | None:
    """Извлекает массив элементов из ответа ELMA365.

    Поддерживаются формы: ``{"result": {"result": [...]}}``,
    ``{"result": [...]}``, ``{"items": [...]}``, ``{"documents": [...]}``
    и голый массив. Возвращает ``None``, если форма неизвестна.
    """
    if isinstance(data, list):
        return [item for item in data if isinstance(item, Mapping)]
    if not isinstance(data, dict):
        return None

    result = data.get("result")
    if isinstance(result, dict):
        inner = result.get("result")
        return _as_mapping_list(inner)
    if isinstance(result, list):
        return _as_mapping_list(result)
    for key in ("items", "documents"):
        nested = data.get(key)
        if isinstance(nested, list):
            return _as_mapping_list(nested)
    return None


def _as_mapping_list(value: Any) -> list[Mapping[str, Any]] | None:
    """Приводит значение к списку словарей, если это список."""
    if not isinstance(value, list):
        return None
    return [item for item in value if isinstance(item, Mapping)]


def _extract_document_id(item: Mapping[str, Any]) -> str | None:
    """Возвращает ``__id`` элемента либо ``None``, если его нет."""
    raw_id = item.get(ELMA_ID_FIELD)
    if isinstance(raw_id, str) and raw_id:
        return raw_id
    return None


def _short_body(response: httpx.Response) -> str:
    """Обрезанный текст тела ответа для сообщения об ошибке."""
    try:
        text = response.text
    except Exception:  # noqa: BLE001 — тело может быть недоступно после редиректа
        return "<тело недоступно>"
    return text[:300]


def _describe(data: Any) -> str:
    """Краткое описание структуры ответа для сообщения об ошибке."""
    if isinstance(data, dict):
        return f"ключи {sorted(data.keys())}"
    return type(data).__name__
