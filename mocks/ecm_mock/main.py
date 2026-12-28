"""Мок ELMA365 для демо-стенда ecm-ocr-pipeline.

Зачем нужен: три сервиса стенда читают документы из ECM — ``sync_service``
обходит пять приложений ELMA, ``ocr_service`` забирает входящие и исходящие
письма, ``analytics_service`` собирает сделки, компании, задачи, проекты и
файлы. Настоящей ECM-системы в демо нет, поэтому её заменяет этот мок: он
воспроизводит выведенный из клиентов контракт Web API ``/pub/v1`` и отдаёт
файлы вымышленных документов из ``demo/data``.

Данные берутся из JSON-фикстур ``mocks/fixtures/ecm_*.json``, которые пишет
``tools/gen_demo_data.py``: в коде мока вымышленных данных нет.

Что здесь мок, а что настоящее — см. ``mocks/ecm_mock/README.md``.

Запуск: ``uvicorn main:app --host 0.0.0.0 --port 8080``.
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.config import settings
from app.field_filter import FieldValueExtractor, FilterMatcher
from app.file_store import FileStore
from app.fixtures import FixtureStore
from app.listing import ListEngine
from app.routes_apps import router as apps_router
from app.routes_diagnostics import router as diagnostics_router
from app.routes_disk import router as disk_router
from app.routes_legacy import router as legacy_router
from app.url_injector import DownloadUrlInjector

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Загружает фикстуры и собирает зависимости мока."""
    logging.basicConfig(
        level=getattr(logging, settings.log_level.upper(), logging.INFO),
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    )

    store = FixtureStore(settings.fixtures_dir)
    store.load()
    files = FileStore(settings.data_dir, settings.public_base, store)
    app.state.store = store
    app.state.files = files
    app.state.list_engine = ListEngine(
        matcher=FilterMatcher(FieldValueExtractor()),
        url_injector=DownloadUrlInjector(files),
    )

    logger.info(
        "Мок ELMA365 готов: публичный адрес=%s, приложений=%d, файлов=%d, "
        "устаревшие пути: %s и %s",
        settings.public_base,
        len(store.known_apps()),
        len(store.file_records()),
        settings.legacy_incoming_path,
        settings.legacy_outgoing_path,
    )

    yield
    logger.info("Мок ELMA365 остановлен")


app = FastAPI(
    title="ELMA365 Mock",
    version="1.0.0",
    description=(
        "Мок ECM-системы для демо-стенда: списки документов, сделок, компаний, "
        "задач и проектов, статусы приложений, создание и обновление элементов, "
        "метаданные файлов, ссылки и скачивание."
    ),
    lifespan=lifespan,
    docs_url="/docs",
    redoc_url="/redoc",
    openapi_url="/openapi.json",
)

app.include_router(apps_router)
app.include_router(disk_router)
app.include_router(legacy_router)
app.include_router(diagnostics_router)


@app.get("/", tags=["Health"])
async def health_check() -> dict[str, str]:
    """Health check: по нему docker compose ждёт готовности мока."""
    return {"status": "ok", "service": "ELMA365 Mock"}
