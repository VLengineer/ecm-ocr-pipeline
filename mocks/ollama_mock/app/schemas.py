"""Схемы запросов и ответов Ollama, нужные сервисам стенда.

Описаны только те поля, которые читают клиенты, плюс служебные поля ответа
Ollama (``total_duration`` и т.п.) — они фиксированы, чтобы ответы мока были
воспроизводимы.
"""

from __future__ import annotations

from pydantic import BaseModel, Field

#: Фиксированные длительности в наносекундах: у мока нет реальных замеров, но
#: клиенты Ollama привыкли видеть эти поля. Постоянные значения сохраняют
#: воспроизводимость ответов.
FIXED_TOTAL_DURATION_NS = 1_000_000
FIXED_LOAD_DURATION_NS = 500_000


class EmbedRequest(BaseModel):
    """Тело ``POST /api/embed``: ``input`` — строка или массив строк."""

    model: str = Field(default="", description="Имя модели")
    input: list[str] | str = Field(description="Текст или список текстов")


class EmbedResponse(BaseModel):
    """Ответ ``POST /api/embed``."""

    model: str
    embeddings: list[list[float]]
    total_duration: int = FIXED_TOTAL_DURATION_NS
    load_duration: int = FIXED_LOAD_DURATION_NS
    prompt_eval_count: int


class LegacyEmbeddingsRequest(BaseModel):
    """Тело устаревшего ``POST /api/embeddings``: один ``prompt``."""

    model: str = Field(default="", description="Имя модели")
    prompt: str = Field(description="Текст")


class LegacyEmbeddingsResponse(BaseModel):
    """Ответ ``POST /api/embeddings``."""

    embedding: list[float]


class ModelInfo(BaseModel):
    """Элемент ответа ``GET /api/tags``."""

    name: str
    model: str
    size: int = 0
    digest: str = ""
    modified_at: str = "2026-01-01T00:00:00Z"


class TagsResponse(BaseModel):
    """Ответ ``GET /api/tags``."""

    models: list[ModelInfo]


class VersionResponse(BaseModel):
    """Ответ ``GET /api/version``."""

    version: str = "0.0.0-demo-mock"


class GenerateRequest(BaseModel):
    """Тело ``POST /api/generate`` (совместимость; сервисами не используется)."""

    model: str = Field(default="", description="Имя модели")
    prompt: str = Field(default="", description="Запрос")
    stream: bool = Field(default=False, description="Потоковый режим игнорируется")


class GenerateResponse(BaseModel):
    """Ответ ``POST /api/generate``."""

    model: str
    response: str
    done: bool = True
    done_reason: str = "stop"


class ChatMessage(BaseModel):
    """Сообщение чата."""

    role: str = Field(default="user", description="Роль")
    content: str = Field(default="", description="Текст")


class ChatRequest(BaseModel):
    """Тело ``POST /api/chat`` (совместимость)."""

    model: str = Field(default="", description="Имя модели")
    messages: list[ChatMessage] = Field(default_factory=list)
    stream: bool = Field(default=False, description="Потоковый режим игнорируется")


class ChatResponse(BaseModel):
    """Ответ ``POST /api/chat``."""

    model: str
    message: ChatMessage
    done: bool = True
