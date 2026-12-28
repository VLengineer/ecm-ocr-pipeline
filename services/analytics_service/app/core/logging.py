"""
Структурное логирование analytics_service.

Требования задания: логи структурные и не содержат токен ELMA.
Формат — одна JSON-строка на запись: удобно грепать и парсить.

``SanitizingFilter`` вычищает из сообщений значения секретов, если они туда
попали (например, из текста исключения httpx, который печатает заголовки).
"""

from __future__ import annotations

import json
import logging
import sys
from datetime import datetime, timezone
from typing import Any

#: Ключи, значения которых никогда не попадают в лог.
REDACTED_KEYS: frozenset[str] = frozenset(
    {
        "token",
        "elma_token",
        "authorization",
        "jwt_secret",
        "password",
        "postgres_password",
        "api_token",
        "access_token",
        "secret",
    }
)

REDACTION_PLACEHOLDER = "***redacted***"

#: Поля, которые структурный логгер добавляет сам.
RESERVED_LOG_RECORD_KEYS: frozenset[str] = frozenset(
    {
        "name",
        "msg",
        "args",
        "levelname",
        "levelno",
        "pathname",
        "filename",
        "module",
        "exc_info",
        "exc_text",
        "stack_info",
        "lineno",
        "funcName",
        "created",
        "msecs",
        "relativeCreated",
        "thread",
        "threadName",
        "processName",
        "process",
        "taskName",
    }
)


class JsonFormatter(logging.Formatter):
    """Форматтер: запись лога превращается в одну JSON-строку."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "event": record.getMessage(),
        }
        payload.update(_extra_fields(record))

        if record.exc_text:
            # ``SanitizingFilter`` уже замаскировал трассировку.
            payload["exception"] = record.exc_text
        elif record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)

        return json.dumps(payload, ensure_ascii=False, default=str)


class SanitizingFilter(logging.Filter):
    """Удаляет секреты из записи лога до форматирования."""

    def __init__(self, secrets: tuple[str, ...] = ()) -> None:
        super().__init__()
        self._secrets = tuple(secret for secret in secrets if secret)

    def filter(self, record: logging.LogRecord) -> bool:
        """Маскирует секреты в сообщении и в extra-полях. Всегда пропускает запись."""
        if self._secrets:
            # ``record.msg`` может быть шаблоном с ``%s``: сначала собираем
            # итоговый текст (в нём могут быть и аргументы-исключения), потом
            # маскируем и фиксируем как готовое сообщение без аргументов.
            record.msg = self._redact(self._message_text(record))
            record.args = ()
            if record.exc_info and record.exc_info[1] is not None:
                record.exc_text = self._redact(
                    logging.Formatter().formatException(record.exc_info),
                )
            elif record.exc_text:
                record.exc_text = self._redact(record.exc_text)
            if record.stack_info:
                record.stack_info = self._redact(record.stack_info)
        for key, value in list(record.__dict__.items()):
            if key in RESERVED_LOG_RECORD_KEYS:
                continue
            if key.lower() in REDACTED_KEYS:
                record.__dict__[key] = REDACTION_PLACEHOLDER
            elif isinstance(value, str) and self._secrets:
                record.__dict__[key] = self._redact(value)
        return True

    @staticmethod
    def _message_text(record: logging.LogRecord) -> str:
        """Итоговый текст сообщения; битый шаблон не должен ронять логирование."""
        try:
            return record.getMessage()
        except Exception:  # noqa: BLE001 — фильтр не должен терять запись
            return f"{record.msg} {record.args}"

    def _redact(self, text: str) -> str:
        for secret in self._secrets:
            text = text.replace(secret, REDACTION_PLACEHOLDER)
        return text


class StructuredLogger:
    """Обёртка над ``logging.Logger``: ``logger.info("event", key=value)``.

    Реализует порт ``JsonLoggerPort`` домена.
    """

    def __init__(self, logger: logging.Logger) -> None:
        self._logger = logger

    def debug(self, event: str, **fields: Any) -> None:
        self._logger.debug(event, extra=fields)

    def info(self, event: str, **fields: Any) -> None:
        self._logger.info(event, extra=fields)

    def warning(self, event: str, **fields: Any) -> None:
        self._logger.warning(event, extra=fields)

    def error(self, event: str, **fields: Any) -> None:
        self._logger.error(event, extra=fields)

    def exception(self, event: str, **fields: Any) -> None:
        """ERROR с трассировкой текущего исключения."""
        self._logger.exception(event, extra=fields)


def _extra_fields(record: logging.LogRecord) -> dict[str, Any]:
    """Извлекает поля, переданные через ``extra=...``."""
    return {
        key: value
        for key, value in record.__dict__.items()
        if key not in RESERVED_LOG_RECORD_KEYS
    }


def configure_logging(
    level: str,
    secrets: tuple[str, ...] = (),
) -> None:
    """Настраивает корневой логгер на JSON-вывод в stdout.

    Args:
        level: Уровень логирования из ``LOG_LEVEL``.
        secrets: Значения, подлежащие маскировке.
    """
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    handler.addFilter(SanitizingFilter(secrets))

    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(getattr(logging, level.upper(), logging.INFO))

    # httpx на INFO печатает URL, включая query — для сверки это шум.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)


def get_logger(name: str) -> StructuredLogger:
    """Возвращает структурный логгер с указанным именем."""
    return StructuredLogger(logging.getLogger(name))
