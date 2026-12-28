"""Конфигурация OCR-сервиса.

Значения читаются из переменных окружения (или ``.env``). Секреты
(``JWT_SECRET``, ``ELMA_TOKEN``, ``OCR_AUTH_PASSWORD``) в коде не
хардкодятся; проверка безопасности JWT выполняется методом
``validate_security()`` при старте приложения и при работе с токенами.
"""

from __future__ import annotations

import json
from typing import Annotated, Any

from pydantic import ConfigDict, Field, field_validator
from pydantic_settings import BaseSettings, NoDecode

#: Алгоритмы подписи JWT, которые разрешено использовать сервису.
#: ``none`` и асимметричные алгоритмы исключены: сервис работает только
#: с общим симметричным секретом.
ALLOWED_JWT_ALGORITHMS: frozenset[str] = frozenset({"HS256", "HS384", "HS512"})

#: Минимальная длина JWT-секрета в символах.
MIN_JWT_SECRET_LENGTH = 32

#: Минимальная длина общего статического токена в символах.
MIN_COMMON_API_TOKEN_LENGTH = 32

#: Известные слабые значения секрета (примеры из документации и заготовок).
#: Сравнение регистронезависимое, по значению без пробелов по краям.
WEAK_JWT_SECRETS: frozenset[str] = frozenset(
    {
        "change-me-in-production",
        "your-secret-key-change-in-production",
        "your-secret-key",
        "change-me",
        "changeme",
        "secret",
        "token",
        "jwt-secret",
        "jwt_secret",
        "dev-secret",
    },
)


def _normalize_list_items(items: list[str]) -> list[str]:
    """Убирает пустые элементы и wildcard ``*``, сохраняя порядок."""
    result: list[str] = []
    seen: set[str] = set()
    for item in items:
        normalized = item.strip()
        if not normalized or normalized == "*":
            continue
        if normalized not in seen:
            seen.add(normalized)
            result.append(normalized)
    return result


def _parse_list_setting(value: Any) -> list[str]:
    """Разбирает список из JSON-массива или строки через запятую.

    Поддерживаются оба формата, чтобы переменные окружения было удобно
    задавать как ``a,b`` и как ``["a", "b"]``. Wildcard ``*`` отбрасывается:
    ни CORS-origins, ни allowlist хостов скачивания не должны быть
    «разрешить всё».
    """
    if value is None:
        return []
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return []
        if raw.startswith("["):
            try:
                decoded = json.loads(raw)
            except json.JSONDecodeError:
                decoded = None
            if isinstance(decoded, list):
                return _normalize_list_items([str(item) for item in decoded])
        return _normalize_list_items(raw.split(","))
    if isinstance(value, (list, tuple, set, frozenset)):
        return _normalize_list_items([str(item) for item in value])
    raise ValueError("Ожидается список строк или строка через запятую")


class Settings(BaseSettings):
    """
    Конфигурация приложения.
    Значения читаются из переменных окружения (или .env файла).
    """

    # ──────────────────────────────────────────────
    # Приложение
    # ──────────────────────────────────────────────
    app_host: str = Field(default="0.0.0.0", description="Хост FastAPI-сервера")
    app_port: int = Field(default=8000, description="Порт FastAPI-сервера")
    log_level: str = Field(default="INFO", description="Уровень логирования")

    # ──────────────────────────────────────────────
    # База данных (PostgreSQL)
    # ──────────────────────────────────────────────
    postgres_user: str = Field(default="postgres", description="Пользователь PostgreSQL")
    postgres_password: str = Field(default="postgres", description="Пароль PostgreSQL")
    postgres_db: str = Field(default="ocr_db", description="Имя базы данных PostgreSQL")
    postgres_host: str = Field(default="postgres", description="Хост PostgreSQL (имя сервиса в docker-compose)")
    postgres_port: int = Field(default=5432, description="Порт PostgreSQL")

    @property
    def database_url(self) -> str:
        """Строка подключения к PostgreSQL для asyncpg"""
        return f"postgresql+asyncpg://{self.postgres_user}:{self.postgres_password}@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"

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
        default="/webhook/create_elma_document",
        description="Путь вебхука для создания документа в ELMA365",
    )
    n8n_recognize_webhook_path: str = Field(
        default="/webhook/recognize_document",
        description="Путь вебхука n8n для распознавания документа",
    )
    n8n_request_timeout_sec: int = Field(
        default=30,
        description="Таймаут HTTP-запросов к n8n (секунды)",
    )
    n8n_token: str = Field(
        default="",
        description=(
            "Bearer-токен для авторизации webhook-запросов к n8n "
            "(N8N_TOKEN). Секрет: только из окружения; пусто — без токена"
        ),
    )

    # ──────────────────────────────────────────────
    # JWT авторизация
    # ──────────────────────────────────────────────
    jwt_secret: str = Field(
        default="",
        description=(
            "Секретный ключ для подписи JWT (JWT_SECRET). Секрет: только из "
            "окружения; пустой/слабый/короткий (< 32 символов) запрещён — "
            "проверяется validate_security() при старте приложения"
        ),
    )
    jwt_algorithm: str = Field(
        default="HS256",
        description=(
            "Алгоритм подписи JWT (JWT_ALGORITHM). Разрешены только "
            "HS256/HS384/HS512; none и прочие отклоняются"
        ),
    )
    access_token_expire_minutes: int = Field(
        default=0,
        ge=0,
        description=(
            "Время жизни access-токена в минутах (ACCESS_TOKEN_EXPIRE_MINUTES). "
            "0 — токен бессрочный (claim exp не добавляется); положительное "
            "значение — токен истекает через указанное число минут"
        ),
    )

    # ──────────────────────────────────────────────
    # Аутентификация POST /token
    # ──────────────────────────────────────────────
    ocr_auth_username: str = Field(
        default="",
        description=(
            "Логин для POST /token (OCR_AUTH_USERNAME). Если логин или пароль "
            "не заданы, /token возвращает 503"
        ),
    )
    ocr_auth_password: str = Field(
        default="",
        description=(
            "Пароль для POST /token (OCR_AUTH_PASSWORD). Секрет: только из "
            "окружения"
        ),
    )

    # ──────────────────────────────────────────────
    # Общий статический токен (ELMA → сервисы и n8n)
    # ──────────────────────────────────────────────
    common_api_token: str = Field(
        default="",
        description=(
            "Общий бессрочный Bearer-токен (COMMON_API_TOKEN). Принимается "
            "всеми защищёнными маршрутами наравне с JWT; пусто — не "
            "используется"
        ),
    )

    # ──────────────────────────────────────────────
    # CORS
    # ──────────────────────────────────────────────
    cors_allow_origins: Annotated[list[str], NoDecode] = Field(
        default_factory=list,
        description=(
            "Разрешённые origin для CORS (CORS_ALLOW_ORIGINS): список через "
            "запятую или JSON-массив. Пустой список — CORS middleware не "
            "включается; wildcard * запрещён"
        ),
    )

    # ──────────────────────────────────────────────
    # Ollama Embeddings
    # ──────────────────────────────────────────────
    ollama_host: str = Field(default="ollama", description="Хост Ollama")
    ollama_port: int = Field(default=11435, description="Порт Ollama")
    ollama_embedding_model: str = Field(
        default="hf.co/unsloth/embeddinggemma-2-GGUF:UD-Q6_K_XL",
        description="Модель эмбеддингов Ollama",
    )

    # ──────────────────────────────────────────────
    # ELMA365 API
    # ──────────────────────────────────────────────
    elma_base_url: str = Field(
        default="https://elma365.example.com",
        description="Базовый URL ELMA365",
    )
    elma_token: str = Field(
        default="",
        description=(
            "Токен доступа к ELMA365 API (ELMA_TOKEN). Секрет: только из "
            "окружения; пусто — запросы без Authorization"
        ),
    )
    elma_list_path: str = Field(
        default="/api/documents",
        description="Путь для получения списка документов",
    )
    elma_outgoing_list_path: str = Field(
        default="/api/outgoing-documents",
        description="Путь для получения списка исходящих документов",
    )
    elma_request_timeout_sec: int = Field(
        default=30,
        description="Таймаут HTTP-запросов к ELMA365 (секунды)",
    )
    elma_download_allowed_hosts: Annotated[list[str], NoDecode] = Field(
        default_factory=list,
        description=(
            "Дополнительные разрешённые хосты для скачивания документов из "
            "ELMA365 (ELMA_DOWNLOAD_ALLOWED_HOSTS): список через запятую или "
            "JSON-массив. Хост из ELMA_BASE_URL разрешён всегда"
        ),
    )

    # ──────────────────────────────────────────────
    # Chunking
    # ──────────────────────────────────────────────
    chunk_size: int = Field(default=500, description="Размер чанка в символах")
    chunk_overlap: int = Field(default=50, description="Overlap между чанками в символах")

    # ──────────────────────────────────────────────
    # Обработка документов
    # ──────────────────────────────────────────────
    max_sheets_per_task: int = Field(
        default=50,
        description="Максимальное количество страниц в одной OCR-задаче",
    )
    conversion_timeout_sec: int = Field(
        default=120,
        ge=1,
        description=(
            "Таймаут конвертации документа через LibreOffice, секунды "
            "(CONVERSION_TIMEOUT_SEC)"
        ),
    )
    supported_image_types: list[str] = Field(
        default=["image/png", "image/jpeg", "image/tiff"],
        description="Поддерживаемые MIME-типы изображений",
    )
    supported_doc_types: list[str] = Field(
        default=[
            "application/pdf",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "application/msword",
        ],
        description="Поддерживаемые MIME-типы документов",
    )

    # ──────────────────────────────────────────────
    # Лестница повторных попыток (fail-callback из n8n)
    # ──────────────────────────────────────────────
    task_fail_max_attempts: int = Field(
        default=3,
        ge=1,
        description=(
            "Максимальное число попыток обработки задачи "
            "(TASK_FAIL_MAX_ATTEMPTS). Когда retry_count достигает порога, "
            "задача помечается окончательно проваленной: state=error, "
            "next_retry_at=NULL"
        ),
    )
    task_fail_retry_delay_sec: int = Field(
        default=120,
        ge=0,
        description=(
            "Задержка до следующей попытки для задачи, снятой с очереди по "
            "fail-callback (TASK_FAIL_RETRY_DELAY_SEC), секунды: "
            "next_retry_at = NOW() + задержка"
        ),
    )

    @property
    def n8n_ocr_webhook_url(self) -> str:
        return f"{self.n8n_base_url.rstrip('/')}{self.n8n_ocr_webhook_path}"

    @property
    def n8n_create_doc_webhook_url(self) -> str:
        return f"{self.n8n_base_url.rstrip('/')}{self.n8n_create_doc_webhook_path}"

    @property
    def n8n_recognize_webhook_url(self) -> str:
        return f"{self.n8n_base_url.rstrip('/')}{self.n8n_recognize_webhook_path}"

    @property
    def elma_list_url(self) -> str:
        return f"{self.elma_base_url.rstrip('/')}{self.elma_list_path}"

    @field_validator("jwt_algorithm")
    @classmethod
    def _validate_jwt_algorithm(cls, value: str) -> str:
        """Пропускает только HS256/HS384/HS512 (без ``none``).

        Значение нормализуется (пробелы по краям убираются, регистр
        приводится к верхнему), чтобы ``hs256`` из окружения не ломал старт,
        а ``none``/``RS256`` отвергались сразу при создании Settings.
        """
        normalized = value.strip().upper()
        if normalized not in ALLOWED_JWT_ALGORITHMS:
            allowed = ", ".join(sorted(ALLOWED_JWT_ALGORITHMS))
            raise ValueError(
                f"JWT_ALGORITHM={value!r} не разрешён: допустимы только {allowed}",
            )
        return normalized

    @field_validator("cors_allow_origins", "elma_download_allowed_hosts", mode="before")
    @classmethod
    def _validate_list_settings(cls, value: Any) -> list[str]:
        """Разбирает списки из env: ``a,b`` или ``["a", "b"]``."""
        return _parse_list_setting(value)

    def security_problems(self) -> list[str]:
        """Возвращает список проблем безопасности конфигурации JWT.

        Проверка намеренно вынесена из ``model_validator``: ``Settings()``
        должна создаваться в тестах и утилитах без секрета, а падать сервис
        должен на старте (``lifespan``) и при работе с токенами. Значения
        секрета в сообщения не попадают.
        """
        problems: list[str] = []
        secret = self.jwt_secret.strip()

        if not secret:
            problems.append(
                "JWT_SECRET не задан: укажите секрет длиной не менее "
                f"{MIN_JWT_SECRET_LENGTH} символов",
            )
        else:
            if len(secret) < MIN_JWT_SECRET_LENGTH:
                problems.append(
                    "JWT_SECRET слишком короткий: "
                    f"{len(secret)} символов, нужно не менее "
                    f"{MIN_JWT_SECRET_LENGTH}",
                )
            if secret.lower() in WEAK_JWT_SECRETS:
                problems.append(
                    "JWT_SECRET совпадает с известным слабым значением: "
                    "сгенерируйте случайный секрет",
                )

        if self.jwt_algorithm.strip().upper() not in ALLOWED_JWT_ALGORITHMS:
            allowed = ", ".join(sorted(ALLOWED_JWT_ALGORITHMS))
            problems.append(
                f"JWT_ALGORITHM={self.jwt_algorithm!r} не разрешён: "
                f"допустимы только {allowed}",
            )

        common_token = self.common_api_token.strip()
        if common_token:
            if len(common_token) < MIN_COMMON_API_TOKEN_LENGTH:
                problems.append(
                    "COMMON_API_TOKEN слишком короткий: "
                    f"{len(common_token)} символов, нужно не менее "
                    f"{MIN_COMMON_API_TOKEN_LENGTH}",
                )
            if common_token.lower() in WEAK_JWT_SECRETS:
                problems.append(
                    "COMMON_API_TOKEN совпадает с известным слабым значением: "
                    "сгенерируйте случайный токен",
                )

        return problems

    def validate_security(self) -> None:
        """Проверяет безопасность JWT-настроек и падает при нарушениях.

        Raises:
            ValueError: если секрет пустой, короче 32 символов или является
                известным слабым значением, либо алгоритм не входит в
                whitelist. Текст ошибки не содержит значения секрета.
        """
        problems = self.security_problems()
        if problems:
            raise ValueError("; ".join(problems))

    model_config = ConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )


settings = Settings()
