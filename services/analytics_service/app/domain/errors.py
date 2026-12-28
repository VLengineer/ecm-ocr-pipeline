"""Ошибки analytics_service.

Домен различает классы ошибок, а HTTP-слой (main.py) отображает их в коды
ответа в одном месте. Домен не знает о FastAPI.
"""

from __future__ import annotations


class AnalyticsError(Exception):
    """Базовая ошибка сервиса."""


class ValidationError(AnalyticsError):
    """Невалидные входные данные (400)."""


class NotFoundError(AnalyticsError):
    """Ресурс не найден (404)."""


class ConflictError(AnalyticsError):
    """Конфликт состояния: активный прогон, завершённый run и т.п. (409)."""


class ConfigurationError(AnalyticsError):
    """Не заполнена обязательная конфигурация (503)."""


class ExternalServiceError(AnalyticsError):
    """Внешняя система недоступна или ответила ошибкой (500)."""


class ElmaApiError(ExternalServiceError):
    """Ошибка обращения к ELMA365: сеть, таймаут, HTTP-статус, битый ответ."""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class ElmaResponseError(ElmaApiError):
    """ELMA365 ответила HTTP 200, но полезной нагрузки нет."""


class PersistenceError(AnalyticsError):
    """Ошибка работы с БД (обёртка SQLAlchemyError)."""
