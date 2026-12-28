"""Маршруты «устаревших» списков ``ocr_service``.

``ocr_service`` ходит в ELMA365 не по ``/pub/v1/app/...``, а по двум путям из
своей конфигурации: ``ELMA_LIST_PATH`` и ``ELMA_OUTGOING_LIST_PATH``. Тело
запроса у него своё (``{"active": true, "size": 2000}`` без ``from``), а ответ
он разбирает тем же ``_extract_items``: подходят ``{"result": {"result": [...]}}``,
``{"result": [...]}``, ``{"items": [...]}`` и голый массив.

Мок отдаёт те же элементы, что и приложения канцелярии, включая подставленный
``url``: без него ``ocr_service`` отказывается создавать задачу по входящему
документу.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Body, Request

from app.config import settings
from app.fixtures import LEGACY_INCOMING_APP, LEGACY_OUTGOING_APP, FixtureStore
from app.listing import ListEngine, ListQuery, list_response

logger = logging.getLogger(__name__)

router = APIRouter()


def _store(request: Request) -> FixtureStore:
    """Хранилище фикстур из состояния приложения."""
    return request.app.state.store


def _engine(request: Request) -> ListEngine:
    """Движок выдачи списков из состояния приложения."""
    return request.app.state.list_engine


@router.post(settings.legacy_incoming_path, summary="Список входящих документов")
async def legacy_incoming(
    request: Request,
    payload: dict[str, Any] | None = Body(default=None),
) -> dict[str, Any]:
    """Список входящих для ``ocr_service``."""
    return _legacy_list(request, LEGACY_INCOMING_APP, payload, "входящих")


@router.post(settings.legacy_outgoing_path, summary="Список исходящих документов")
async def legacy_outgoing(
    request: Request,
    payload: dict[str, Any] | None = Body(default=None),
) -> dict[str, Any]:
    """Список исходящих для ``ocr_service``."""
    return _legacy_list(request, LEGACY_OUTGOING_APP, payload, "исходящих")


def _legacy_list(
    request: Request,
    app_id: str,
    payload: dict[str, Any] | None,
    label: str,
) -> dict[str, Any]:
    """Общая реализация обоих списков."""
    query = ListQuery.from_payload(payload, max_size=settings.max_page_size)
    records = _store(request).app_items(app_id)
    page, total = _engine(request).execute(records, query)
    logger.info("legacy %s: отдано=%d, всего=%d", label, len(page), total)
    return list_response(page, total)
