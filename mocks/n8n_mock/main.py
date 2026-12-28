"""Мок n8n для демо-стенда ecm-ocr-pipeline.

Зачем нужен: ``worker_service`` не обрабатывает документы сам — он передаёт
задачу в workflow n8n по webhook-ам, а ``ocr_service`` через n8n выполняет
распознавание. Настоящий n8n в демо не нужен: мок принимает те же webhook-и,
возвращает правдоподобные обезличенные ответы и — как настоящий workflow —
доводит задачу до конца: векторизует документ через ``ocr_service`` (там
работает мок Ollama) и вызывает callback завершения задачи.

Что здесь мок, а что настоящее — см. ``mocks/n8n_mock/README.md``.

Запуск: ``uvicorn main:app --host 0.0.0.0 --port 5678``.
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.call_registry import CallRegistry
from app.callback_client import ServiceCallbackClient
from app.config import settings
from app.fixtures import DocumentTextCatalog, ResponseTemplates
from app.handlers import WebhookProcessor
from app.routes import router
from app.text_builder import DocumentTextBuilder

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Готовит фикстуры, обработчик и HTTP-клиент callback-ов."""
    logging.basicConfig(
        level=getattr(logging, settings.log_level.upper(), logging.INFO),
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    )

    catalog = DocumentTextCatalog(settings.fixtures_dir)
    catalog.load()
    templates = ResponseTemplates(settings.fixtures_dir)
    templates.load()

    callbacks = ServiceCallbackClient(
        base_url=settings.ocr_service_base_url,
        token=settings.common_api_token,
        timeout_sec=settings.callback_timeout_sec,
        enabled=settings.callbacks_enabled,
    )
    registry = CallRegistry(settings.max_recorded_calls)

    app.state.registry = registry
    app.state.processor = WebhookProcessor(
        text_builder=DocumentTextBuilder(catalog, templates),
        templates=templates,
        callbacks=callbacks,
        registry=registry,
    )
    logger.info(
        "Мок n8n готов: документов в фикстуре=%d, callback-и=%s, ocr_service=%s",
        len(catalog),
        "включены" if callbacks.enabled else "выключены",
        settings.ocr_service_base_url,
    )

    yield

    await callbacks.aclose()
    logger.info("Мок n8n остановлен")


app = FastAPI(
    title="n8n Mock",
    version="1.0.0",
    description=(
        "Мок n8n для демо-стенда: принимает webhook-и конвейера обработки "
        "документов, отвечает правдоподобно и доводит задачу до конца "
        "(векторизация + callback завершения)."
    ),
    lifespan=lifespan,
    docs_url="/docs",
    redoc_url="/redoc",
    openapi_url="/openapi.json",
)

app.include_router(router)


@app.get("/", tags=["Health"])
async def health_check() -> dict[str, str]:
    """Health check: по нему docker compose ждёт готовности мока."""
    return {"status": "ok", "service": "n8n Mock"}
