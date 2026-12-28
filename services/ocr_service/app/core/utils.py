"""Утилиты приложения.

``sanitize_url`` — тот же приём, что в ``worker_service/app/core/utils.py``:
из URL для лога убираются query, fragment и userinfo. Оставляются только схема,
хост, порт и путь. Отличие — аккуратная обработка ``ValueError``: ``urlsplit``
и ``parsed.port`` могут падать на битом URL, и логирование не должно из-за
этого падать или печатать исходную строку с секретами.
"""

from __future__ import annotations

from urllib.parse import urlsplit, urlunsplit


def sanitize_url(url: str) -> str:
    """Оставляет схему, хост, порт и путь.

    Query, fragment и userinfo удаляются. Для невалидных URL возвращает
    строку, из которой также вырезаны query/fragment/userinfo (либо
    ``"<invalid-url>"``, если значение не строка).
    """
    if not isinstance(url, str):
        return "<invalid-url>"

    try:
        parsed = urlsplit(url)
    except ValueError:
        return _sanitize_unparseable(url)

    netloc = _sanitize_netloc(parsed)
    return urlunsplit((parsed.scheme, netloc, parsed.path, "", ""))


def _sanitize_netloc(parsed) -> str:
    """Убирает userinfo из netloc, сохраняя хост и порт."""
    if not parsed.netloc:
        return ""
    hostname = parsed.hostname
    if hostname is None:
        # Без корректного hostname оставляем только часть после последнего @.
        return parsed.netloc.rsplit("@", 1)[-1]
    host = f"[{hostname}]" if ":" in hostname else hostname
    try:
        port = parsed.port
    except ValueError:
        port = None
    return f"{host}:{port}" if port is not None else host


def _sanitize_unparseable(url: str) -> str:
    """Грубая очистка URL, который не удалось разобрать через ``urlsplit``."""
    cleaned = url.split("#", 1)[0].split("?", 1)[0]
    if "://" in cleaned:
        scheme, rest = cleaned.split("://", 1)
        if "@" in rest.split("/", 1)[0]:
            authority, _, path = rest.partition("/")
            rest = authority.rsplit("@", 1)[-1] + ("/" + path if path else "")
        return f"{scheme}://{rest}"
    return cleaned
