"""
Sync Service — точка входа FastAPI.

Запуск:
    uvicorn main:app --host 0.0.0.0 --port 9012

Что делает сервис: раз в сутки (``SYNC_SCHEDULE_TIME``) обходит приложения
ELMA365 из контракта, сверяет полученные ``__id`` с журналом
``document_index_journal`` и ставит недостающие документы в очередь ``task``.
Вектор он не пишет и n8n не вызывает — маршрутизация за ``worker_service``.

Endpoints:
    GET  /                    — healthcheck
    GET  /api/v1/sync/status  — состояние фонового цикла (JWT)
    POST /api/v1/sync/run     — ручной запуск сверки (JWT)
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.core.config import Settings, settings as app_settings
from app.core.container import Container, build_container, describe_settings
from app.core.logging import configure_logging, get_logger
from app.presentation.api.deps import CONTAINER_STATE_KEY, SETTINGS_STATE_KEY
from app.presentation.api.routes import sync_routes

logger = get_logger(__name__)


def _resolve_settings(app: FastAPI) -> Settings:
    """Возвращает настройки приложения.

    Тесты кладут свои настройки в ``app.state``: так подменяется конфигурация
    без правки модульных глобалей.
    """
    return getattr(app.state, SETTINGS_STATE_KEY, None) or app_settings


def _create_container(app: FastAPI, config: Settings) -> Container:
    """Собирает контейнер зависимостей и публикует его в ``app.state``."""
    container = build_container(config)
    setattr(app.state, CONTAINER_STATE_KEY, container)
    return container


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Собирает зависимости, запускает фон и корректно освобождает ресурсы."""
    config = _resolve_settings(app)
    configure_logging(
        config.log_level,
        secrets=(config.elma_token, config.jwt_secret, config.postgres_password),
    )

    try:
        config.validate_security()
    except ValueError as error:
        # Fail-closed: сервис не стартует с пустым/слабым JWT-секретом или
        # недопустимым алгоритмом. Текст ошибки секрета не содержит.
        logger.error("sync_invalid_security_config", error=str(error))
        raise RuntimeError(f"Небезопасная конфигурация JWT: {error}") from error

    logger.info("sync_service_starting", **describe_settings(config))
    if not config.elma_is_configured:
        # Без токена каждый цикл получал бы 401: сообщаем сразу и явно.
        logger.warning(
            "sync_elma_not_configured",
            hint="задай ELMA_BASE_URL и ELMA_TOKEN; циклы будут падать с ошибкой",
        )

    container = _create_container(app, config)
    await container.runner.start()
    try:
        yield
    finally:
        logger.info("sync_service_shutting_down")
        await container.shutdown()
        setattr(app.state, CONTAINER_STATE_KEY, None)


def create_app(config: Settings | None = None) -> FastAPI:
    """Создаёт FastAPI-приложение.

    Args:
        config: Настройки; если не заданы, берутся из окружения.
    """
    application = FastAPI(
        title="Sync Service",
        version="1.0.0",
        description=(
            "Полная сверка документов ELMA365 с журналом индексации; "
            "наполняет очередь task для worker_service"
        ),
        lifespan=lifespan,
        docs_url="/docs",
        redoc_url="/redoc",
        openapi_url="/openapi.json",
    )
    if config is not None:
        setattr(application.state, SETTINGS_STATE_KEY, config)

    application.include_router(sync_routes.router)

    @application.get("/", tags=["Health"], summary="Healthcheck")
    async def health_check() -> dict[str, str]:
        """Healthcheck для Docker и балансировщика."""
        return {"status": "ok", "service": "Sync Service"}

    return application


#: Логирование настраивается до сборки контейнера, чтобы записи о старте
#: были структурными и без секретов.
logging.getLogger("uvicorn.access").setLevel(logging.WARNING)

app = create_app()


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "main:app",
        host=app_settings.app_host,
        port=app_settings.app_port,
    )
