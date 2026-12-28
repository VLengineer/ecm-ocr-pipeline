"""
Analytics Service — точка входа FastAPI.

Запуск:
    uvicorn main:app --host 0.0.0.0 --port 9013

Сервис еженедельной AI-аналитики CRM: готовит пакеты фактов по сделкам
(``_clients/_leads``), принимает summary от LLM, собирает итоговый отчёт
и отдаёт его дашборду ELMA. См. services/docs/ANALYTICS_CONTRACT.md.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.core.config import Settings, settings as app_settings
from app.core.container import Container, build_container, describe_settings
from app.core.logging import configure_logging, get_logger
from app.domain.errors import (
    AnalyticsError,
    ConfigurationError,
    ConflictError,
    ExternalServiceError,
    NotFoundError,
    ValidationError,
)
from app.presentation.api.deps import CONTAINER_STATE_KEY, SETTINGS_STATE_KEY
from app.presentation.api.routes import (
    analytics_routes,
    closed_report_routes,
    project_report_routes,
)

logger = get_logger(__name__)


def _resolve_settings(app: FastAPI) -> Settings:
    """Настройки приложения (тесты кладут свои в ``app.state``)."""
    return getattr(app.state, SETTINGS_STATE_KEY, None) or app_settings


def _create_container(app: FastAPI, config: Settings) -> Container:
    """Собирает контейнер и публикует его в ``app.state``."""
    container = build_container(config)
    setattr(app.state, CONTAINER_STATE_KEY, container)
    return container


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Собирает зависимости и корректно освобождает ресурсы."""
    config = _resolve_settings(app)
    configure_logging(
        config.log_level,
        secrets=(
            config.elma_token,
            config.closed_budget_elma_token,
            config.analytics_api_token,
            config.common_api_token,
            config.postgres_password,
            config.analytics_n8n_webhook_url,
            config.closed_reports_n8n_webhook_url,
            config.project_reports_n8n_webhook_url,
        ),
    )

    logger.info("analytics_service_starting", **describe_settings(config))
    if not config.elma_is_configured:
        logger.warning(
            "analytics_elma_not_configured",
            hint="задай ELMA_BASE_URL и ELMA_TOKEN; POST /runs будет падать",
        )
    if not config.analytics_api_token:
        logger.warning(
            "analytics_api_token_not_configured",
            hint="ANALYTICS_API_TOKEN пуст — все эндпоинты будут отвечать 401",
        )
    if not config.common_api_token:
        logger.warning(
            "analytics_common_api_token_not_configured",
            hint="COMMON_API_TOKEN пуст — общий токен для ELMA не принимается",
        )

    container = _create_container(app, config)
    try:
        yield
    finally:
        logger.info("analytics_service_shutting_down")
        await container.shutdown()
        setattr(app.state, CONTAINER_STATE_KEY, None)


def _register_error_handlers(application: FastAPI) -> None:
    """Отображение доменных ошибок в HTTP-коды в одном месте."""

    @application.exception_handler(ValidationError)
    async def _validation(_request: Request, error: ValidationError) -> JSONResponse:
        return JSONResponse(status_code=400, content={"detail": str(error)})

    @application.exception_handler(NotFoundError)
    async def _not_found(_request: Request, error: NotFoundError) -> JSONResponse:
        return JSONResponse(status_code=404, content={"detail": str(error)})

    @application.exception_handler(ConflictError)
    async def _conflict(_request: Request, error: ConflictError) -> JSONResponse:
        return JSONResponse(status_code=409, content={"detail": str(error)})

    @application.exception_handler(ConfigurationError)
    async def _config(_request: Request, error: ConfigurationError) -> JSONResponse:
        return JSONResponse(status_code=503, content={"detail": str(error)})

    @application.exception_handler(ExternalServiceError)
    async def _external(
        _request: Request,
        error: ExternalServiceError,
    ) -> JSONResponse:
        # Текст внешней ошибки может содержать тело ответа/URL/детали
        # исключения — в ответ клиенту отдаём только безопасный текст.
        logger.error(
            "external_service_error",
            error_type=type(error).__name__,
        )
        return JSONResponse(
            status_code=500,
            content={"detail": "external service is unavailable"},
        )

    @application.exception_handler(AnalyticsError)
    async def _domain(_request: Request, error: AnalyticsError) -> JSONResponse:
        # Внутренние ошибки (БД и т.п.) не раскрываем в HTTP-ответе.
        logger.error(
            "analytics_internal_error",
            error_type=type(error).__name__,
        )
        return JSONResponse(
            status_code=500,
            content={"detail": "internal server error"},
        )


def create_app(config: Settings | None = None) -> FastAPI:
    """Создаёт FastAPI-приложение.

    Args:
        config: Настройки; если не заданы, берутся из окружения.
    """
    application = FastAPI(
        title="Analytics Service",
        version="1.0.0",
        description=(
            "Еженедельная AI-аналитика CRM ELMA365: пакеты фактов по сделкам, "
            "summary от LLM, итоговый отчёт и статистика"
        ),
        lifespan=lifespan,
        docs_url="/docs",
        redoc_url="/redoc",
        openapi_url="/openapi.json",
    )
    if config is not None:
        setattr(application.state, SETTINGS_STATE_KEY, config)

    _register_error_handlers(application)
    application.include_router(analytics_routes.router)
    application.include_router(closed_report_routes.router)
    application.include_router(project_report_routes.router)

    @application.get("/", tags=["Health"], summary="Healthcheck")
    async def health_check() -> dict[str, str]:
        """Healthcheck для Docker и балансировщика (без авторизации)."""
        return {"status": "ok", "service": "Analytics Service"}

    return application


logging.getLogger("uvicorn.access").setLevel(logging.WARNING)

app = create_app()


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "main:app",
        host=app_settings.app_host,
        port=app_settings.app_port,
    )
