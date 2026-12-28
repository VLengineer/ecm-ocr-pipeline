"""Утилиты приложения."""

from urllib.parse import SplitResult, urlsplit, urlunsplit


def sanitize_url(url: str) -> str:
    """Удаляет query/fragment и потенциально чувствительные userinfo из URL.

    Оставляет только схему, хост, порт и путь. Адрес, который не удалось
    разобрать через ``urlsplit``, очищается грубо, но обязательно: иначе
    секрет из query попадёт в лог ровно в том случае, когда разбор не удался.
    """
    if not isinstance(url, str):
        return "<invalid-url>"

    try:
        parsed = urlsplit(url)
    except ValueError:
        return _sanitize_unparseable(url)

    netloc = _sanitize_netloc(parsed)
    return urlunsplit((parsed.scheme, netloc, parsed.path, "", ""))


def _sanitize_netloc(parsed: SplitResult) -> str:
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
