"""Маршруты приложений ELMA365: списки, статусы, создание и обновление.

Пути и формы ответов выведены из клиентов сервисов стенда:

* ``sync_service`` — ``POST /pub/v1/app/<ns>/<code>/list`` с телом
  ``{"active", "size", "from", "fields"}``;
* ``analytics_service`` — те же ``list`` плюс ``filter.tf``,
  ``GET .../settings/status``, ``POST .../create``, ``POST .../<id>/update``,
  ``POST /pub/v1/user/list``, ``POST /pub/v1/tasks/list``,
  ``POST /pub/v1/bpm/instance/bytemplate/<ns>/<code>/list``.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Body, Request

from app.config import settings
from app.fixtures import FixtureStore
from app.listing import ListEngine, ListQuery, list_response

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/pub/v1")


def _store(request: Request) -> FixtureStore:
    """Хранилище фикстур из состояния приложения."""
    return request.app.state.store


def _engine(request: Request) -> ListEngine:
    """Движок выдачи списков из состояния приложения."""
    return request.app.state.list_engine


def _app_id(namespace: str, code: str) -> str:
    """Ключ приложения в фикстурах: ``namespace/code``."""
    return f"{namespace}/{code}"


@router.post("/app/{namespace}/{code}/list", summary="Список элементов приложения")
async def list_app_items(
    namespace: str,
    code: str,
    request: Request,
    payload: dict[str, Any] | None = Body(default=None),
) -> dict[str, Any]:
    """Отдаёт страницу элементов приложения в форме ELMA365."""
    app_id = _app_id(namespace, code)
    query = ListQuery.from_payload(payload, max_size=settings.max_page_size)
    records = _store(request).app_items(app_id)
    page, total = _engine(request).execute(records, query)
    logger.info(
        "list %s: отдано=%d, всего=%d, offset=%d, size=%d",
        app_id,
        len(page),
        total,
        query.offset,
        query.size,
    )
    return list_response(page, total)


@router.post("/user/list", summary="Список пользователей")
async def list_users(
    request: Request,
    payload: dict[str, Any] | None = Body(default=None),
) -> dict[str, Any]:
    """Отдаёт страницу пользователей ELMA365."""
    query = ListQuery.from_payload(payload, max_size=settings.max_page_size)
    page, total = _engine(request).execute(_store(request).users(), query)
    return list_response(page, total)


@router.post("/tasks/list", summary="Список задач CRM")
async def list_tasks(
    request: Request,
    payload: dict[str, Any] | None = Body(default=None),
) -> dict[str, Any]:
    """Отдаёт страницу задач по шаблонам (``filter.tf.templateNsAndCode``)."""
    query = ListQuery.from_payload(payload, max_size=settings.max_page_size)
    page, total = _engine(request).execute(_store(request).crm_tasks(), query)
    logger.info("tasks/list: отдано=%d, всего=%d", len(page), total)
    return list_response(page, total)


@router.post(
    "/bpm/instance/bytemplate/{namespace}/{code}/list",
    summary="Список экземпляров процесса по шаблону",
)
async def list_process_instances(
    namespace: str,
    code: str,
    request: Request,
    payload: dict[str, Any] | None = Body(default=None),
) -> dict[str, Any]:
    """Отдаёт страницу экземпляров процесса.

    ``analytics_service`` запрашивает этот список без ``fields``: у
    экземпляров процесса часть полей не существует, и запрос ``fields``
    обнулял бы выдачу на настоящем ELMA365.
    """
    app_id = _app_id(namespace, code)
    query = ListQuery.from_payload(payload, max_size=settings.max_page_size)
    records = _store(request).process_instances(app_id)
    page, total = _engine(request).execute(records, query)
    logger.info("bytemplate %s: отдано=%d, всего=%d", app_id, len(page), total)
    return list_response(page, total)


@router.get("/app/{namespace}/{code}/settings/status", summary="Статусы приложения")
async def app_statuses(namespace: str, code: str, request: Request) -> dict[str, Any]:
    """Отдаёт ``statusItems`` — соответствие числового статуса и названия."""
    app_id = _app_id(namespace, code)
    return {"success": True, "statusItems": _store(request).statuses(app_id)}


@router.post("/app/{namespace}/{code}/create", summary="Создать элемент приложения")
async def create_app_item(
    namespace: str,
    code: str,
    request: Request,
    payload: dict[str, Any] | None = Body(default=None),
) -> dict[str, Any]:
    """Создаёт элемент приложения (используется элементом состояния отчёта)."""
    app_id = _app_id(namespace, code)
    context = _context(payload)
    item = _store(request).create_item(app_id, context)
    logger.info("create %s: элемент %s", app_id, item.get("__id"))
    return {"success": True, "item": item}


@router.post(
    "/app/{namespace}/{code}/{element_id}/update",
    summary="Обновить элемент приложения",
)
async def update_app_item(
    namespace: str,
    code: str,
    element_id: str,
    request: Request,
    payload: dict[str, Any] | None = Body(default=None),
) -> dict[str, Any]:
    """Обновляет элемент приложения; неизвестный id даёт ``success: false``."""
    app_id = _app_id(namespace, code)
    item = _store(request).update_item(app_id, element_id, _context(payload))
    if item is None:
        logger.warning("update %s: элемент %s не найден", app_id, element_id)
        return {"success": False, "item": None}
    return {"success": True, "item": item}


def _context(payload: dict[str, Any] | None) -> dict[str, Any]:
    """Поля элемента из тела запроса ELMA (``context``)."""
    if not isinstance(payload, dict):
        return {}
    context = payload.get("context")
    if isinstance(context, dict):
        return dict(context)
    return {key: value for key, value in payload.items() if key != "context"}
