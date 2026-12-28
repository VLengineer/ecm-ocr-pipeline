"""Ошибки sync_service.

Иерархия небольшая и плоская: домен различает «внешняя система недоступна»
и «некорректный ответ внешней системы», остальное обрабатывается выше.
"""

from __future__ import annotations


class SyncServiceError(Exception):
    """Базовая ошибка сервиса."""


class ElmaApiError(SyncServiceError):
    """Ошибка обращения к ELMA365: сеть, таймаут, HTTP-статус, битый ответ."""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class ElmaResponseError(ElmaApiError):
    """ELMA365 ответила HTTP 200, но полезной нагрузки нет."""


class PersistenceError(SyncServiceError):
    """Ошибка работы с БД.

    Репозитории оборачивают в неё ``sqlalchemy.exc.SQLAlchemyError``: application
    слой ловит именно этот тип и не зависит от SQLAlchemy. Ловить голый
    ``Exception`` запрещено — иначе настоящие баги кода маскируются под сбой БД.
    """


class ConfigurationError(SyncServiceError):
    """Не заполнена обязательная конфигурация (например, ELMA_TOKEN)."""
