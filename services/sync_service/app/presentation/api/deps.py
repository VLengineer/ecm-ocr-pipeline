"""
DI-зависимости HTTP-слоя sync_service.

Контейнер создаётся в lifespan и кладётся в ``app.state``; отсюда он достаётся
как зависимость FastAPI. Ручной эндпоинт получает те же объекты, что работают
в фоне, а тесты подменяют контейнер и настройки через ``app.state`` /
``app.dependency_overrides`` — без правки модульных глобалей.
"""

from __future__ import annotations

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.application.services.sync_runner import SyncRunner
from app.core.config import Settings, settings as default_settings
from app.core.container import Container
from app.core.security import verify_common_token, verify_token

#: Схема авторизации для Swagger UI.
http_bearer = HTTPBearer()

#: Ключи ``app.state``, где лежат контейнер и настройки.
CONTAINER_STATE_KEY = "sync_container"
SETTINGS_STATE_KEY = "sync_settings"


def get_container(request: Request) -> Container:
    """Возвращает контейнер приложения.

    Raises:
        HTTPException: 503, если контейнер не собран (приложение не стартовало).
    """
    container = getattr(request.app.state, CONTAINER_STATE_KEY, None)
    if container is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Sync container is not initialized",
        )
    return container


def get_runner(container: Container = Depends(get_container)) -> SyncRunner:
    """Возвращает раннер фонового цикла."""
    return container.runner


def get_settings(request: Request) -> Settings:
    """Возвращает настройки приложения (из ``app.state`` либо из окружения)."""
    return getattr(request.app.state, SETTINGS_STATE_KEY, None) or default_settings


async def get_current_user(
    credentials: HTTPAuthorizationCredentials = Depends(http_bearer),
    current_settings: Settings = Depends(get_settings),
) -> dict:
    """Проверяет Bearer-токен и возвращает payload.

    Контракт тот же, что в ``ocr_service``: ``Authorization: Bearer <token>``.
    Принимаются общий статический ``COMMON_API_TOKEN`` (бессрочный) и JWT
    (в том числе бессрочный при ``ACCESS_TOKEN_EXPIRE_MINUTES=0``).

    Raises:
        HTTPException: 401 при невалидном или просроченном токене.
    """
    if verify_common_token(current_settings, credentials.credentials):
        return {"sub": "common-api-token"}
    payload = verify_token(current_settings, credentials.credentials)
    if payload is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return payload
