"""Обработчики webhook-ов: собирают ответ и выполняют callback-и.

Один класс на все webhook-и: ветки различаются только тем, что возвращают, а
работа с HTTP и журналом вынесена в :class:`ServiceCallbackClient` и
:class:`CallRegistry`.
"""

from __future__ import annotations

import logging
from typing import Any

from app.call_registry import CallRegistry
from app.callback_client import ServiceCallbackClient
from app.fixtures import ResponseTemplates
from app.schemas import (
    CreateDocumentResponse,
    IncomingWebhook,
    OcrResponse,
    RagResponse,
    RecognitionResponse,
    ReportResponse,
)
from app.text_builder import DocumentTextBuilder

logger = logging.getLogger(__name__)

#: Сколько первых символов распознанного текста показывать в ответе webhook.
#: Полный текст уходит только в векторное хранилище.
RESPONSE_TEXT_PREVIEW_CHARS = 400

#: Значение по умолчанию для типа документа, если определить не удалось.
FALLBACK_DOC_KIND = "generic_document"


class WebhookProcessor:
    """Выполняет работу, которую в настоящем стенде делает workflow n8n."""

    def __init__(
        self,
        *,
        text_builder: DocumentTextBuilder,
        templates: ResponseTemplates,
        callbacks: ServiceCallbackClient,
        registry: CallRegistry,
    ) -> None:
        self._text_builder = text_builder
        self._templates = templates
        self._callbacks = callbacks
        self._registry = registry

    # ── распознавание ───────────────────────────────────────────────────────

    async def recognize(self, payload: IncomingWebhook) -> RecognitionResponse:
        """``POST /webhook/recognize_document``: только распознанный текст."""
        document_id = payload.document_id
        text = self._text_builder.build(document_id, payload.extra())
        self._registry.record(
            path="/webhook/recognize_document",
            kind="recognize_document",
            task_id=payload.task_id,
            document_id=document_id,
            outcome="ok",
            details={"text_length": len(text)},
        )
        return RecognitionResponse(
            raw_text=text,
            document_id=document_id,
            document_type=payload.document_type,
            pages=1,
        )

    # ── OCR-ветка ───────────────────────────────────────────────────────────

    async def ocr(self, payload: IncomingWebhook) -> OcrResponse:
        """``POST /webhook/ocr``: распознавание страниц и завершение задачи."""
        document_id = payload.document_id
        text = self._text_builder.build(document_id, payload.extra())
        pages = len(payload.base64_document)
        completed = await self._callbacks.complete_task(payload.task_id)
        self._registry.record(
            path="/webhook/ocr",
            kind="ocr",
            task_id=payload.task_id,
            document_id=document_id,
            outcome="ok",
            details={"pages": pages, "callback": completed},
        )
        return OcrResponse(
            status="ok",
            task_id=payload.task_id,
            document_id=document_id,
            pages=pages,
            raw_text=text[:RESPONSE_TEXT_PREVIEW_CHARS],
            callback=completed,
        )

    # ── RAG-ветка ───────────────────────────────────────────────────────────

    async def fill_rag(self, doc_kind: str, payload: IncomingWebhook) -> RagResponse:
        """``POST /webhook/fill_rag_*``: векторизация документа и callback.

        Ветка ошибки повторяет поведение настоящего workflow: если
        векторизация не удалась, вызывается ``fail-processing``, и задача не
        остаётся в ``processing``.
        """
        fields = payload.extra()
        document_id = str(fields.get("__id") or "")
        kind = self._text_builder.doc_kind(document_id, doc_kind)
        text = self._text_builder.build(document_id, fields)
        metadata: dict[str, Any] = {**fields, "doc_kind": kind}
        if payload.task_id:
            metadata["task_id"] = payload.task_id

        outcome = await self._callbacks.vectorize(
            document_id=document_id,
            content=text,
            metadata=metadata,
        )
        if outcome.ok:
            callback = await self._callbacks.complete_task(payload.task_id)
        else:
            callback = await self._callbacks.fail_task(
                payload.task_id,
                f"vectorize failed: {outcome.detail}",
            )

        self._registry.record(
            path=f"/webhook/fill_rag_{doc_kind}",
            kind=f"fill_rag_{doc_kind}",
            task_id=payload.task_id,
            document_id=document_id or None,
            outcome="ok" if outcome.ok else "vectorize_failed",
            details={"chunks_count": outcome.chunks_count, "callback": callback},
        )
        return RagResponse(
            status="ok" if outcome.ok else "vectorize_failed",
            doc_kind=kind,
            task_id=payload.task_id,
            document_id=document_id or None,
            chunks_count=outcome.chunks_count,
            summary=self._templates.rag_summary,
            callback=callback,
        )

    # ── создание документа и отчёты ─────────────────────────────────────────

    async def create_document(self, payload: IncomingWebhook) -> CreateDocumentResponse:
        """``POST /webhook/create_elma_document``: правдоподобный ответ."""
        document_id = payload.document_id or ""
        created_record_id = f"mock-created-{document_id or 'document'}"
        completed = await self._callbacks.complete_task(payload.task_id)
        self._registry.record(
            path="/webhook/create_elma_document",
            kind="create_elma_document",
            task_id=payload.task_id,
            document_id=document_id or None,
            outcome="ok",
            details={"callback": completed},
        )
        return CreateDocumentResponse(
            status="created",
            task_id=payload.task_id,
            document_id=document_id or None,
            created_record_id=created_record_id,
        )

    async def report(
        self,
        workflow: str,
        path: str,
        payload: IncomingWebhook,
    ) -> ReportResponse:
        """Webhook-и отчётов аналитики: любой 2xx — успех для сервиса."""
        self._registry.record(
            path=path,
            kind=workflow,
            task_id=None,
            document_id=None,
            outcome="accepted",
            details={"run_id": payload.run_id, "source": payload.source},
        )
        return ReportResponse(
            status="accepted",
            workflow=workflow,
            run_id=payload.run_id,
            source=payload.source,
        )
