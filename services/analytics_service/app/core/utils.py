"""Утилита очистки URL для логов (без query, fragment и userinfo)."""

from __future__ import annotations

from urllib.parse import urlsplit, urlunsplit


def sanitize_url(url: str) -> str:
    """Оставляет схему, хост, порт и путь."""
    try:
        parsed = urlsplit(url)
    except ValueError:
        return url
    netloc = parsed.netloc
    if "@" in netloc:
        netloc = netloc.rsplit("@", 1)[-1]
    return urlunsplit((parsed.scheme, netloc, parsed.path, "", ""))
