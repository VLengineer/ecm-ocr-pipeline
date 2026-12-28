"""Тесты sanitize_url для невалидных URL.

Очистка обязана быть fail-closed: если разбор адреса не удался, секрет из
query всё равно не должен попасть в лог.
"""

from app.core.utils import sanitize_url


def test_sanitize_url_strips_query_for_malformed_ipv6() -> None:
    """Незакрытая IPv6-скобка: urlsplit бросает ValueError, но query вырезается."""
    url = "http://[::1/webhook?token=secret"
    sanitized = sanitize_url(url)

    assert "secret" not in sanitized
    assert "token=" not in sanitized
    assert sanitized == "http://[::1/webhook"


def test_sanitize_url_strips_query_for_invalid_netloc_characters() -> None:
    """Netloc с недопустимыми после NFKC символами: функция не падает и чистит query."""
    url = "http://\u2100.com/webhook?token=secret"
    sanitized = sanitize_url(url)

    assert "secret" not in sanitized
    assert "token=" not in sanitized
    assert sanitized == "http://\u2100.com/webhook"


def test_sanitize_url_non_string_returns_placeholder() -> None:
    """Не-строка не роняет sanitize_url и не утекает в лог как есть."""
    assert sanitize_url(None) == "<invalid-url>"  # type: ignore[arg-type]


def test_sanitize_url_strips_userinfo_and_query_on_invalid_port() -> None:
    """Невалидный порт не мешает вычистить userinfo, query и fragment."""
    url = "https://user:pass@n8n.example.com:bad-port/webhook/abc?token=secret#frag"

    assert sanitize_url(url) == "https://n8n.example.com/webhook/abc"
