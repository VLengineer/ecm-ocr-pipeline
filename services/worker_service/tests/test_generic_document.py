"""
Тесты индексации произвольных документов (``generic_document``) в worker_service.

Проверяется:
* ``CallType.FILL_RAG_GENERIC_DOCUMENT`` есть в схемах воркера;
* задача ``fill_rag_generic_document`` маршрутизируется в
  ``fill_rag_generic_document_request``, а не в OCR/другие fill_rag-методы;
* схема запроса принимает metadata generic-документа (``__id``, ``__name``,
  ``__createdAt``, ``__file``, ``project``, ``deal``), опциональное ``url``
  может быть ``None`` или отсутствовать;
* ``RequestService.fill_rag_generic_document_request`` шлёт POST на
  ``n8n_fill_rag_generic_document_webhook_url`` с алиасами и ``doc_kind``.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from app.core.config import settings
from app.schemas.schemas import (
    CallType,
    FillRagGenericDocumentRequest,
    State,
    Task,
)
from app.repositories.task_repository import TaskRepository
from app.services.request_service import RequestService
from app.services.worker_service import Worker


class _MockSessionContextManager:
    """Асинхронный контекстный менеджер, возвращающий заданную сессию."""

    def __init__(self, session):
        self._session = session

    async def __aenter__(self):
        return self._session

    async def __aexit__(self, exc_type, exc, tb):
        await self._session.close()
        return False


def _make_mock_session():
    """Создаёт мок async_session, поддерживающий async with."""
    return _MockSessionContextManager(AsyncMock())


def _make_mock_repository(next_task):
    """Мок TaskRepository: одна waiting-задача, затем пустая очередь."""
    repo = AsyncMock(spec=TaskRepository)
    repo.reclaim_stale_processing_tasks = AsyncMock(return_value=[])
    repo.has_active_tasks = AsyncMock(return_value=False)
    repo.get_next_waiting_task = AsyncMock(side_effect=[next_task] + [None] * 100)
    repo.get_next_retryable_error_task = AsyncMock(return_value=None)
    repo.update_task_state = AsyncMock()
    repo.increment_retry_and_reset_state = AsyncMock()
    repo.schedule_secondary_retry = AsyncMock()
    repo.mark_task_permanently_failed = AsyncMock()
    return repo


class TestGenericCallTypeSchema:
    """CallType и схема запроса generic_document."""

    def test_call_type_value(self):
        """Значение совпадает с правилом fill_rag_<doc_kind>."""
        assert CallType.FILL_RAG_GENERIC_DOCUMENT == "fill_rag_generic_document"

    def test_schema_accepts_generic_metadata(self):
        """Схема принимает metadata generic-документа с алиасами."""
        request = FillRagGenericDocumentRequest(
            task_id=uuid4(),
            __id="generic-doc-1",
            __name="КС-2 Шипилова.xlsx",
            __createdAt="2025-06-26T05:53:52Z",
            __file=["file-1"],
            url=None,
            doc_kind="generic_document",
            shortTitle="КС-2 Шипилова",
            project=["project-1"],
            deal=[],
            counterparty=[],
        )

        assert request.id == "generic-doc-1"
        assert request.name == "КС-2 Шипилова.xlsx"
        assert request.files == ["file-1"]
        assert request.project == ["project-1"]
        assert request.doc_kind == "generic_document"

    def test_schema_allows_missing_url(self):
        """Без ``url`` (или с ``url=None``) валидация проходит."""
        request = FillRagGenericDocumentRequest(
            __id="generic-doc-2",
            __name="КС-3.xlsx",
            __createdAt="2025-06-26T05:50:56Z",
            __file=["file-2"],
        )

        assert request.url is None

    def test_schema_requires_id(self):
        """``__id`` обязателен — иначе задача не может быть отправлена."""
        with pytest.raises(Exception):
            FillRagGenericDocumentRequest(
                __name="КС-3.xlsx",
                __createdAt="2025-06-26T05:50:56Z",
            )


class TestGenericRequestService:
    """Отправка запроса в n8n."""

    async def test_sends_post_to_generic_webhook_with_aliases(self):
        """POST уходит на URL generic-вебхука, payload содержит алиасы и doc_kind."""
        request = FillRagGenericDocumentRequest(
            task_id=uuid4(),
            __id="generic-doc-1",
            __name="КС-2.xlsx",
            __createdAt="2025-06-26T05:53:52Z",
            __file=["file-1"],
            doc_kind="generic_document",
            project=["project-1"],
        )
        response = MagicMock()
        response.status_code = 200
        response.json.return_value = {"status": "ok"}
        response.raise_for_status.return_value = None
        client = AsyncMock()
        client.post = AsyncMock(return_value=response)
        client.is_closed = False

        service = RequestService()
        service._client = client

        result = await service.fill_rag_generic_document_request(request)

        assert result == {"status": "ok"}
        called_url = client.post.call_args.args[0]
        assert called_url == settings.n8n_fill_rag_generic_document_webhook_url
        payload = client.post.call_args.kwargs["json"]
        assert payload["__id"] == "generic-doc-1"
        assert payload["__name"] == "КС-2.xlsx"
        assert payload["__file"] == ["file-1"]
        assert payload["doc_kind"] == "generic_document"
        assert payload["project"] == ["project-1"]
        await service.close()


class TestGenericRouting:
    """Маршрутизация Worker по call_type."""

    @patch("app.services.worker_service.settings")
    @patch("app.services.worker_service.TaskRepository")
    @patch("app.services.worker_service.async_session")
    async def test_worker_routes_generic_to_generic_request(
        self,
        mock_async_session,
        mock_task_repo_cls,
        mock_settings,
        mock_request_service,
        sample_generic_task,
    ):
        """fill_rag_generic_document вызывает fill_rag_generic_document_request."""
        mock_settings.worker_max_retries = 3
        mock_settings.worker_max_secondary_retries = 3
        mock_settings.worker_secondary_retry_interval_sec = 300
        mock_settings.worker_poll_interval_sec = 5
        mock_async_session.return_value = _make_mock_session()

        repo = _make_mock_repository(next_task=sample_generic_task)
        mock_task_repo_cls.return_value = repo

        worker = Worker(mock_request_service, poll_interval=0.05)

        task = asyncio.create_task(worker.start())
        await asyncio.sleep(1.0)
        await worker.stop()
        await asyncio.wait_for(task, timeout=2.0)

        mock_request_service.fill_rag_generic_document_request.assert_awaited_once()
        mock_request_service.ocr_request.assert_not_awaited()
        mock_request_service.fill_rag_incoming_correspondence_request.assert_not_awaited()
        mock_request_service.fill_rag_outgoing_correspondence_request.assert_not_awaited()
        mock_request_service.fill_rag_incoming_contract_request.assert_not_awaited()
        mock_request_service.fill_rag_outgoing_contract_request.assert_not_awaited()
