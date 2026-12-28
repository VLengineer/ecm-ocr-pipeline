"""
ELMA365 HTTP client.

Инфраструктурный слой: HTTP-клиент для взаимодействия с ELMA365 API.

Безопасность скачивания документов:
* URL проверяется до запроса: только ``https`` (``http`` — лишь для хостов
  из allowlist/``http``-конфигурации для dev), hostname обязан входить в
  allowlist (хост ``ELMA_BASE_URL`` + ``ELMA_DOWNLOAD_ALLOWED_HOSTS``);
* userinfo в URL запрещён; IP-адреса private/loopback/link-local и прочие
  непубличные отклоняются через ``ipaddress``;
* редиректы не выполняются (``follow_redirects=False``), чтобы проверенный
  хост не подменился через 3xx;
* заголовок ``Authorization`` отправляется только на хост ``ELMA_BASE_URL``,
  для остальных разрешённых хостов — без токена;
* в логах только ``sanitize_url(url)``: без query, fragment и userinfo.
"""

from __future__ import annotations

import base64
import ipaddress
import logging
from typing import Optional
from urllib.parse import urlsplit

import httpx

from app.core.config import Settings, settings
from app.core.utils import sanitize_url

logger = logging.getLogger(__name__)

#: Схемы, которые могут использоваться для скачивания.
_HTTPS_SCHEME = "https"
_HTTP_SCHEME = "http"


class _InvalidDownloadUrl(ValueError):
    """URL не прошёл проверку безопасности (сообщение безопасно для лога)."""


def _normalize_host(value: str) -> str:
    """Приводит хост/URL из настройки к hostname в нижнем регистре."""
    raw = value.strip()
    if not raw:
        return ""
    try:
        parsed = urlsplit(raw if "://" in raw else f"//{raw}")
    except ValueError:
        return ""
    hostname = parsed.hostname or ""
    return hostname.lower().rstrip(".")


def _is_forbidden_host(hostname: str) -> bool:
    """Возвращает ``True`` для хоста, который нельзя скачивать.

    Private/loopback/link-local/reserved/multicast/unspecified, а также
    CGNAT и прочие не-глобальные IP-диапазоны отклоняются; ``localhost`` и
    ``*.localhost`` тоже (они всегда указывают на петлю). Для обычных
    доменных имён возвращает ``False`` (проверка allowlist — отдельно).
    """
    if hostname == "localhost" or hostname.endswith(".localhost"):
        return True
    try:
        address = ipaddress.ip_address(hostname)
    except ValueError:
        return False
    return not address.is_global


class ElmaClient:
    """HTTP-клиент для взаимодействия с ELMA365 API."""

    def __init__(self, config: Settings | None = None) -> None:
        """Инициализация клиента.

        Args:
            config: Конфигурация (по умолчанию глобальный ``settings``;
                параметр удобен для тестов).
        """
        self._config = config or settings
        self._base_url = self._config.elma_base_url.rstrip("/")
        self._api_token = self._config.elma_token
        self._list_path = self._config.elma_list_path
        self._outgoing_list_path = self._config.elma_outgoing_list_path
        self._timeout = float(self._config.elma_request_timeout_sec)

        parsed_base = urlsplit(self._base_url)
        self._base_host = (parsed_base.hostname or "").lower().rstrip(".")
        self._base_scheme = (parsed_base.scheme or "").lower()

    # ──────────────────────────────────────────────
    # Allowlist и заголовки
    # ──────────────────────────────────────────────

    @property
    def _extra_allowed_hosts(self) -> set[str]:
        """Дополнительные разрешённые хосты из ``ELMA_DOWNLOAD_ALLOWED_HOSTS``."""
        return {
            normalized
            for normalized in (
                _normalize_host(value)
                for value in self._config.elma_download_allowed_hosts
            )
            if normalized
        }

    @property
    def _allowed_download_hosts(self) -> set[str]:
        """Разрешённые хосты: хост ``ELMA_BASE_URL`` + дополнительные."""
        allowed = set(self._extra_allowed_hosts)
        if self._base_host:
            allowed.add(self._base_host)
        return allowed

    @property
    def _http_allowed_hosts(self) -> set[str]:
        """Хосты, для которых допустим ``http`` (только dev/явный allowlist).

        Для базового хоста ``http`` разрешён, только если сам ``ELMA_BASE_URL``
        использует ``http`` (dev-контур). Явно перечисленные в
        ``ELMA_DOWNLOAD_ALLOWED_HOSTS`` хосты считаются разрешёнными и по
        ``http``. Понижение ``https``-хоста до ``http`` отклоняется.
        """
        http_hosts = set(self._extra_allowed_hosts)
        if self._base_host and self._base_scheme == _HTTP_SCHEME:
            http_hosts.add(self._base_host)
        return http_hosts

    def _auth_headers(self) -> dict[str, str]:
        """Возвращает заголовки авторизации."""
        return {
            "Authorization": f"Bearer {self._api_token}",
            "Content-Type": "application/json",
        }

    def _download_headers(self, hostname: str) -> dict[str, str]:
        """Заголовки скачивания: токен — только на хост ``ELMA_BASE_URL``."""
        if hostname == self._base_host:
            return self._auth_headers()
        # Прочим разрешённым хостам токен ELMA не отправляем.
        return {"Content-Type": "application/json"}

    # ──────────────────────────────────────────────
    # Валидация URL скачивания
    # ──────────────────────────────────────────────

    def _validate_download_url(self, document_url: str) -> str:
        """Проверяет URL скачивания и возвращает нормализованный hostname.

        Raises:
            _InvalidDownloadUrl: URL небезопасен/не разрешён. Текст ошибки
                не содержит сам URL и безопасен для лога.
        """
        if not isinstance(document_url, str) or not document_url.strip():
            raise _InvalidDownloadUrl("URL не задан")

        try:
            parsed = urlsplit(document_url.strip())
        except ValueError:
            raise _InvalidDownloadUrl("URL не удалось разобрать")

        # userinfo (user:pass@host) запрещён: может использоваться для
        # подмены authority и утечки учётных данных.
        if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
            raise _InvalidDownloadUrl("userinfo в URL запрещён")

        scheme = (parsed.scheme or "").lower()
        if scheme not in (_HTTPS_SCHEME, _HTTP_SCHEME):
            raise _InvalidDownloadUrl("схема URL не разрешена")

        hostname = (parsed.hostname or "").lower().rstrip(".")
        if not hostname:
            raise _InvalidDownloadUrl("в URL отсутствует хост")

        try:
            parsed.port
        except ValueError:
            raise _InvalidDownloadUrl("некорректный порт в URL")

        if _is_forbidden_host(hostname):
            raise _InvalidDownloadUrl("хост не является публичным")

        allowed_hosts = self._allowed_download_hosts
        if hostname not in allowed_hosts:
            raise _InvalidDownloadUrl("хост отсутствует в allowlist")

        if scheme == _HTTP_SCHEME and hostname not in self._http_allowed_hosts:
            raise _InvalidDownloadUrl("http не разрешён для этого хоста")

        return hostname

    # ──────────────────────────────────────────────
    # Списки документов
    # ──────────────────────────────────────────────

    @staticmethod
    def _extract_items(data: object) -> list:
        """Извлекает массив элементов из ответа ELMA365.

        Поддерживаются формы: ``{"result": {"result": [...]}}``,
        ``{"result": [...]}``, ``{"items": [...]}``, ``{"documents": [...]}``
        и голый массив.
        """
        if isinstance(data, list):
            return data
        if isinstance(data, dict):
            result_wrapper = data.get("result")
            if isinstance(result_wrapper, dict):
                return result_wrapper.get("result", [])
            if isinstance(result_wrapper, list):
                return result_wrapper
            return data.get("items", data.get("documents", []))
        return []

    async def _fetch_list(self, path: str, label: str) -> list[dict]:
        """Общий запрос списка документов ELMA365.

        Args:
            path: Путь API (например, ``/api/documents``).
            label: Человекочитаемая метка для логов («входящие»/«исходящие»).

        Returns:
            list[dict]: Список документов в виде словарей.

        Raises:
            httpx.HTTPError: При ошибке HTTP-запроса (как и раньше).
        """
        url = f"{self._base_url}{path}"
        sanitized = sanitize_url(url)
        logger.info("Запрос к ELMA365 API (%s): POST %s", label, sanitized)
        logger.debug("Base URL: %s, path: %s", sanitize_url(self._base_url), sanitize_url(path))

        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                response = await client.post(
                    url,
                    headers=self._auth_headers(),
                    json={"active": True, "size": 2000},
                )
                response.raise_for_status()

                data = response.json()
                logger.debug(
                    "ELMA365 response keys (%s): %s",
                    label,
                    list(data.keys()) if isinstance(data, dict) else type(data).__name__,
                )

                items = self._extract_items(data)
                logger.info("Получено %d %s документов из ELMA365", len(items), label)
                return items

        except httpx.HTTPStatusError as error:
            logger.error(
                "HTTP error при запросе к ELMA365 API (%s): status=%s | URL: %s",
                label,
                error.response.status_code,
                sanitized,
            )
            raise
        except httpx.HTTPError as error:
            logger.error(
                "Ошибка при запросе к ELMA365 API (%s): error_type=%s | URL: %s",
                label,
                type(error).__name__,
                sanitized,
            )
            raise

    async def get_documents_list(self) -> list[dict]:
        """
        Получить список входящих документов из ELMA365.

        ELMA365 возвращает массив объектов с полями __id, __name и т.д.

        Returns:
            list[dict]: Список документов в виде словарей.
        """
        return await self._fetch_list(self._list_path, "входящих")

    async def get_outgoing_documents_list(self) -> list[dict]:
        """
        Получить список исходящих документов из ELMA365.

        ELMA365 возвращает массив объектов с полями __id, __name, signer, legalEntity и т.д.

        Returns:
            list[dict]: Список документов в виде словарей.
        """
        return await self._fetch_list(self._outgoing_list_path, "исходящих")

    # ──────────────────────────────────────────────
    # Скачивание документа
    # ──────────────────────────────────────────────

    async def download_document(self, document_url: str) -> Optional[bytes]:
        """
        Скачать документ из ELMA365.

        Args:
            document_url: URL документа для скачивания.

        Returns:
            bytes | None: Содержимое документа или None при ошибке.
        """
        sanitized = sanitize_url(document_url)

        try:
            hostname = self._validate_download_url(document_url)
        except _InvalidDownloadUrl as error:
            logger.warning(
                "Скачивание документа отклонено: url=%s, reason=%s",
                sanitized,
                error,
            )
            return None

        logger.info("Скачивание документа: %s", sanitized)

        try:
            # follow_redirects=False: проверенный хост не должен подменяться
            # редиректом на внутренний адрес.
            async with httpx.AsyncClient(
                timeout=self._timeout,
                follow_redirects=False,
            ) as client:
                response = await client.post(
                    document_url,
                    headers=self._download_headers(hostname),
                    json={},
                )
                response.raise_for_status()
                content = response.content
                logger.info("Документ скачан успешно, размер: %d bytes", len(content))
                return content

        except httpx.HTTPStatusError as error:
            # Не логируем str(error): он содержит полный URL с query.
            logger.error(
                "Ошибка при скачивании документа %s: HTTP %s",
                sanitized,
                error.response.status_code,
            )
            return None
        except httpx.HTTPError as error:
            logger.error(
                "Ошибка при скачивании документа %s: error_type=%s",
                sanitized,
                type(error).__name__,
            )
            return None
        except (ValueError, OSError) as error:
            # httpx.InvalidURL не наследуется от httpx.HTTPError; битый URL
            # не должен ронять вызывающий код — возвращаем None как раньше.
            logger.error(
                "Ошибка при скачивании документа %s: error_type=%s",
                sanitized,
                type(error).__name__,
            )
            return None

    async def get_document_base64(self, document_url: str) -> Optional[str]:
        """
        Получить документ в формате base64.

        Args:
            document_url: URL документа для скачивания.

        Returns:
            str | None: Base64 закодированный документ или None при ошибке.
        """
        content = await self.download_document(document_url)
        if content:
            return base64.b64encode(content).decode("utf-8")
        return None
