"""Тесты безопасности ELMA-клиента OCR-сервиса (SSRF, утечка токена, логи).

Проверяется:
* ``download_document`` валидирует URL до запроса: allowlist хостов
  (хост ``ELMA_BASE_URL`` + ``ELMA_DOWNLOAD_ALLOWED_HOSTS``), только ``https``
  (``http`` — лишь для dev-хостов из allowlist), запрет userinfo и
  private/loopback/link-local IP;
* редиректы не выполняются (``follow_redirects=False``);
* заголовок ``Authorization`` отправляется только на хост ``ELMA_BASE_URL``;
* в логах нет query/fragment/userinfo (используется ``sanitize_url``);
* списки документов идут через общий ``_fetch_list`` и тоже не светят URL.
"""

from __future__ import annotations

import logging
from unittest.mock import patch

import httpx
import pytest

from app.core.config import Settings
from app.infrastructure.external.elma_client import ElmaClient

BASE_URL = "https://elma.example.com"
EXTRA_HOST = "files.example.com"


def _config(**overrides: object) -> Settings:
    params: dict[str, object] = {
        "elma_base_url": BASE_URL,
        "elma_token": "super-secret-token",
        "elma_list_path": "/api/documents",
        "elma_outgoing_list_path": "/api/outgoing-documents",
        "elma_download_allowed_hosts": "",
    }
    params.update(overrides)
    return Settings(_env_file=None, **params)


class _FakeResponse:
    """Минимальный ответ httpx для тестов."""

    def __init__(self, status_code: int = 200, content: bytes = b"data", json_data=None):
        self.status_code = status_code
        self.content = content
        self._json_data = json_data
        self.reason_phrase = "OK"

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            request = httpx.Request("POST", BASE_URL)
            raise httpx.HTTPStatusError(
                f"HTTP {self.status_code} for url '{BASE_URL}?token=leak'",
                request=request,
                response=self,  # type: ignore[arg-type]
            )

    def json(self):
        return self._json_data


class _FakeAsyncClient:
    """Подменяет ``httpx.AsyncClient``: запоминает вызовы и отдаёт ответ."""

    instances: list["_FakeAsyncClient"] = []

    def __init__(self, *args, response: _FakeResponse | None = None, **kwargs):
        self.args = args
        self.kwargs = kwargs
        self.response = response or _FakeResponse()
        self.post_calls: list[dict] = []
        _FakeAsyncClient.instances.append(self)

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def post(self, url, **kwargs):
        self.post_calls.append({"url": url, **kwargs})
        return self.response


@pytest.fixture
def fake_httpx():
    """Патчит ``httpx.AsyncClient`` в модуле elma_client."""
    _FakeAsyncClient.instances = []

    def _install(response: _FakeResponse | None = None):
        def _factory(*args, **kwargs):
            return _FakeAsyncClient(*args, response=response, **kwargs)

        return patch(
            "app.infrastructure.external.elma_client.httpx.AsyncClient",
            side_effect=_factory,
        )

    return _install


class TestDownloadUrlValidation:
    """SSRF-валидация ``download_document``."""

    @pytest.mark.parametrize(
        "url",
        [
            "https://evil.example.org/doc",
            "https://elma.example.com.evil.org/doc",
            "https://evil.org/elma.example.com/doc",
            "ftp://elma.example.com/doc",
            "file:///etc/passwd",
            "gopher://elma.example.com/",
            "javascript:alert(1)",
            "",
            "   ",
            None,
        ],
    )
    async def test_disallowed_urls_return_none_without_network(self, fake_httpx, url):
        """Неподходящие схема/хост отклоняются до сетевого запроса."""
        client = ElmaClient(_config())
        with fake_httpx() as _:
            result = await client.download_document(url)  # type: ignore[arg-type]
        assert result is None
        assert _FakeAsyncClient.instances == []

    @pytest.mark.parametrize(
        "url",
        [
            "https://user:pass@elma.example.com/doc",
            "https://elma.example.com@evil.org/doc",
            "https://elma.example.com\\@evil.org/doc",
            "https://elma.example.com:badport/doc",
        ],
    )
    async def test_userinfo_and_bad_port_rejected(self, fake_httpx, url):
        """userinfo (в т.ч. замаскированный) и битый порт отклоняются."""
        client = ElmaClient(_config())
        with fake_httpx():
            assert await client.download_document(url) is None
        assert _FakeAsyncClient.instances == []

    @pytest.mark.parametrize(
        "url",
        [
            "https://127.0.0.1/doc",
            "https://localhost/doc",
            "https://foo.localhost/doc",
            "https://169.254.169.254/latest/meta-data/",
            "https://10.0.0.5/doc",
            "https://192.168.1.10/doc",
            "https://[::1]/doc",
            "https://[::ffff:127.0.0.1]/doc",
            "https://0.0.0.0/doc",
        ],
    )
    async def test_private_and_loopback_rejected_even_if_allowlisted(
        self, fake_httpx, url
    ):
        """Private/loopback/link-local IP отклоняются даже при добавлении в allowlist."""
        host = httpx.URL(url).host
        client = ElmaClient(_config(elma_download_allowed_hosts=host))
        with fake_httpx():
            assert await client.download_document(url) is None
        assert _FakeAsyncClient.instances == []

    async def test_http_rejected_for_https_base_host(self, fake_httpx):
        """Понижение https-хоста до http отклоняется (нет allowlist на http)."""
        client = ElmaClient(_config())
        with fake_httpx():
            assert await client.download_document("http://elma.example.com/doc") is None
        assert _FakeAsyncClient.instances == []

    async def test_http_allowed_for_explicit_extra_host(self, fake_httpx):
        """Для хоста из ELMA_DOWNLOAD_ALLOWED_HOSTS http разрешён (dev-контур)."""
        client = ElmaClient(_config(elma_download_allowed_hosts=EXTRA_HOST))
        with fake_httpx(_FakeResponse(content=b"file-bytes")):
            result = await client.download_document(f"http://{EXTRA_HOST}/file")
        assert result == b"file-bytes"
        assert len(_FakeAsyncClient.instances) == 1

    async def test_http_allowed_when_base_url_is_http(self, fake_httpx):
        """Если сам ELMA_BASE_URL http (dev), базовый хост скачивается по http."""
        client = ElmaClient(_config(elma_base_url="http://elma.dev.local:8080"))
        with fake_httpx(_FakeResponse(content=b"x")):
            result = await client.download_document("http://elma.dev.local:8080/doc")
        assert result == b"x"

    async def test_https_base_host_downloads_successfully(self, fake_httpx):
        """Хост ELMA_BASE_URL разрешён всегда."""
        client = ElmaClient(_config())
        with fake_httpx(_FakeResponse(content=b"document")):
            result = await client.download_document(f"{BASE_URL}/api/file/1")
        assert result == b"document"

    async def test_extra_allowed_host_downloads_successfully(self, fake_httpx):
        """Хост из ELMA_DOWNLOAD_ALLOWED_HOSTS разрешён."""
        client = ElmaClient(_config(elma_download_allowed_hosts=EXTRA_HOST))
        with fake_httpx(_FakeResponse(content=b"attachment")):
            result = await client.download_document(f"https://{EXTRA_HOST}/file.pdf")
        assert result == b"attachment"


class TestDownloadTokenLeak:
    """Токен ELMA не уходит на сторонние хосты."""

    async def test_authorization_sent_only_to_base_host(self, fake_httpx):
        """На хост ELMA_BASE_URL Authorization передаётся."""
        client = ElmaClient(_config())
        with fake_httpx(_FakeResponse()):
            await client.download_document(f"{BASE_URL}/file?token=leak")
        headers = _FakeAsyncClient.instances[0].post_calls[0]["headers"]
        assert headers["Authorization"] == "Bearer super-secret-token"

    async def test_no_authorization_for_extra_allowed_host(self, fake_httpx):
        """На дополнительный разрешённый хост токен ELMA не отправляется."""
        client = ElmaClient(_config(elma_download_allowed_hosts=EXTRA_HOST))
        with fake_httpx(_FakeResponse()):
            await client.download_document(f"https://{EXTRA_HOST}/file.pdf")
        headers = _FakeAsyncClient.instances[0].post_calls[0]["headers"]
        assert "Authorization" not in headers
        assert "super-secret-token" not in str(headers)

    async def test_follow_redirects_disabled(self, fake_httpx):
        """Клиент создаётся с follow_redirects=False (редирект не уводит на SSRF)."""
        client = ElmaClient(_config())
        with fake_httpx(_FakeResponse()):
            await client.download_document(f"{BASE_URL}/file")
        kwargs = _FakeAsyncClient.instances[0].kwargs
        assert kwargs["follow_redirects"] is False


class TestDownloadLogging:
    """Логи не содержат query/fragment/userinfo и токен."""

    async def test_success_log_sanitized(self, fake_httpx, caplog):
        """В логе успешного скачивания — только sanitize_url."""
        client = ElmaClient(_config())
        caplog.set_level(logging.DEBUG, logger="app.infrastructure.external.elma_client")
        with fake_httpx(_FakeResponse(content=b"ok")):
            await client.download_document(
                f"{BASE_URL}/api/file/1?access_token=leak#frag"
            )
        assert "leak" not in caplog.text
        assert "frag" not in caplog.text
        assert f"{BASE_URL}/api/file/1" in caplog.text

    async def test_rejected_url_log_sanitized(self, fake_httpx, caplog):
        """В логе отклонённого URL нет query/userinfo."""
        client = ElmaClient(_config())
        caplog.set_level(logging.DEBUG, logger="app.infrastructure.external.elma_client")
        with fake_httpx():
            await client.download_document(
                "https://user:pass@evil.example.org/file?secret=leak#frag"
            )
        assert "leak" not in caplog.text
        assert "user:pass" not in caplog.text
        assert "frag" not in caplog.text

    async def test_http_error_log_sanitized(self, fake_httpx, caplog):
        """HTTP-ошибка не логирует полный URL с query и не роняет клиент."""
        client = ElmaClient(_config())
        caplog.set_level(logging.DEBUG, logger="app.infrastructure.external.elma_client")
        with fake_httpx(_FakeResponse(status_code=500)):
            result = await client.download_document(
                f"{BASE_URL}/api/file/1?secret=leak"
            )
        assert result is None
        assert "leak" not in caplog.text
        assert "token=leak" not in caplog.text


class TestElmaListMethods:
    """get_documents_list / get_outgoing_documents_list через общий _fetch_list."""

    async def test_incoming_list_parses_nested_result(self, fake_httpx):
        """Формат ELMA365 ``{"result": {"result": [...]}}`` разбирается."""
        client = ElmaClient(_config())
        response = _FakeResponse(
            json_data={"result": {"result": [{"__id": "1"}, {"__id": "2"}]}}
        )
        with fake_httpx(response):
            items = await client.get_documents_list()
        assert items == [{"__id": "1"}, {"__id": "2"}]
        call = _FakeAsyncClient.instances[0].post_calls[0]
        assert call["url"] == f"{BASE_URL}/api/documents"
        assert call["json"] == {"active": True, "size": 2000}
        assert call["headers"]["Authorization"] == "Bearer super-secret-token"

    @pytest.mark.parametrize(
        ("payload", "expected"),
        [
            ([{"__id": "a"}], [{"__id": "a"}]),
            ({"result": [{"__id": "b"}]}, [{"__id": "b"}]),
            ({"items": [{"__id": "c"}]}, [{"__id": "c"}]),
            ({"documents": [{"__id": "d"}]}, [{"__id": "d"}]),
            ({"unexpected": 1}, []),
        ],
    )
    async def test_outgoing_list_parses_known_shapes(self, fake_httpx, payload, expected):
        """Исходящий список поддерживает все известные формы ответа."""
        client = ElmaClient(_config())
        with fake_httpx(_FakeResponse(json_data=payload)):
            items = await client.get_outgoing_documents_list()
        assert items == expected
        call = _FakeAsyncClient.instances[0].post_calls[0]
        assert call["url"] == f"{BASE_URL}/api/outgoing-documents"

    async def test_list_error_is_raised_and_logged_sanitized(self, fake_httpx, caplog):
        """Ошибка HTTP пробрасывается, а в логе URL без query/секретов."""
        client = ElmaClient(_config())
        caplog.set_level(logging.DEBUG, logger="app.infrastructure.external.elma_client")
        with fake_httpx(_FakeResponse(status_code=500)):
            with pytest.raises(httpx.HTTPStatusError):
                await client.get_documents_list()
        assert "token=leak" not in caplog.text
        assert f"{BASE_URL}/api/documents" in caplog.text

    async def test_shared_fetch_list_helper_used(self, fake_httpx):
        """Оба метода идут через один ``_fetch_list`` (нет дублирования)."""
        client = ElmaClient(_config())
        with fake_httpx(_FakeResponse(json_data=[])):
            with patch.object(client, "_fetch_list", wraps=client._fetch_list) as spy:
                await client.get_documents_list()
                await client.get_outgoing_documents_list()
        assert spy.await_count == 2


class TestGetDocumentBase64:
    """``get_document_base64`` использует безопасный ``download_document``."""

    async def test_base64_returns_none_on_rejected_url(self, fake_httpx):
        """Запрещённый URL не скачивается и не кодируется."""
        client = ElmaClient(_config())
        with fake_httpx():
            assert await client.get_document_base64("https://evil.org/file") is None
        assert _FakeAsyncClient.instances == []

    async def test_base64_encodes_downloaded_content(self, fake_httpx):
        """Успешное скачивание кодируется в base64."""
        client = ElmaClient(_config())
        with fake_httpx(_FakeResponse(content=b"hello")):
            encoded = await client.get_document_base64(f"{BASE_URL}/file")
        assert encoded == "aGVsbG8="
