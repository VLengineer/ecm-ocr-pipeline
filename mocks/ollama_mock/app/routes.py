"""HTTP-маршруты мока Ollama.

Главный маршрут — ``POST /api/embed``: именно его вызывает
``ocr_service/app/infrastructure/converters/embedding_client.py``. Остальные
эндпоинты добавлены для совместимости с клиентами Ollama, чтобы мок можно было
подставить вместо настоящего сервера без правок в сервисах.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Request

from app.embedder import DeterministicEmbedder
from app.schemas import (
    ChatMessage,
    ChatRequest,
    ChatResponse,
    EmbedRequest,
    EmbedResponse,
    GenerateRequest,
    GenerateResponse,
    LegacyEmbeddingsRequest,
    LegacyEmbeddingsResponse,
    ModelInfo,
    TagsResponse,
    VersionResponse,
)

logger = logging.getLogger(__name__)

router = APIRouter()

#: Текст-заглушка для эндпоинтов генерации: они сервисами не используются,
#: но должны отвечать правдоподобно, если кто-то вызовет их вручную.
GENERATED_TEXT = "Демонстрационный ответ мока Ollama: генерация не выполняется."


def _embedder(request: Request) -> DeterministicEmbedder:
    """Возвращает эмбеддер из состояния приложения (создан в lifespan)."""
    return request.app.state.embedder


@router.post("/api/embed", response_model=EmbedResponse, summary="Эмбеддинги текста")
async def embed(payload: EmbedRequest, request: Request) -> EmbedResponse:
    """Возвращает вектора для ``input`` (строка или массив строк)."""
    embedder = _embedder(request)
    texts = [payload.input] if isinstance(payload.input, str) else list(payload.input)
    logger.info(
        "Запрос эмбеддингов: текстов=%d, модель=%s",
        len(texts),
        payload.model or embedder.model,
    )
    return EmbedResponse(
        model=payload.model or embedder.model,
        embeddings=embedder.embed_many(texts),
        prompt_eval_count=sum(len(text) for text in texts),
    )


@router.post(
    "/api/embeddings",
    response_model=LegacyEmbeddingsResponse,
    summary="Эмбеддинг одной строки (устаревший маршрут Ollama)",
)
async def legacy_embeddings(
    payload: LegacyEmbeddingsRequest,
    request: Request,
) -> LegacyEmbeddingsResponse:
    """Совместимость со старым ``/api/embeddings`` (один ``prompt``)."""
    return LegacyEmbeddingsResponse(embedding=_embedder(request).embed(payload.prompt))


@router.get("/api/tags", response_model=TagsResponse, summary="Список моделей")
async def tags(request: Request) -> TagsResponse:
    """Отдаёт единственную «загруженную» модель."""
    embedder = _embedder(request)
    return TagsResponse(
        models=[
            ModelInfo(name=embedder.model, model=embedder.model, size=0, digest="demo"),
        ],
    )


@router.get("/api/version", response_model=VersionResponse, summary="Версия Ollama")
async def version() -> VersionResponse:
    """Версия мока (не настоящая версия Ollama)."""
    return VersionResponse()


@router.get("/api/ps", summary="Запущенные модели")
async def running_models() -> dict[str, list[object]]:
    """Пустой список запущенных моделей: мок не держит весов."""
    return {"models": []}


@router.post("/api/generate", response_model=GenerateResponse, summary="Генерация текста")
async def generate(payload: GenerateRequest, request: Request) -> GenerateResponse:
    """Заглушка генерации: сервисы стенда её не вызывают."""
    return GenerateResponse(
        model=payload.model or _embedder(request).model,
        response=GENERATED_TEXT,
    )


@router.post("/api/chat", response_model=ChatResponse, summary="Чат-генерация")
async def chat(payload: ChatRequest, request: Request) -> ChatResponse:
    """Заглушка чата: сервисы стенда её не вызывают."""
    return ChatResponse(
        model=payload.model or _embedder(request).model,
        message=ChatMessage(role="assistant", content=GENERATED_TEXT),
    )
