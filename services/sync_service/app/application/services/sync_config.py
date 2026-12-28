"""
Адаптер параметров цикла к порту ``SettingsPort``.

Домену нужны только два числа, и он не должен знать ни имён переменных
окружения (``SYNC_MAX_TASKS_PER_CYCLE``), ни класса ``Settings`` с его DSN
и секретами. Поэтому конфигурация отображается в маленький неизменяемый
объект: use case можно тестировать, задав два поля, без pydantic и окружения.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.core.config import Settings


@dataclass(frozen=True, slots=True)
class SyncCycleConfig:
    """Параметры одного цикла сверки (реализация ``SettingsPort``)."""

    max_tasks_per_cycle: int
    max_attempts: int

    @classmethod
    def from_settings(cls, settings: Settings) -> "SyncCycleConfig":
        """Строит параметры цикла из полной конфигурации сервиса."""
        return cls(
            max_tasks_per_cycle=settings.sync_max_tasks_per_cycle,
            max_attempts=settings.sync_max_attempts,
        )


__all__ = ["SyncCycleConfig"]
