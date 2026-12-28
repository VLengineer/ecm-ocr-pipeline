"""
Подключение к PostgreSQL через SQLAlchemy async.

Движок создаётся один раз на процесс (``worker_service`` держит ту же схему).
sync_service НЕ создаёт таблицы: ``create_all`` не вызывается, потому что
владелец схемы — ``services/init_db``, а таблицы ``task`` и
``document_index_journal`` общие с другими сервисами.
"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.core.config import Settings

#: Размер пула соединений. Сверка работает одним циклом, поэтому пул небольшой.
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
