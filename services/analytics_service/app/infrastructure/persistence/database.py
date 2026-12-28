"""Подключение к PostgreSQL через SQLAlchemy async.

Движок создаётся один раз на процесс. Сервис НЕ создаёт таблицы:
``create_all`` не вызывается, владелец схемы — ``services/init_db``
(миграция ``10_analytics_crm.sql``).
"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.core.config import Settings

#: Размер пула соединений.
POOL_SIZE = 5
MAX_OVERFLOW = 5


def create_engine(settings: Settings) -> AsyncEngine:
    """Создаёт асинхронный движок SQLAlchemy."""
    return create_async_engine(
        settings.database_url,
        echo=settings.log_level.upper() == "DEBUG",
        pool_size=POOL_SIZE,
        max_overflow=MAX_OVERFLOW,
        pool_pre_ping=True,
        pool_recycle=1800,
    )
