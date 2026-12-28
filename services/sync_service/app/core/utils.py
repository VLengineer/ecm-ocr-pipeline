"""
Утилиты сервиса.

``sanitize_url`` — тот же приём, что в ``worker_service/app/core/utils.py``:
из URL для лога убираются query, fragment и userinfo. Сверка ходит по
фиксированным путям ELMA365, но URL может попасть в сообщение об ошибке
httpx — тогда в логе не должно оказаться ни токена, ни query-параметров.
"""

from __future__ import annotations

from urllib.parse import urlsplit, urlunsplit


def sanitize_url(url: str) -> str:
    """Оставляет схему, хост, порт и путь.

    Для невалидных URL возвращает исходную строку: логирование не должно
    падать из-за кривого адреса.
    """
    try:
        parsed = urlsplit(url)
    except ValueError:
        return url

    netloc = _sanitize_netloc(parsed)
    return urlunsplit((parsed.scheme, netloc, parsed.path, "", ""))


def _sanitize_netloc(parsed) -> str:
    """Убирает userinfo из netloc, сохраняя хост и порт."""
    if not parsed.netloc:
        return ""
    hostname = parsed.hostname
    if hostname is None:
        return parsed.netloc.rsplit("@", 1)[-1]
    host = f"[{hostname}]" if ":" in hostname else hostname
    try:
        port = parsed.port
    except ValueError:
        port = None
    return f"{host}:{port}" if port is not None else host
