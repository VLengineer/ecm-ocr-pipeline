"""
OCR Service — точка входа FastAPI.

Запуск:
    uvicorn main:app --host 0.0.0.0 --port 8000

Swagger UI:
    http://localhost:8000/docs
    Кнопка "Authorize" → ввести Bearer <token>
"""

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.core.config import Settings, settings
from app.infrastructure.persistence.database import init_db, close_db
from app.presentation.api.routes import auth_routes, document_routes, task_routes, direct_ocr_routes, recognition_routes, vector_routes, convert_routes, incoming_routes, outgoing_routes
from app.presentation.api.middleware.request_logger import RequestLoggingMiddleware
from app.presentation.api.middleware.memory_monitor import MemoryMonitorMiddleware

logger = logging.getLogger(__name__)

#: Методы и заголовки, разрешённые CORS. Список фиксированный и узкий:
#: wildcard не допускается.
CORS_ALLOW_METHODS: list[str] = ["GET", "POST", "DELETE", "OPTIONS"]
CORS_ALLOW_HEADERS: list[str] = ["Authorization", "Content-Type"]


def _validate_security_settings(config: Settings) -> None:
    """Проверяет JWT-настройки перед стартом приложения.

    Вызывается из ``lifespan``, а не на уровне модуля: тесты, которые
    импортируют ``app`` без запуска lifespan, должны работать без секрета.
    В сообщении об ошибке нет значения секрета.
    """
    try:
        config.validate_security()
    except ValueError as error:
        raise RuntimeError(
            f"Небезопасная конфигурация JWT: {error}"
        ) from error


def _add_cors_middleware(app: FastAPI, config: Settings) -> None:
    """Подключает CORS только для явно разрешённых origin.

    Пустой список — middleware не добавляется вовсе. ``allow_credentials``
    выключен: сервис использует Bearer-токен в заголовке, а не cookie.
    """
    raw_origins = list(config.cors_allow_origins)
    # Wildcard несовместим с безопасным CORS и allow_credentials: если он
    # всё же оказался в списке (например, подменён в обход парсера env),
    # отказываемся стартовать, а не расширяем доступ молча.
    if "*" in raw_origins:
        raise RuntimeError("CORS_ALLOW_ORIGINS не может содержать '*'")

    origins = [origin.strip() for origin in raw_origins if origin and origin.strip()]
    if not origins:
        logger.info("CORS middleware не подключён: CORS_ALLOW_ORIGINS пуст")
        return

    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials=False,
        allow_methods=CORS_ALLOW_METHODS,
        allow_headers=CORS_ALLOW_HEADERS,
    )
    logger.info("CORS middleware подключён: origins=%s", origins)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Управление жизненным циклом: инициализация БД при старте, закрытие при остановке."""
    logging.basicConfig(
        level=getattr(logging, settings.log_level.upper(), logging.INFO),
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    )
    # HTTP-клиенты (httpx/httpcore) на INFO логируют полный URL запроса,
    # включая query-параметры. Это может светить токены/подписи в логах,
    # поэтому оставляем только предупреждения и ошибки.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    logger.info("Starting OCR Service...")

    # Fail-closed: сервис не стартует с пустым/слабым JWT-секретом или
    # недопустимым алгоритмом.
    _validate_security_settings(settings)

    # Логируем настройки Ollama для диагностики
    logger.info("Ollama settings:")
    logger.info("  ollama_host: %s", settings.ollama_host)
    logger.info("  ollama_port: %s", settings.ollama_port)
    logger.info("  ollama_embedding_model: %s", settings.ollama_embedding_model)

    await init_db()
    logger.info("Database initialized")
    yield
    logger.info("Shutting down OCR Service...")
    await close_db()


app = FastAPI(
    title="OCR Service API",
    version="1.0.0",
    description="Сервис OCR-обработки документов с JWT-авторизацией",
    lifespan=lifespan,
    # Swagger UI настройки
    docs_url="/docs",
    redoc_url="/redoc",
    openapi_url="/openapi.json",
)

# CORS middleware: только явно разрешённые origin (пусто — не подключается)
_add_cors_middleware(app, settings)

# Request logging middleware
app.add_middleware(RequestLoggingMiddleware)

# Memory monitoring middleware
app.add_middleware(MemoryMonitorMiddleware)

# Подключаем роутеры
app.include_router(auth_routes.router)
app.include_router(document_routes.router)
app.include_router(task_routes.router)
app.include_router(direct_ocr_routes.router)
app.include_router(recognition_routes.router)
app.include_router(vector_routes.router)
app.include_router(convert_routes.router)
app.include_router(incoming_routes.router)
app.include_router(outgoing_routes.router)


@app.get("/", tags=["Health"])
async def health_check():
    """Health check endpoint."""
    return {"status": "ok", "service": "OCR Service"}
