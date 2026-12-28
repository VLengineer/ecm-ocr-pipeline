"""Мок Ollama для демо-стенда ecm-ocr-pipeline.

Зачем нужен: ``ocr_service`` при векторизации документа обращается к Ollama
(``POST {OLLAMA_HOST}:{OLLAMA_PORT}/api/embed``). Настоящая модель требует
несколько гигабайт весов и GPU, поэтому в демо её заменяет этот мок: он отдаёт
детерминированные вектора нужной размерности (одна и та же строка — один и тот
же вектор), и конвейер работает без интернета.

Что здесь мок, а что настоящее — см. ``mocks/ollama_mock/README.md``.

Запуск: ``uvicorn main:app --host 0.0.0.0 --port 11435``.
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.config import settings
from app.embedder import DeterministicEmbedder
from app.fixtures import EmbeddingSpecLoader
from app.routes import router

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Готовит эмбеддер один раз при старте и кладёт его в ``app.state``."""
    logging.basicConfig(
        level=getattr(logging, settings.log_level.upper(), logging.INFO),
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    )
    spec = EmbeddingSpecLoader(settings.fixtures_dir).load()
    app.state.embedder = DeterministicEmbedder(spec)
    logger.info(
        "Мок Ollama готов: алгоритм=%s, размерность=%d, модель=%s",
        spec.algorithm,
        spec.dimension,
        spec.model,
    )
    yield
    logger.info("Мок Ollama остановлен")


app = FastAPI(
    title="Ollama Mock",
    version="1.0.0",
    description=(
        "Мок Ollama для демо-стенда: детерминированные эмбеддинги без модели "
        "и без сети. Реализует POST /api/embed, который использует ocr_service."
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
    return {"status": "ok", "service": "Ollama Mock"}
