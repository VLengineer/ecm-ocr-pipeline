"""Конфигурация мока ELMA365.

Мок принимает любой Bearer-токен: настоящих секретов в демо нет, а сервисы
всё равно шлют ``Authorization: Bearer <ELMA_TOKEN>``.
"""

from __future__ import annotations

from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Настройки мока ELMA365."""

    app_host: str = Field(default="0.0.0.0", description="Хост FastAPI-сервера")
    app_port: int = Field(default=8080, description="Порт FastAPI-сервера")
    log_level: str = Field(default="INFO", description="Уровень логирования")
    fixtures_dir: Path = Field(
        default=Path("/fixtures"),
        description="Каталог с JSON-фикстурами (генерирует tools/gen_demo_data.py)",
    )
    data_dir: Path = Field(
        default=Path("/demo-data"),
        description="Каталог сгенерированных документов (demo/data)",
    )
    public_base_url: str = Field(
        default="http://ecm_mock:8080",
        description=(
            "Внешний адрес мока: из него собираются ссылки на скачивание "
            "документов (поле url и presigned-ссылка)"
        ),
    )
    legacy_incoming_path: str = Field(
        default="/api/documents",
        description="Путь списка входящих для ocr_service (ELMA_LIST_PATH)",
    )
    legacy_outgoing_path: str = Field(
        default="/api/outgoing-documents",
        description="Путь списка исходящих для ocr_service (ELMA_OUTGOING_LIST_PATH)",
    )
    max_page_size: int = Field(
        default=10000,
        ge=1,
        description="Верхняя граница параметра size в запросах списков",
    )

    @property
    def public_base(self) -> str:
        """Базовый адрес без хвостового слэша."""
        return self.public_base_url.rstrip("/")

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )


settings = Settings()
