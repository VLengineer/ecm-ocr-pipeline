"""
Конфигурация sync_service.

Все значения читаются из переменных окружения (или ``.env``).
Имена переменных сверки соответствуют контракту §9 дословно:

    SYNC_INTERVAL_SEC, SYNC_ENABLED, SYNC_RUN_ON_STARTUP,
    SYNC_MAX_TASKS_PER_CYCLE, ELMA_BASE_URL, ELMA_TOKEN, ELMA_PAGE_SIZE

Секреты (``ELMA_TOKEN``, ``POSTGRES_PASSWORD``, ``JWT_SECRET``) в коде не
хардкодятся и в логи не попадают. Заготовка окружения — ``.env.example``.
"""

from __future__ import annotations

from pydantic import ConfigDict, Field, field_validator
from pydantic_settings import BaseSettings

#: Алгоритмы подписи JWT, которые разрешено использовать сервису.
#: ``none`` и асимметричные алгоритмы намеренно исключены: сервис работает
#: только с общим симметричным секретом.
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
        "secret",
        "token",
    },
)


class Settings(BaseSettings):
    """Настройки сервиса синхронизации."""

    # ──────────────────────────────────────────────
    # Приложение
    # ──────────────────────────────────────────────
    app_host: str = Field(default="0.0.0.0", description="Хост FastAPI-сервера")
    app_port: int = Field(default=9012, description="Порт FastAPI-сервера")
    log_level: str = Field(default="INFO", description="Уровень логирования")

    # ──────────────────────────────────────────────
    # База данных (PostgreSQL) — та же, что у task и document_index_journal
    # ──────────────────────────────────────────────
    postgres_user: str = Field(default="postgres", description="Пользователь PostgreSQL")
    postgres_password: str = Field(default="postgres", description="Пароль PostgreSQL")
    postgres_db: str = Field(default="postgres", description="Имя базы данных PostgreSQL")
    postgres_host: str = Field(default="postgres", description="Хост PostgreSQL")
    postgres_port: int = Field(default=5432, description="Порт PostgreSQL")

    # ──────────────────────────────────────────────
    # Расписание сверки — контракт §9
    # ──────────────────────────────────────────────
    sync_schedule_time: str = Field(
        default="20:00",
        pattern=r"^([01]\d|2[0-3]):[0-5]\d$",
        description=(
            "Время суточного прогона сверки в формате HH:MM по часовому поясу "
            "SYNC_SCHEDULE_TZ (SYNC_SCHEDULE_TIME). Раньше сверка шла по таймеру "
            "раз в час: она ставила пачку задач и держала GPU весь день, "
            "конкурируя с analyzis_corr и поиском. Ночной прогон освобождает "
            "GPU днём."
        ),
    )
    sync_schedule_tz: str = Field(
        default="Europe/Moscow",
        description=(
            "Часовой пояс расписания, IANA (SYNC_SCHEDULE_TZ). Влияет и на "
            "переход через полночь, и на переход на летнее время."
        ),
    )
    sync_schedule_end_time: str = Field(
        default="08:00",
        pattern=r"^([01]\d|2[0-3]):[0-5]\d$",
        description=(
            "Время, до которого идёт ночной добор (SYNC_SCHEDULE_END_TIME), "
            "в формате HH:MM по SYNC_SCHEDULE_TZ. После этого времени новые "
            "пачки не ставятся: сколько успело проиндексироваться — столько "
            "и осталось в RAG, остальное доберётся следующей ночью. Окно "
            "может пересекать полночь (20:00–08:00). Ровно в 08:00 окно уже "
            "закрыто, ровно в 20:00 — открыто. Если значение совпадает с "
            "SYNC_SCHEDULE_TIME, окно считается пустым и добор не идёт."
        ),
    )
    sync_drain_interval_sec: int = Field(
        default=250,
        ge=1,
        description=(
            "Пауза между доборами, пока очередь не исчерпана "
            "(SYNC_DRAIN_INTERVAL_SEC). Суточный прогон не ждёт сутки целиком: "
            "пока остаются отложенные документы, пачка добирается снова. "
            "250 с = время обработки пачки из 4 документов (4 × 62 с по замеру "
            "30 задач), поэтому очередь успевает разойтись, а GPU не простаивает. "
            "Круглое 300 с давало бы 52 с простоя на цикл (≈ +2.7 ч на бэклоге)."
        ),
    )
    sync_enabled: bool = Field(
        default=True,
        description="Выключатель фонового цикла (SYNC_ENABLED)",
    )
    sync_run_on_startup: bool = Field(
        default=False,
        description=(
            "Прогон сверки сразу при старте (SYNC_RUN_ON_STARTUP). По умолчанию "
            "выключен: со суточным расписанием старт сервиса не должен запускать "
            "многочасовой добор бэклога среди дня. Ручной запуск остаётся "
            "доступен через POST /api/v1/sync/run."
        ),
    )
    sync_max_tasks_per_cycle: int = Field(
        default=4,
        ge=1,
        description=(
            "Сколько документов ставится в очередь за один добор "
            "(SYNC_MAX_TASKS_PER_CYCLE). Намеренно мало: воркер "
            "последовательный, и большая пачка надолго занимает GPU, из-за чего "
            "analyzis_corr и поиск ждут. Документы не теряются — отложенные "
            "добираются следующими циклами."
        ),
    )
    sync_max_attempts: int = Field(
        default=3,
        ge=1,
        description=(
            "Порог attempts для исключения документов со статусом failed из "
            "сверки (контракт §7). В §9 как переменная окружения не описана, "
            "поэтому значение по умолчанию зафиксировано здесь."
        ),
    )

    # ──────────────────────────────────────────────
    # ELMA365
    # ──────────────────────────────────────────────
    elma_base_url: str = Field(
        default="https://elma365.example.com",
        description="Базовый URL прод-контура ELMA365 (ELMA_BASE_URL)",
    )
    elma_token: str = Field(
        default="",
        description="Bearer-токен ELMA365 (ELMA_TOKEN). Секрет: только из окружения",
    )
    elma_page_size: int = Field(
        default=10000,
        ge=1,
        le=10000,
        description=(
            "Размер страницы обхода (ELMA_PAGE_SIZE). ELMA365 ограничивает size "
            "значением 10000; обход всё равно постраничный — выдача может "
            "обрезаться молча (контракт §9)"
        ),
    )
    elma_request_timeout_sec: int = Field(
        default=30,
        ge=1,
        description="Таймаут HTTP-вызовов ELMA365, секунды",
    )
    elma_max_retries: int = Field(
        default=3,
        ge=1,
        description="Количество попыток для одной страницы обхода при сетевой ошибке",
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

    # ──────────────────────────────────────────────
    # JWT (та же схема, что в ocr_service)
    # ──────────────────────────────────────────────
    jwt_secret: str = Field(
        default="",
        description=(
            "Секретный ключ подписи JWT (JWT_SECRET). Секрет: только из "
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
            "Время жизни access-токена, минуты (ACCESS_TOKEN_EXPIRE_MINUTES). "
            "0 — токен бессрочный (claim exp не добавляется); положительное "
            "значение — токен истекает через указанное число минут"
        ),
    )
    common_api_token: str = Field(
        default="",
        description=(
            "Общий бессрочный Bearer-токен (COMMON_API_TOKEN). Принимается "
            "защищёнными маршрутами наравне с JWT; пусто — не используется"
        ),
    )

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
                    "сгенерируйте случайный секрет (например, tools/secret.py)",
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
    def elma_is_configured(self) -> bool:
        """Заполнены ли адрес и токен контура.

        Проверяется при старте: иначе цикл молча падал бы на 401 каждый прогон.
        """
        return bool(self.elma_base_url.strip()) and bool(self.elma_token.strip())

    model_config = ConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )


settings = Settings()
