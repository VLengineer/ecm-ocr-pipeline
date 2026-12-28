"""
Эндпоинты авторизации: получение JWT-токена.
"""

import logging
import secrets

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel

from app.core.config import settings
from app.core.security import create_access_token

logger = logging.getLogger(__name__)

router = APIRouter(tags=["Authentication"])

#: Безопасное сообщение, когда учётные данные для /token не настроены.
AUTH_NOT_CONFIGURED_DETAIL = "Authentication is not configured"

#: Безопасное сообщение при неверных учётных данных (без подсказок, что
#: именно не совпало: логин или пароль).
INVALID_CREDENTIALS_DETAIL = "Invalid credentials"


class TokenRequest(BaseModel):
    """Запрос на получение токена."""
    username: str
    password: str


class TokenResponse(BaseModel):
    """Ответ с JWT-токеном."""
    access_token: str
    token_type: str = "bearer"


def _credentials_match(provided: str, expected: str) -> bool:
    """Сравнивает строки за постоянное время (защита от timing-атак).

    ``secrets.compare_digest`` для ``str`` работает только с ASCII, поэтому
    сравниваем UTF-8-байты: не-ASCII логин/пароль не должен ронять эндпоинт.
    """
    return secrets.compare_digest(
        provided.encode("utf-8"),
        expected.encode("utf-8"),
    )


def _verify_credentials(
    username: str,
    password: str,
    expected_username: str,
    expected_password: str,
) -> None:
    """Проверяет учётные данные для выдачи токена.

    Args:
        username: Присланный логин.
        password: Присланный пароль.
        expected_username: Настроенный логин.
        expected_password: Настроенный пароль.

    Raises:
        HTTPException: 401, если логин или пароль не совпали.
    """
    username_ok = _credentials_match(username, expected_username)
    password_ok = _credentials_match(password, expected_password)
    if not (username_ok and password_ok):
        logger.warning("POST /token: отклонены неверные учётные данные")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=INVALID_CREDENTIALS_DETAIL,
            headers={"WWW-Authenticate": "Bearer"},
        )


@router.post(
    "/token",
    response_model=TokenResponse,
    status_code=status.HTTP_200_OK,
    summary="Получение JWT-токена",
    description=(
        "Принимает username и password, сверяет их с настроенными "
        "OCR_AUTH_USERNAME/OCR_AUTH_PASSWORD и возвращает JWT-токен с "
        "sub=username. Если аутентификация не настроена — 503; при неверных "
        "учётных данных — 401."
    ),
)
async def login_for_access_token(request: TokenRequest) -> TokenResponse:
    # Сначала проверяем, настроена ли аутентификация вообще: если нет —
    # 503 независимо от присланных полей (не раскрываем, какие из них пусты).
    expected_username = settings.ocr_auth_username
    expected_password = settings.ocr_auth_password
    if not expected_username or not expected_password:
        logger.error(
            "POST /token отклонён: OCR_AUTH_USERNAME/OCR_AUTH_PASSWORD не заданы"
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=AUTH_NOT_CONFIGURED_DETAIL,
        )

    if not request.username or not request.password:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Username and password required",
        )

    _verify_credentials(
        request.username,
        request.password,
        expected_username,
        expected_password,
    )

    try:
        access_token = create_access_token(data={"sub": request.username})
    except ValueError:
        # Секрет/алгоритм JWT не сконфигурированы или небезопасны — не
        # раскрываем детали клиенту, пишем в лог без значения секрета.
        logger.exception(
            "POST /token: не удалось выпустить JWT — проверьте JWT_SECRET/JWT_ALGORITHM"
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=AUTH_NOT_CONFIGURED_DETAIL,
        )
    return TokenResponse(access_token=access_token)
