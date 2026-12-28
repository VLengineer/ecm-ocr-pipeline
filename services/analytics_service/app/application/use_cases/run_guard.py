"""Общие проверки прогона для use case аналитики."""

from __future__ import annotations

from app.domain.errors import ConflictError, NotFoundError
from app.domain.models.analytics import RunInfo

#: Статусы, в которых прогон ещё можно дописывать (summary/complete/fail).
ACTIVE_STATUSES: frozenset[str] = frozenset({"prepared", "in_progress"})


def ensure_run_active(run: RunInfo, action: str) -> None:
    """409, если прогон уже завершён (completed/failed).

    ``action`` используется в тексте ошибки для понятности.
    """
    if run.status not in ACTIVE_STATUSES:
        raise ConflictError(
            f"run is not active (status={run.status}), cannot {action}",
        )


def require_run(run: RunInfo | None, run_id: str) -> RunInfo:
    """404, если прогон не найден."""
    if run is None:
        raise NotFoundError(f"run {run_id} not found")
    return run
