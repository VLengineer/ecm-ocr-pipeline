"""
JWT-утилиты: создание и верификация токенов.
Алгоритм: HS256/HS384/HS512 (HMAC).

Безопасность по умолчанию (fail-closed): если секрет пустой/слабый/короткий
или алгоритм не входит в whitelist, ``verify_token`` возвращает ``None``
(запрос получит 401), а ``create_access_token`` поднимает ``ValueError``.

Дополнительно принимается общий статический токен ``COMMON_API_TOKEN``
(``verify_common_token``): он бессрочный и используется интеграцией ELMA
для вызовов всех защищённых маршрутов.
"""

from __future__ import annotations

import secrets
from datetime import datetime, timedelta, timezone
from typing import Any

import jwt

from app.core.config import settings

#: Обязательные claim'ы JWT: ``sub`` и ``iat``; ``exp`` обязателен только
#: при ``ACCESS_TOKEN_EXPIRE_MINUTES > 0``. Бессрочные токены не содержат
#: ``exp`` и принимаются, пока ``exp`` отсутствует (если он есть — проверяется).
REQUIRED_CLAIMS: tuple[str, ...] = ("iat", "sub")


def _validate_settings() -> None:
    """Проверяет JWT-настройки; при нарушениях поднимает ``ValueError``."""
    settings.validate_security()


def create_access_token(
    data: dict[str, Any],
    expires_delta: timedelta | None = None,
) -> str:
    """
    Создаёт JWT access-токен.

    Args:
        data: payload (например, {"sub": "username"})
        expires_delta: кастомное время жизни; ``None`` — по настройке
            ACCESS_TOKEN_EXPIRE_MINUTES (0 — бессрочный токен без ``exp``).

    Бессрочный токен (``exp`` не добавляется) выпускается, когда
    ``ACCESS_TOKEN_EXPIRE_MINUTES == 0`` и ``expires_delta is None``.

    Returns:
        Закодированный JWT-токен.

    Raises:
        ValueError: если секрет/алгоритм невалидны (fail-closed), либо в
            ``data`` нет непустого ``sub``.
    """
    _validate_settings()

    to_encode = dict(data)
    subject = to_encode.get("sub")
    if not isinstance(subject, str) or not subject.strip():
        raise ValueError("JWT payload должен содержать непустой claim 'sub'")

    now = datetime.now(timezone.utc)
    payload: dict[str, Any] = {"iat": now}
    if expires_delta is not None:
        if expires_delta.total_seconds() <= 0:
            raise ValueError("expires_delta должен быть положительным")
        payload["exp"] = now + expires_delta
    elif settings.access_token_expire_minutes > 0:
        payload["exp"] = now + timedelta(
            minutes=settings.access_token_expire_minutes,
        )
    # Если expires_delta не задан и ACCESS_TOKEN_EXPIRE_MINUTES == 0,
    # claim exp не добавляется — токен бессрочный.
    to_encode.update(payload)
    return jwt.encode(
        to_encode,
        settings.jwt_secret,
        algorithm=settings.jwt_algorithm,
    )


def verify_token(token: str) -> dict[str, Any] | None:
    """
    Декодирует и проверяет JWT-токен.

    Returns:
        Payload dict при успехе, ``None`` при невалидной конфигурации,
        невалидном/просроченном токене или отсутствии обязательных claim'ов
        (``iat``, ``sub``). ``exp`` необязателен для бессрочных токенов, но
        если присутствует — проверяется (просроченный отклоняется).
    """
    try:
        _validate_settings()
    except ValueError:
        return None

    try:
        payload = jwt.decode(
            token,
            settings.jwt_secret,
            algorithms=[settings.jwt_algorithm],
            options={"require": list(REQUIRED_CLAIMS)},
        )
    except jwt.PyJWTError:
        return None
    return payload


def verify_common_token(token: str | None) -> bool:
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
