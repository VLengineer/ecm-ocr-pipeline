"""Конфигурация мока n8n.

Реальные секреты не нужны: мок принимает любой Bearer-токен. Токен
``COMMON_API_TOKEN`` используется только для исходящих callback-вызовов в
сервисы стенда — он должен совпадать с настройкой сервисов.
"""

from __future__ import annotations

from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Настройки мока n8n."""

    app_host: str = Field(default="0.0.0.0", description="Хост FastAPI-сервера")
    app_port: int = Field(default=5678, description="Порт FastAPI-сервера")
    log_level: str = Field(default="INFO", description="Уровень логирования")
    fixtures_dir: Path = Field(
        default=Path("/fixtures"),
        description="Каталог с JSON-фикстурами (генерирует tools/gen_demo_data.py)",
    )
    ocr_service_base_url: str = Field(
        default="http://ocr_service:9010",
        description="Базовый URL ocr_service для callback-вызовов мока",
    )
    common_api_token: str = Field(
        default="",
        description="Bearer-токен для callback-вызовов в ocr_service",
    )
    callbacks_enabled: bool = Field(
        default=True,
        description=(
            "Выполнять ли callback-и в сервисы (векторизация и завершение "
            "задачи). Выключено — мок только отвечает на webhook-и"
        ),
    )
    callback_timeout_sec: float = Field(
        default=30.0,
        gt=0,
        description="Таймаут одного callback-вызова, секунды",
    )
    max_recorded_calls: int = Field(
        default=200,
        ge=1,
        description="Сколько последних вызовов держать в диагностическом журнале",
    )

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )


settings = Settings()
