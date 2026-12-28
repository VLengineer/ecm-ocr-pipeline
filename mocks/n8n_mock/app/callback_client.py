"""Callback-вызовы мока n8n в сервисы стенда.

Настоящий workflow n8n не только принимает webhook, но и завершает работу:
векторизует документ через ``ocr_service`` и вызывает callback задачи. Мок
повторяет обе ветки контракта:

* успех → ``POST /api/v1/vectors`` и ``POST /api/v1/tasks/{task_id}/complete``;
* ошибка векторизации → ``POST /api/v1/tasks/fail-processing`` с ``task_id``
  (та же ветка, что у workflow при падении), чтобы задача не осталась в
  ``processing`` и не заблокировала последовательную очередь.

Ошибки callback-ов не поднимаются наружу: webhook обязан ответить, иначе
worker_service будет считать задачу неуспешной. Итог возвращается строкой и
попадает в ответ мока.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

import httpx

logger = logging.getLogger(__name__)

#: Пути ocr_service, которые вызывает мок.
VECTORS_PATH = "/api/v1/vectors"
COMPLETE_TASK_PATH = "/api/v1/tasks/{task_id}/complete"
FAIL_TASK_PATH = "/api/v1/tasks/fail-processing"

#: Имя «workflow» в fail-callback: попадает в лог ocr_service.
WORKFLOW_NAME = "demo-n8n-mock"
FAILED_NODE = "vectorize_document"

#: Ограничение на объём текста, отправляемого на векторизацию: у сервиса свой
#: предел (1 000 000 символов), мок не должен к нему приближаться.
MAX_CONTENT_CHARS = 20_000

#: Поля метаданных, которые мок передаёт в векторное хранилище. Полный набор
#: полей ELMA365 в БД не нужен и раздувал бы строки.
METADATA_KEYS: tuple[str, ...] = (
    "doc_kind",
    "__id",
    "__name",
    "subject",
    "shortTitle",
    "task_id",
)


@dataclass(frozen=True)
class VectorizeOutcome:
    """Итог векторизации."""

    ok: bool
    chunks_count: int = 0
    detail: str = ""


class ServiceCallbackClient:
    """HTTP-клиент callback-ов в ``ocr_service``."""

    def __init__(
        self,
        *,
        base_url: str,
        token: str,
        timeout_sec: float,
        enabled: bool,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._token = token
        self._enabled = enabled and bool(token)
        self._client = httpx.AsyncClient(timeout=httpx.Timeout(timeout_sec))
        if enabled and not token:
            logger.warning(
                "Callback-и выключены: не задан COMMON_API_TOKEN. "
                "Задачи останутся в processing",
            )

    @property
    def enabled(self) -> bool:
        """Выполняются ли callback-и."""
        return self._enabled

    def _headers(self) -> dict[str, str]:
        """Заголовки с Bearer-токеном сервиса."""
        return {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self._token}",
        }

    async def aclose(self) -> None:
        """Закрывает HTTP-клиент."""
        if not self._client.is_closed:
            await self._client.aclose()

    async def vectorize(
        self,
        *,
        document_id: str,
        content: str,
        metadata: dict[str, Any],
    ) -> VectorizeOutcome:
        """Векторизует документ через ``ocr_service``."""
        if not self._enabled:
            return VectorizeOutcome(ok=False, detail="disabled")
        payload = {
            "document_id": document_id,
            "content": content[:MAX_CONTENT_CHARS],
            "metadata": self._compact_metadata(metadata),
        }
        try:
            response = await self._client.post(
                f"{self._base_url}{VECTORS_PATH}",
                json=payload,
                headers=self._headers(),
            )
            response.raise_for_status()
            body = response.json()
            return VectorizeOutcome(
                ok=True,
                chunks_count=int(body.get("chunks_count", 0)),
                detail="ok",
            )
        except httpx.HTTPError as error:
            logger.warning(
                "Векторизация не удалась: document_id=%s, error=%s",
                document_id,
                error,
            )
            return VectorizeOutcome(ok=False, detail=type(error).__name__)
        except ValueError as error:
            logger.warning(
                "Ответ векторизации не является JSON: document_id=%s, error=%s",
                document_id,
                error,
            )
            return VectorizeOutcome(ok=False, detail="invalid json")

    async def complete_task(self, task_id: str | None) -> str:
        """Переводит задачу в ``completed``."""
        if not task_id:
            return "skipped:no task_id"
        if not self._enabled:
            return "disabled"
        url = f"{self._base_url}{COMPLETE_TASK_PATH.format(task_id=task_id)}"
        try:
            response = await self._client.post(url, json={}, headers=self._headers())
            response.raise_for_status()
            return "ok"
        except httpx.HTTPError as error:
            logger.warning(
                "Callback /complete не удался: task_id=%s, error=%s",
                task_id,
                error,
            )
            return f"error:{type(error).__name__}"

    async def fail_task(self, task_id: str | None, reason: str) -> str:
        """Снимает задачу из ``processing`` (ветка ошибки workflow)."""
        if not task_id:
            return "skipped:no task_id"
        if not self._enabled:
            return "disabled"
        payload = {
            "task_id": task_id,
            "workflow_name": WORKFLOW_NAME,
            "failed_node": FAILED_NODE,
            "reason": reason[:200],
        }
        try:
            response = await self._client.post(
                f"{self._base_url}{FAIL_TASK_PATH}",
                json=payload,
                headers=self._headers(),
            )
            response.raise_for_status()
            return "ok"
        except httpx.HTTPError as error:
            logger.warning(
                "Callback /fail-processing не удался: task_id=%s, error=%s",
                task_id,
                error,
            )
            return f"error:{type(error).__name__}"

    @staticmethod
    def _compact_metadata(metadata: dict[str, Any]) -> dict[str, Any]:
        """Оставляет только нужные ключи и гарантирует ``doc_kind``."""
        compact = {key: metadata[key] for key in METADATA_KEYS if key in metadata}
        compact.setdefault("doc_kind", "generic_document")
        return compact
