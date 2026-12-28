"""
Конфигурация worker_service.
Значения читаются из переменных окружения (или .env файла).
Без JWT — воркер является внутренним сервисом.
"""

from pydantic_settings import BaseSettings
from pydantic import Field, ConfigDict


class Settings(BaseSettings):
    """Конфигурация воркера."""

    # ──────────────────────────────────────────────
    # Приложение
    # ──────────────────────────────────────────────
    app_host: str = Field(default="0.0.0.0", description="Хост FastAPI-сервера")
    app_port: int = Field(default=8001, description="Порт FastAPI-сервера")
    log_level: str = Field(default="INFO", description="Уровень логирования")

    # ──────────────────────────────────────────────
    # База данных (PostgreSQL)
    # ──────────────────────────────────────────────
    postgres_user: str = Field(default="postgres", description="Пользователь PostgreSQL")
    postgres_password: str = Field(default="postgres", description="Пароль PostgreSQL")
    postgres_db: str = Field(default="ocr_db", description="Имя базы данных PostgreSQL")
    postgres_host: str = Field(default="postgres", description="Хост PostgreSQL")
    postgres_port: int = Field(default=5432, description="Порт PostgreSQL")

    @property
    def database_url(self) -> str:
        """Строка подключения к PostgreSQL для asyncpg через SQLAlchemy."""
        return (
            f"postgresql+asyncpg://{self.postgres_user}:{self.postgres_password}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )

    # ──────────────────────────────────────────────
    # n8n вебхуки
    # ──────────────────────────────────────────────
    n8n_base_url: str = Field(
        default="http://localhost:5678",
        description="Базовый URL n8n",
    )
    n8n_ocr_webhook_path: str = Field(
        default="/webhook/ocr",
        description="Путь вебхука для OCR-запросов",
    )
    n8n_create_doc_webhook_path: str = Field(
        default="/webhook/create_document",
        description="Путь вебхука для создания документа",
    )
    n8n_fill_rag_incoming_correspondence_webhook_path: str = Field(
        default="/webhook/fill_rag_incoming_correspondence",
        description="Путь вебхука для fill_rag_incoming_correspondence задач",
    )
    n8n_fill_rag_outgoing_correspondence_webhook_path: str = Field(
        default="/webhook/fill_rag_outgoing_correspondence",
        description="Путь вебхука для fill_rag_outgoing_correspondence задач",
    )
    n8n_fill_rag_incoming_contract_webhook_path: str = Field(
        default="/webhook/fill_rag_incoming_contract",
        description="Путь вебхука для fill_rag_incoming_contract задач",
    )
    n8n_fill_rag_outgoing_contract_webhook_path: str = Field(
        default="/webhook/fill_rag_outgoing_contract",
        description="Путь вебхука для fill_rag_outgoing_contract задач",
    )
    n8n_fill_rag_generic_document_webhook_path: str = Field(
        default="/webhook/fill_rag_generic_document",
        description="Путь вебхука для fill_rag_generic_document задач",
    )
    n8n_request_timeout_sec: int = Field(
        default=120,
        description="Таймаут HTTP-запросов к n8n (секунды)",
    )
    n8n_token: str = Field(
        default="",
        description="Bearer-токен для авторизации webhook-запросов к n8n",
    )

    @property
    def n8n_ocr_webhook_url(self) -> str:
        return f"{self.n8n_base_url.rstrip('/')}{self.n8n_ocr_webhook_path}"

    @property
    def n8n_create_doc_webhook_url(self) -> str:
        return f"{self.n8n_base_url.rstrip('/')}{self.n8n_create_doc_webhook_path}"

    @property
    def n8n_fill_rag_incoming_correspondence_webhook_url(self) -> str:
        return f"{self.n8n_base_url.rstrip('/')}{self.n8n_fill_rag_incoming_correspondence_webhook_path}"

    @property
    def n8n_fill_rag_outgoing_correspondence_webhook_url(self) -> str:
        return f"{self.n8n_base_url.rstrip('/')}{self.n8n_fill_rag_outgoing_correspondence_webhook_path}"

    @property
    def n8n_fill_rag_incoming_contract_webhook_url(self) -> str:
        return f"{self.n8n_base_url.rstrip('/')}{self.n8n_fill_rag_incoming_contract_webhook_path}"

    @property
    def n8n_fill_rag_outgoing_contract_webhook_url(self) -> str:
        return f"{self.n8n_base_url.rstrip('/')}{self.n8n_fill_rag_outgoing_contract_webhook_path}"

    @property
    def n8n_fill_rag_generic_document_webhook_url(self) -> str:
        return f"{self.n8n_base_url.rstrip('/')}{self.n8n_fill_rag_generic_document_webhook_path}"

    # ──────────────────────────────────────────────
    # Воркер
    # ──────────────────────────────────────────────
    worker_poll_interval_sec: int = Field(
        default=5,
        description="Интервал опроса БД в секундах",
    )
    worker_max_retries: int = Field(
        default=3,
        description="Максимальное количество retry для задачи",
    )
    worker_secondary_retry_interval_sec: int = Field(
        default=300,
        description=(
            "Интервал (секунды) между вторичными повторными попытками. "
            "После исчерпания первичных retries задача переходит в error "
            "с next_retry_at = NOW() + этот интервал."
        ),
    )
    worker_max_secondary_retries: int = Field(
        default=3,
        description=(
            "Максимальное количество вторичных retry-циклов. "
            "Общее максимальное количество попыток = "
            "worker_max_retries * (1 + worker_max_secondary_retries)."
        ),
    )
    worker_stale_processing_timeout_sec: int = Field(
        default=14400,
        description=(
            "Сколько секунд задача может находиться в processing, прежде чем "
            "воркер сочтит её брошенной и запустит повтор. Callback /complete "
            "по такой задаче уже не придёт (n8n упал или процесс снят), а сама "
            "задача в processing блокирует всю очередь. "
            "Порог обязан быть заметно больше реального времени обработки: "
            "иначе воркер начнёт дублировать ещё живую работу и параллельно "
            "векторизовать один документ. На проде встречались документы, "
            "обработка которых шла часами (до ~3.5 ч у контракта, а с учётом "
            "очереди n8n — больше), поэтому прежние 900 с (15 мин) "
            "переотправляли живую задачу каждые 15 минут. "
            "14400 с (4 ч) — безопасный запас для последовательной ночной "
            "загрузки; более долгую зависшую задачу разберёт оператор."
        ),
    )

    model_config = ConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )


settings = Settings()
