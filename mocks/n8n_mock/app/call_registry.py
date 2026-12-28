"""Журнал принятых webhook-вызовов.

Нужен для демонстрации: по нему видно, что конвейер действительно дошёл до
n8n. Это диагностика мока, а не часть контракта n8n — в настоящем n8n такого
маршрута нет.
"""

from __future__ import annotations

import threading
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any


@dataclass(frozen=True)
class CallRecord:
    """Один принятый вызов."""

    received_at: str
    path: str
    kind: str
    task_id: str | None
    document_id: str | None
    outcome: str
    details: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        """Представление для JSON."""
        return {
            "received_at": self.received_at,
            "path": self.path,
            "kind": self.kind,
            "task_id": self.task_id,
            "document_id": self.document_id,
            "outcome": self.outcome,
            "details": self.details,
        }


class CallRegistry:
    """Хранит последние ``max_records`` вызовов."""

    def __init__(self, max_records: int) -> None:
        self._records: deque[CallRecord] = deque(maxlen=max_records)
        self._lock = threading.Lock()

    def record(
        self,
        *,
        path: str,
        kind: str,
        task_id: str | None,
        document_id: str | None,
        outcome: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        """Добавляет запись о вызове."""
        entry = CallRecord(
            received_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            path=path,
            kind=kind,
            task_id=task_id,
            document_id=document_id,
            outcome=outcome,
            details=details or {},
        )
        with self._lock:
            self._records.append(entry)

    def recent(self, limit: int) -> list[dict[str, Any]]:
        """Последние вызовы, новые первыми."""
        with self._lock:
            items = list(self._records)[-limit:]
        return [item.as_dict() for item in reversed(items)]

    def counts(self) -> dict[str, int]:
        """Сколько вызовов пришло по каждому виду."""
        with self._lock:
            items = list(self._records)
        result: dict[str, int] = {}
        for item in items:
            result[item.kind] = result.get(item.kind, 0) + 1
        return result
