"""Тесты маскировки секретов в структурном логировании."""

from __future__ import annotations

import json
import logging

from app.core.logging import JsonFormatter, REDACTION_PLACEHOLDER, SanitizingFilter

SECRET = "super-secret-token-value"


def _filtered_record(
    msg: str,
    *args: object,
    exc_info: tuple | None = None,
    **extra: object,
) -> logging.LogRecord:
    """Создаёт запись лога и прогоняет её через ``SanitizingFilter``."""
    record = logging.LogRecord(
        name="test",
        level=logging.WARNING,
        pathname=__file__,
        lineno=1,
        msg=msg,
        args=args,
        exc_info=exc_info,
    )
    for key, value in extra.items():
        setattr(record, key, value)
    SanitizingFilter((SECRET,)).filter(record)
    return record


class TestSanitizingFilter:
    """Секреты не попадают в лог ни в сообщении, ни в аргументах, ни в traceback."""

    def test_masks_secret_in_percent_args(self):
        """Секрет в ``%``-аргументе маскируется до ``getMessage()``."""
        record = _filtered_record("failed for %s", f"token={SECRET}")
        assert SECRET not in record.getMessage()
        assert REDACTION_PLACEHOLDER in record.getMessage()

    def test_masks_secret_in_exception_text(self):
        """Секрет в тексте исключения маскируется в отформатированной трассировке."""
        try:
            raise RuntimeError(f"boom {SECRET}")
        except RuntimeError:
            import sys

            record = _filtered_record(
                "operation failed",
                exc_info=sys.exc_info(),
            )
        formatted = JsonFormatter().format(record)
        assert SECRET not in formatted
        assert REDACTION_PLACEHOLDER in formatted

    def test_masks_secret_in_extra_fields_and_json(self):
        """Секрет в extra-поле маскируется; ключи-секреты заменяются целиком."""
        record = _filtered_record(
            "event",
            note=f"value {SECRET}",
            token="another-token",
        )
        payload = {
            "event": record.getMessage(),
            "note": getattr(record, "note"),
            "token": getattr(record, "token"),
        }
        dumped = json.dumps(payload)
        assert SECRET not in dumped
        assert "another-token" not in dumped
        assert payload["token"] == REDACTION_PLACEHOLDER
