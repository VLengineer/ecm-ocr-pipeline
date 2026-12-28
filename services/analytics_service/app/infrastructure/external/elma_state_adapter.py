"""Адаптер состояния отчёта в системном приложении ELMA (``ClosedStatePort``).

Сервис владеет единственным элементом состояния в приложении
``system_repositories/closed_deals_report``: каждое формирование перезаписывает
его. Ошибка записи элемента не должна ломать формирование отчёта — виджет
читает состояние через API сервиса, а элемент в ELMA нужен как видимый в
системном разделе индикатор.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any, Protocol

from app.domain.errors import ExternalServiceError

logger = logging.getLogger(__name__)


class _StateElementWriter(Protocol):
    """Минимальный контракт записи элемента состояния."""

    async def ensure_state_element(
        self,
        namespace: str,
        app_code: str,
        external_id: str,
        context: Mapping[str, Any],
    ) -> str:
        """Создать или обновить элемент состояния."""
        ...


class ElmaClosedStateAdapter:
    """Пишет состояние отчёта в единственный элемент системного приложения."""

    def __init__(
        self,
        *,
        elma: _StateElementWriter,
        namespace: str,
        app_code: str,
        external_id: str,
    ) -> None:
        self._elma = elma
        self._namespace = namespace
        self._app_code = app_code
        self._external_id = external_id

    async def update_state(self, state: Mapping[str, Any]) -> None:
        """Создать или обновить элемент; ошибка логируется, но не бросается."""
        try:
            await self._elma.ensure_state_element(
                self._namespace,
                self._app_code,
                self._external_id,
                dict(state),
            )
        except ExternalServiceError as error:
            logger.warning(
                "closed_report_state_not_written: namespace=%s, app=%s, error=%s",
                self._namespace,
                self._app_code,
                error,
            )
        except Exception as error:  # noqa: BLE001 — состояние не должно ронять отчёт
            logger.warning(
                "closed_report_state_unexpected_error: namespace=%s, app=%s, "
                "error_type=%s, error=%s",
                self._namespace,
                self._app_code,
                type(error).__name__,
                error,
            )


__all__ = ["ElmaClosedStateAdapter"]
