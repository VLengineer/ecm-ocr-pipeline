"""Диагностические маршруты мока ELMA365.

Маршруты нужны человеку, который проверяет стенд вручную: по ним видно, какие
фикстуры загрузились и куда мок подставляет ссылки. В настоящем ELMA365 таких
маршрутов нет, поэтому они вынесены в отдельный модуль и не смешиваются с
воспроизводимым контрактом ``/pub/v1``.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request

from app.config import settings
from app.fixtures import CLOSED_REPORT_STATE_APP, FixtureStore

router = APIRouter(tags=["Diagnostics"])


@router.get("/api/_stats", summary="Состав фикстур и настройки мока")
async def fixture_stats(request: Request) -> dict[str, Any]:
    """Показывает, сколько элементов в каждом приложении и куда ведут ссылки."""
    store: FixtureStore = request.app.state.store
    return {
        "apps": store.known_apps(),
        "files": len(store.file_records()),
        "closed_report_state_app": CLOSED_REPORT_STATE_APP,
        "legacy_incoming_path": settings.legacy_incoming_path,
        "legacy_outgoing_path": settings.legacy_outgoing_path,
        "public_base_url": settings.public_base,
        "file_download_url_template": f"{settings.public_base}/files/{{file_id}}",
    }
