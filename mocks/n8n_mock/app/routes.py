"""HTTP-маршруты мока n8n.

Пути совпадают с настройками сервисов стенда:

* ``worker_service`` — ``/webhook/ocr`` и пять ``/webhook/fill_rag_*``;
* ``ocr_service`` — ``/webhook/recognize_document``, ``/webhook/ocr``,
  ``/webhook/create_elma_document``;
* ``analytics_service`` — webhook-и отчётов.

Роуты тонкие: разбирают вход и передают работу
:class:`app.handlers.WebhookProcessor`.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Query, Request

from app.handlers import WebhookProcessor
from app.schemas import (
    CreateDocumentResponse,
    IncomingWebhook,
    OcrResponse,
    RagResponse,
    RecognitionResponse,
    ReportResponse,
)

logger = logging.getLogger(__name__)

router = APIRouter()

#: Сколько последних вызовов отдавать в диагностическом маршруте по умолчанию.
DEFAULT_CALLS_LIMIT = 50

#: Верхняя граница параметра ``limit`` диагностического маршрута.
MAX_CALLS_LIMIT = 200


def _processor(request: Request) -> WebhookProcessor:
    """Обработчик из состояния приложения (создан в lifespan)."""
    return request.app.state.processor


@router.post("/webhook/recognize_document", response_model=RecognitionResponse)
async def recognize_document(
    payload: IncomingWebhook,
    request: Request,
) -> RecognitionResponse:
    """Распознавание документа: ``ocr_service`` читает ``raw_text``."""
    logger.info("webhook recognize_document: document_id=%s", payload.document_id)
    return await _processor(request).recognize(payload)


@router.post("/webhook/ocr", response_model=OcrResponse)
async def ocr(payload: IncomingWebhook, request: Request) -> OcrResponse:
    """OCR-ветка конвейера: страницы документа приходят в base64."""
    logger.info(
        "webhook ocr: task_id=%s, document_id=%s, страниц=%d",
        payload.task_id,
        payload.document_id,
        len(payload.base64_document),
    )
    return await _processor(request).ocr(payload)


@router.post(
    "/webhook/create_elma_document",
    response_model=CreateDocumentResponse,
)
@router.post(
    "/webhook/create_document",
    response_model=CreateDocumentResponse,
    include_in_schema=False,
)
async def create_document(
    payload: IncomingWebhook,
    request: Request,
) -> CreateDocumentResponse:
    """Создание документа в ECM: имена путей у сервисов различаются."""
    logger.info("webhook create_elma_document: document_id=%s", payload.document_id)
    return await _processor(request).create_document(payload)


@router.post(
    "/webhook/fill_rag_incoming_correspondence",
    response_model=RagResponse,
)
async def fill_rag_incoming_correspondence(
    payload: IncomingWebhook,
    request: Request,
) -> RagResponse:
    """RAG по входящей корреспонденции."""
    return await _processor(request).fill_rag("incoming_correspondence", payload)


@router.post(
    "/webhook/fill_rag_outgoing_correspondence",
    response_model=RagResponse,
)
async def fill_rag_outgoing_correspondence(
    payload: IncomingWebhook,
    request: Request,
) -> RagResponse:
    """RAG по исходящей корреспонденции."""
    return await _processor(request).fill_rag("outgoing_correspondence", payload)


@router.post("/webhook/fill_rag_incoming_contract", response_model=RagResponse)
async def fill_rag_incoming_contract(
    payload: IncomingWebhook,
    request: Request,
) -> RagResponse:
    """RAG по входящему договору."""
    return await _processor(request).fill_rag("incoming_contract", payload)


@router.post("/webhook/fill_rag_outgoing_contract", response_model=RagResponse)
async def fill_rag_outgoing_contract(
    payload: IncomingWebhook,
    request: Request,
) -> RagResponse:
    """RAG по исходящему договору."""
    return await _processor(request).fill_rag("outgoing_contract", payload)


@router.post("/webhook/fill_rag_generic_document", response_model=RagResponse)
async def fill_rag_generic_document(
    payload: IncomingWebhook,
    request: Request,
) -> RagResponse:
    """RAG по произвольному документу договорного раздела."""
    return await _processor(request).fill_rag("generic_document", payload)


@router.post("/webhook/analytics-crm-weekly", response_model=ReportResponse)
async def analytics_crm_weekly(
    payload: IncomingWebhook,
    request: Request,
) -> ReportResponse:
    """Ручной refresh недельной аналитики CRM."""
    return await _processor(request).report(
        "analytics-crm-weekly",
        "/webhook/analytics-crm-weekly",
        payload,
    )


@router.post("/webhook/project-reports-ai", response_model=ReportResponse)
async def project_reports_ai(
    payload: IncomingWebhook,
    request: Request,
) -> ReportResponse:
    """Формирование отчёта по проектам."""
    return await _processor(request).report(
        "project-reports-ai",
        "/webhook/project-reports-ai",
        payload,
    )


@router.post("/webhook/closed-reports-ai", response_model=ReportResponse)
async def closed_reports_ai(
    payload: IncomingWebhook,
    request: Request,
) -> ReportResponse:
    """Формирование отчёта по закрытым сделкам."""
    return await _processor(request).report(
        "closed-reports-ai",
        "/webhook/closed-reports-ai",
        payload,
    )


@router.get("/api/_calls", summary="Диагностика мока: принятые вызовы")
async def recorded_calls(
    request: Request,
    limit: int = Query(default=DEFAULT_CALLS_LIMIT, ge=1, le=MAX_CALLS_LIMIT),
) -> dict[str, object]:
    """Показывает последние вызовы — видно, что конвейер дошёл до n8n.

    Маршрут есть только у мока: в настоящем n8n его нет.
    """
    registry = request.app.state.registry
    return {"counts": registry.counts(), "calls": registry.recent(limit)}
