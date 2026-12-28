"""
FastAPI dependency injection for OCR service.

Presentation layer: DI контейнер для инъекции зависимостей.
"""

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import verify_common_token, verify_token
from app.core.document_type_registry import DocumentTypeRegistry
from app.infrastructure.persistence.database import get_session
from app.infrastructure.persistence.repositories.task_repository import TaskRepository
from app.infrastructure.persistence.repositories.document_vector_repository import DocumentVectorRepository
from app.infrastructure.external.n8n_client import N8nClient
from app.infrastructure.external.elma_client import ElmaClient
from app.infrastructure.converters.document_converter import DocumentConverter
from app.infrastructure.converters.embedding_client import EmbeddingClient
from app.infrastructure.converters.chunking_service import ChunkingService

# Use Cases
from app.application.use_cases.load_from_elma_use_case import LoadFromElmaUseCase

# HTTPBearer схема для Swagger UI
http_bearer = HTTPBearer()


async def get_current_user(
    credentials: HTTPAuthorizationCredentials = Depends(http_bearer),
) -> dict:
    """
    Проверяет Bearer-токен и возвращает payload.

    Принимаются два вида токенов:
    * общий статический ``COMMON_API_TOKEN`` (бессрочный, для ELMA);
    * JWT, подписанный ``JWT_SECRET`` (в том числе бессрочный, если
      ``ACCESS_TOKEN_EXPIRE_MINUTES=0``).

    Используется как зависимость для защищённых эндпоинтов.
    """
    if verify_common_token(credentials.credentials):
        return {"sub": "common-api-token"}
    payload = verify_token(credentials.credentials)
    if payload is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return payload


# ──────────────────────────────────────────────
# Repository dependencies
# ──────────────────────────────────────────────

async def get_task_repository(
    session: AsyncSession = Depends(get_session),
) -> TaskRepository:
    """Создаёт репозиторий задач с активной сессией БД."""
    return TaskRepository(session)


async def get_document_vector_repository(
    session: AsyncSession = Depends(get_session),
) -> DocumentVectorRepository:
    """Создаёт репозиторий векторов документов."""
    return DocumentVectorRepository(session)


# ──────────────────────────────────────────────
# Infrastructure client dependencies
# ──────────────────────────────────────────────

async def get_n8n_client() -> N8nClient:
    """Создаёт HTTP-клиент для n8n webhook'ов.

    Yield позволяет корректно закрыть HTTP-клиент после запроса.
    """
    client = N8nClient()
    try:
        yield client
    finally:
        await client.close()


async def get_elma_client() -> ElmaClient:
    """Создаёт HTTP-клиент для ELMA365 API."""
    return ElmaClient()


async def get_document_converter() -> DocumentConverter:
    """Создаёт конвертер документов."""
    return DocumentConverter()


async def get_embedding_client() -> EmbeddingClient:
    """Создаёт HTTP-клиент для получения эмбеддингов через Ollama.

    Yield позволяет корректно закрыть HTTP-клиент после запроса.
    """
    client = EmbeddingClient()
    try:
        yield client
    finally:
        await client.close()


async def get_chunking_service() -> ChunkingService:
    """Создаёт сервис разбивки текста на чанки."""
    return ChunkingService()


def get_document_type_registry() -> DocumentTypeRegistry:
    """Создаёт реестр допустимых типов документов."""
    return DocumentTypeRegistry()


# ──────────────────────────────────────────────
# Use Case dependencies
# ──────────────────────────────────────────────

async def get_load_from_elma_use_case(
    elma_client: ElmaClient = Depends(get_elma_client),
    task_repository: TaskRepository = Depends(get_task_repository),
) -> LoadFromElmaUseCase:
    """Создаёт Use Case для загрузки документов из ELMA365."""
    return LoadFromElmaUseCase(elma_client, task_repository)
