"""Проверка Bearer-токена API аналитики.

JWT не используется: сравнение со статическим ``ANALYTICS_API_TOKEN`` или
общим ``COMMON_API_TOKEN`` через ``secrets.compare_digest`` (защита от
timing-атак).
"""

from __future__ import annotations

import secrets

from app.core.config import Settings


def verify_api_token(settings: Settings, token: str | None) -> bool:
    """True, если предъявленный токен совпадает с настроенным.

    Принимаются оба статических токена: ``ANALYTICS_API_TOKEN``
    (обратная совместимость с виджетами ELMA) и ``COMMON_API_TOKEN``
    (единый токен для всех сервисов и n8n). Пустой настроенный токен не
    пропускает ничего: сервис без конфигурации не должен становиться открытым.
    """
    if not token:
        return False
    provided = token.encode("utf-8")
    for configured in (
        settings.analytics_api_token,
        settings.common_api_token,
    ):
        expected = (configured or "").strip()
        if expected and secrets.compare_digest(provided, expected.encode("utf-8")):
            return True
    return False
