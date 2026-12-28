"""Конфигурация analytics_service (pydantic-settings).

Все значения читаются из окружения (или ``.env``). Секреты
(``ELMA_TOKEN``, ``ANALYTICS_API_TOKEN``, ``POSTGRES_PASSWORD``,
``ANALYTICS_N8N_WEBHOOK_URL``) не хардкодятся и не логируются.
"""

from __future__ import annotations

from pydantic import ConfigDict, Field
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    """Настройки сервиса еженедельной аналитики."""

    # ── Приложение ──
    app_host: str = Field(default="0.0.0.0", description="Хост FastAPI-сервера")
    app_port: int = Field(default=9013, description="Порт FastAPI-сервера")
    log_level: str = Field(default="INFO", description="Уровень логирования")

    # ── PostgreSQL ──
    postgres_user: str = Field(default="postgres", description="Пользователь PostgreSQL")
    postgres_password: str = Field(default="postgres", description="Пароль PostgreSQL")
    postgres_db: str = Field(default="postgres", description="Имя базы PostgreSQL")
    postgres_host: str = Field(default="postgres", description="Хост PostgreSQL")
    postgres_port: int = Field(default=5432, description="Порт PostgreSQL")

    # ── ELMA365 ──
    elma_base_url: str = Field(
        default="https://elma365.example.com",
        description="Базовый URL ELMA365 (ELMA_BASE_URL)",
    )
    elma_token: str = Field(default="", description="Bearer-токен ELMA365 (секрет)")
    elma_request_timeout_sec: int = Field(
        default=30,
        ge=1,
        description="Таймаут HTTP-вызовов ELMA365, секунды",
    )
    elma_max_retries: int = Field(
        default=3,
        ge=1,
        description="Количество попыток одного запроса к ELMA365",
    )
    elma_retry_base_delay_sec: float = Field(
        default=0.5,
        gt=0,
        description="Базовая задержка экспоненциального backoff, секунды",
    )
    elma_retry_max_delay_sec: float = Field(
        default=8.0,
        gt=0,
        description="Потолок задержки backoff, секунды",
    )

    # ── API аналитики ──
    analytics_api_token: str = Field(
        default="",
        description="Bearer-токен API analytics_service (секрет)",
    )
    common_api_token: str = Field(
        default="",
        description=(
            "Общий бессрочный Bearer-токен (COMMON_API_TOKEN). Принимается "
            "всеми защищёнными маршрутами наравне с ANALYTICS_API_TOKEN; "
            "пусто — не используется"
        ),
    )
    analytics_retention_days: int = Field(
        default=180,
        ge=1,
        description="Retention отчётов и прогонов, дни (ANALYTICS_RETENTION_DAYS)",
    )
    analytics_n8n_webhook_url: str = Field(
        default="",
        description="URL n8n webhook для ручного refresh (секрет)",
    )
    analytics_n8n_timeout_sec: int = Field(
        default=10,
        ge=1,
        description="Таймаут вызова n8n webhook, секунды",
    )

    # ── Отчёт по проектам ELMA365 ──
    project_reports_n8n_webhook_url: str = Field(
        default="",
        description="URL n8n webhook формирования отчёта по проектам (секрет)",
    )

    # ── Отчёт по успешно закрытым сделкам ──
    closed_reports_n8n_webhook_url: str = Field(
        default="",
        description="URL n8n webhook формирования закрытого отчёта (секрет)",
    )
    closed_budget_elma_base_url: str = Field(
        default="",
        description=(
            "ELMA365, откуда скачиваются файлы бюджета (dev: прод-контур). "
            "Пусто — основной ELMA_BASE_URL"
        ),
    )
    closed_budget_elma_token: str = Field(
        default="",
        description="Токен ELMA для файлов бюджета (секрет); пусто — ELMA_TOKEN",
    )
    closed_state_namespace: str = Field(
        default="system_repositories",
        description="Раздел системного приложения состояния отчёта",
    )
    closed_state_app: str = Field(
        default="closed_deals_report",
        description="Код приложения состояния отчёта в системном разделе",
    )
    closed_state_external_id: str = Field(
        default="closed_deals_report_state",
        description="__externalId единственного элемента состояния",
    )

    @property
    def database_url(self) -> str:
        """DSN PostgreSQL для asyncpg через SQLAlchemy."""
        return (
            f"postgresql+asyncpg://{self.postgres_user}:{self.postgres_password}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )

    @property
    def elma_base_url_normalized(self) -> str:
        """Базовый URL без хвостового слэша."""
        return self.elma_base_url.rstrip("/")

    @property
    def elma_api_base(self) -> str:
        """База ``/pub/v1`` (добавляется, если её нет в ELMA_BASE_URL)."""
        base = self.elma_base_url_normalized
        if base.endswith("/pub/v1"):
            return base
        return f"{base}/pub/v1"

    @property
    def elma_is_configured(self) -> bool:
        """Заполнены ли адрес и токен ELMA365."""
        return bool(self.elma_base_url.strip()) and bool(self.elma_token.strip())

    @property
    def n8n_is_configured(self) -> bool:
        """Задан ли URL webhook n8n."""
        return bool(self.analytics_n8n_webhook_url.strip())

    @property
    def closed_n8n_is_configured(self) -> bool:
        """Задан ли URL webhook формирования закрытого отчёта."""
        return bool(self.closed_reports_n8n_webhook_url.strip())

    @property
    def project_n8n_is_configured(self) -> bool:
        """Задан ли URL webhook формирования отчёта по проектам."""
        return bool(self.project_reports_n8n_webhook_url.strip())

    @property
    def budget_elma_base_url(self) -> str:
        """Базовый URL ELMA для файлов бюджета (свой или основной)."""
        return (self.closed_budget_elma_base_url or self.elma_base_url).rstrip("/")

    @property
    def budget_elma_api_base(self) -> str:
        """``/pub/v1`` для загрузки файлов бюджета."""
        base = self.budget_elma_base_url
        if base.endswith("/pub/v1"):
            return base
        return f"{base}/pub/v1"

    @property
    def budget_elma_token(self) -> str:
        """Токен ELMA для файлов бюджета (свой или основной)."""
        return (self.closed_budget_elma_token or self.elma_token).strip()

    model_config = ConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )


settings = Settings()
