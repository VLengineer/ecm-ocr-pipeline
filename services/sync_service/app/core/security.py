"""
JWT-утилиты: создание и верификация токенов (HS256/HS384/HS512).

Тот же подход, что в ``ocr_service/app/core/security.py``: ручной эндпоинт
синхронизации защищается Bearer-токеном, подписанным общим ``JWT_SECRET``.

Безопасность по умолчанию (fail-closed): если секрет пустой/слабый/короткий
или алгоритм не входит в whitelist, ``verify_token`` возвращает ``None``
(запрос получит 401), а ``create_access_token`` поднимает ``ValueError``.

Дополнительно принимается общий статический токен ``COMMON_API_TOKEN``
(``verify_common_token``).
"""

from __future__ import annotations

import secrets
from datetime import datetime, timedelta, timezone
from typing import Any

import jwt

from app.core.config import Settings

#: Обязательные claim'ы JWT: ``sub`` и ``iat``; ``exp`` обязателен только
#: при ``ACCESS_TOKEN_EXPIRE_MINUTES > 0``. Бессрочные токены не содержат
#: ``exp``; если ``exp`` присутствует — он проверяется.
REQUIRED_CLAIMS: tuple[str, ...] = ("iat", "sub")


def _validate_settings(settings: Settings) -> None:
    """Проверяет JWT-настройки; при нарушениях поднимает ``ValueError``."""
    settings.validate_security()


def create_access_token(
    settings: Settings,
    data: dict[str, Any],
    expires_delta: timedelta | None = None,
) -> str:
    """Создаёт JWT access-токен.

    Args:
        settings: Конфигурация с секретом и алгоритмом.
        data: payload (например, ``{"sub": "username"}``).
        expires_delta: Кастомное время жизни; ``None`` — из настроек
            (``ACCESS_TOKEN_EXPIRE_MINUTES=0`` — бессрочный токен без ``exp``).

    Returns:
        Закодированный JWT-токен.

    Raises:
        ValueError: если секрет/алгоритм невалидны (fail-closed) или
            ``expires_delta`` не положительный.
    """
    _validate_settings(settings)
    to_encode = dict(data)
    now = datetime.now(timezone.utc)
    to_encode["iat"] = now
    if expires_delta is not None:
        if expires_delta.total_seconds() <= 0:
            raise ValueError("expires_delta должен быть положительным")
        to_encode["exp"] = now + expires_delta
    elif settings.access_token_expire_minutes > 0:
        to_encode["exp"] = now + timedelta(
            minutes=settings.access_token_expire_minutes,
        )
    # Если expires_delta не задан и ACCESS_TOKEN_EXPIRE_MINUTES == 0,
    # claim exp не добавляется — токен бессрочный.
    return jwt.encode(to_encode, settings.jwt_secret, algorithm=settings.jwt_algorithm)


def verify_token(settings: Settings, token: str) -> dict[str, Any] | None:
    """Декодирует и проверяет JWT-токен.

    Returns:
        payload при успехе, ``None`` при невалидной конфигурации, невалидном,
        просроченном токене или отсутствии обязательных claim'ов
        (``iat``, ``sub``). ``exp`` необязателен для бессрочных токенов, но
        если присутствует — проверяется.
    """
    try:
        _validate_settings(settings)
    except ValueError:
        return None

    try:
        return jwt.decode(
            token,
            settings.jwt_secret,
            algorithms=[settings.jwt_algorithm],
            options={"require": list(REQUIRED_CLAIMS)},
        )
    except jwt.PyJWTError:
        return None


def verify_common_token(settings: Settings, token: str | None) -> bool:
    """Проверяет общий статический токен ``COMMON_API_TOKEN``.

    Сравнение выполняется через ``secrets.compare_digest`` (защита от
    timing-атак). Пустой настроенный токен не пропускает ничего.
    """
    expected = (settings.common_api_token or "").strip()
    if not expected or not token:
        return False
    return secrets.compare_digest(
        token.encode("utf-8"),
        expected.encode("utf-8"),
    )
