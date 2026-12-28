"""Маршруты файлового диска ELMA365.

Контракт выведен из клиентов сервисов:

* ``GET /pub/v1/disk/file/{file_id}`` → ``{"file": {...}}``
  (``ElmaAnalyticsClient.fetch_file_meta``, ``ElmaBudgetFileClient``);
* ``GET /pub/v1/disk/file/{file_id}/get-link`` → ``{"Link": "<url>"}``
  (``fetch_file_link``);
* сам файл отдаётся по адресу из ``Link`` и из поля ``url`` документов.

Файл скачивается двумя способами: ``ocr_service`` — POST-запросом,
``analytics_service`` — GET. Оба обязаны работать, поэтому маршрут
``/files/{file_id}`` зарегистрирован на оба метода.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, HTTPException, Request, Response, status

from app.file_store import FileStore

logger = logging.getLogger(__name__)

router = APIRouter()

#: Код ответа, когда файла нет в реестре фикстур.
NOT_FOUND_DETAIL = "File not found"


def _files(request: Request) -> FileStore:
    """Хранилище файлов из состояния приложения."""
    return request.app.state.files


def _content_response(content, request: Request) -> Response:
    """Ответ с содержимым файла и корректным медиатипом."""
    return Response(
        content=content.content,
        media_type=content.media_type,
        headers={"Content-Disposition": f'attachment; filename="{content.name}"'},
    )


@router.get("/pub/v1/disk/file/{file_id}", summary="Метаданные файла")
async def file_meta(file_id: str, request: Request) -> dict[str, object]:
    """Отдаёт метаданные файла в форме ELMA365."""
    meta = _files(request).meta(file_id)
    if meta is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=NOT_FOUND_DETAIL,
        )
    return {"success": True, "file": meta}


@router.get("/pub/v1/disk/file/{file_id}/get-link", summary="Ссылка на скачивание")
async def file_link(file_id: str, request: Request) -> dict[str, object]:
    """Отдаёт presigned-ссылку в форме ELMA365 (ключ ``Link``)."""
    files = _files(request)
    if files.meta(file_id) is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=NOT_FOUND_DETAIL,
        )
    return {"success": True, "Link": files.link(file_id)}


@router.get("/files/{file_id}", summary="Скачать файл (GET)")
async def download_file_get(file_id: str, request: Request) -> Response:
    """Скачивание файла GET-запросом (так делает ``analytics_service``)."""
    return _download(file_id, request)


@router.post("/files/{file_id}", summary="Скачать файл (POST)")
async def download_file_post(file_id: str, request: Request) -> Response:
    """Скачивание файла POST-запросом (так делает ``ocr_service``)."""
    return _download(file_id, request)


def _download(file_id: str, request: Request) -> Response:
    """Общая реализация скачивания для обоих методов."""
    content = _files(request).read(file_id)
    if content is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=NOT_FOUND_DETAIL,
        )
    logger.info("Отдан файл %s (%d байт)", file_id, len(content.content))
    return _content_response(content, request)
