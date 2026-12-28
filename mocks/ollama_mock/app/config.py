"""Конфигурация мока Ollama.

Все значения читаются из окружения. Секретов у мока нет: он не ходит наружу
и не проверяет токены.
"""

from __future__ import annotations

from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Настройки мока Ollama."""

    app_host: str = Field(default="0.0.0.0", description="Хост FastAPI-сервера")
    app_port: int = Field(default=11435, description="Порт FastAPI-сервера")
    log_level: str = Field(default="INFO", description="Уровень логирования")
    fixtures_dir: Path = Field(
        default=Path("/fixtures"),
        description="Каталог с JSON-фикстурами (генерирует tools/gen_demo_data.py)",
    )

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )


settings = Settings()
