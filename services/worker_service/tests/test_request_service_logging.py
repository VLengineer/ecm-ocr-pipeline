"""
Тесты безопасности логирования RequestService.

Тело ответа n8n и секреты из URL/заголовков не должны попадать в логи —
ни при успешном ответе, ни при HTTP-ошибке.
"""

import logging
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest

from app.core.config import settings
from app.schemas.schemas import OCRRequest
from app.services.request_service import RequestService

SECRET_BODY_VALUE = "SECRET_SHOULD_NOT_BE_LOGGED"
SECRET_N8N_TOKEN = "SECRET_N8N_TOKEN_SHOULD_NOT_BE_LOGGED"
SECRET_URL_QUERY = "SECRET_URL_QUERY_SHOULD_NOT_BE_LOGGED"
SAFE_OCR_URL = "https://n8n.example.com:8443/webhook/ocr"


@pytest.fixture
def ocr_request() -> OCRRequest:
    """Тестовый OCR-запрос."""
    return OCRRequest(
        task_id=uuid4(),
        document_id="doc-logging-test",
        base64_document=["cGFnZTE="],
    )


@pytest.fixture
def service() -> RequestService:
    """Экземпляр RequestService без реального HTTP-клиента."""
    return RequestService()


@pytest.fixture
def secure_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """Подставляет в настройки URL с userinfo/query и известный n8n-токен."""
    monkeypatch.setattr(
        settings,
        "n8n_base_url",
        "https://user:pass@n8n.example.com:8443",
    )
    monkeypatch.setattr(
        settings,
        "n8n_ocr_webhook_path",
        f"/webhook/ocr?token={SECRET_URL_QUERY}",
    )
    monkeypatch.setattr(settings, "n8n_token", SECRET_N8N_TOKEN)


def _make_client(response: httpx.Response) -> AsyncMock:
    """Мок httpx.AsyncClient, возвращающий заданный ответ."""
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post = AsyncMock(return_value=response)
    client.is_closed = False
    return client


class TestSuccessfulResponseLogging:
    """Успешный ответ: тело не логируется, URL и токен не утекают."""

    async def test_response_body_not_logged_on_success(
        self,
        service: RequestService,
        ocr_request: OCRRequest,
        secure_settings: None,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """Секрет из тела успешного ответа не попадает в логи даже на DEBUG."""
        caplog.set_level(logging.DEBUG)
        url = settings.n8n_ocr_webhook_url
        response = httpx.Response(
            200,
            json={"status": "ok", "result": SECRET_BODY_VALUE},
            request=httpx.Request("POST", url),
        )
        service._client = _make_client(response)

        result = await service.ocr_request(ocr_request)

        assert result == {"status": "ok", "result": SECRET_BODY_VALUE}
        assert SECRET_BODY_VALUE not in caplog.text
        assert SECRET_N8N_TOKEN not in caplog.text
        assert SECRET_URL_QUERY not in caplog.text
        assert "user:pass" not in caplog.text
        assert f"url={SAFE_OCR_URL}" in caplog.text
        assert any(
            record.levelno == logging.DEBUG and "body_type=dict" in record.getMessage()
            for record in caplog.records
        )


class TestHttpErrorLogging:
    """HTTP-ошибка: тело ответа не логируется, логируются только безопасные поля."""

    async def test_response_body_not_logged_on_http_500(
        self,
        service: RequestService,
        ocr_request: OCRRequest,
        secure_settings: None,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """Секрет из тела ответа 500 не попадает в логи."""
        caplog.set_level(logging.DEBUG)
        url = settings.n8n_ocr_webhook_url
        response = httpx.Response(
            500,
            json={"error": SECRET_BODY_VALUE},
            request=httpx.Request("POST", url),
        )
        service._client = _make_client(response)

        with pytest.raises(httpx.HTTPStatusError):
            await service.ocr_request(ocr_request)

        assert SECRET_BODY_VALUE not in caplog.text
        assert SECRET_N8N_TOKEN not in caplog.text
        assert SECRET_URL_QUERY not in caplog.text
        assert "user:pass" not in caplog.text
        assert "status_code=500" in caplog.text
        assert f"url={SAFE_OCR_URL}" in caplog.text
        assert any(record.levelno == logging.ERROR for record in caplog.records)

    async def test_connect_error_logs_sanitized_url_only(
        self,
        service: RequestService,
        ocr_request: OCRRequest,
        secure_settings: None,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """Текст ConnectError с сырым URL и токеном очищается перед логированием."""
        caplog.set_level(logging.DEBUG)
        url = settings.n8n_ocr_webhook_url
        client = AsyncMock(spec=httpx.AsyncClient)
        client.post = AsyncMock(
            side_effect=httpx.ConnectError(
                f"Connection failed for {url} with token {SECRET_N8N_TOKEN}"
            )
        )
        client.is_closed = False
        service._client = client

        with pytest.raises(httpx.ConnectError):
            await service.ocr_request(ocr_request)

        assert SECRET_N8N_TOKEN not in caplog.text
        assert SECRET_URL_QUERY not in caplog.text
        assert "user:pass" not in caplog.text
        assert f"url={SAFE_OCR_URL}" in caplog.text
        assert f"for {SAFE_OCR_URL}" in caplog.text
        assert "***redacted***" in caplog.text
