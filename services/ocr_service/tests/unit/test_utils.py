"""Unit-тесты ``sanitize_url`` OCR-сервиса."""

import pytest

from app.core.utils import sanitize_url


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (
            "https://elma.example.com/api/doc?token=secret",
            "https://elma.example.com/api/doc",
        ),
        (
            "https://elma.example.com/api/doc?token=secret#frag",
            "https://elma.example.com/api/doc",
        ),
        (
            "https://user:pass@elma.example.com:8443/api/doc?token=secret",
            "https://elma.example.com:8443/api/doc",
        ),
        (
            "http://elma.example.com:9000/api/doc?token=secret",
            "http://elma.example.com:9000/api/doc",
        ),
        (
            "https://[::1]:8443/api/doc?x=1",
            "https://[::1]:8443/api/doc",
        ),
        (
            "https://elma.example.com:bad-port/api/doc?token=secret",
            "https://elma.example.com/api/doc",
        ),
        (
            "https://elma.example.com/api/doc",
            "https://elma.example.com/api/doc",
        ),
    ],
)
def test_sanitize_url_strips_query_fragment_and_userinfo(raw: str, expected: str):
    """Query, fragment и userinfo удаляются; схема/хост/порт/путь остаются."""
    sanitized = sanitize_url(raw)
    assert sanitized == expected
    assert "secret" not in sanitized
    assert "user:pass" not in sanitized


def test_sanitize_url_handles_invalid_url_without_raising():
    """Битые URL не роняют логирование и не светят query/userinfo."""
    malformed = "http://[::1/api/doc?token=secret#frag"
    sanitized = sanitize_url(malformed)
    assert "secret" not in sanitized
    assert "token=" not in sanitized
    assert "frag" not in sanitized


def test_sanitize_url_non_string_returns_placeholder():
    """Не-строка не роняет sanitize_url."""
    assert sanitize_url(None) == "<invalid-url>"  # type: ignore[arg-type]
