"""Схемы входных данных webhook-ов и ответов мока n8n.

Тела webhook-ов у разных call_type разные (см. ``worker_service/app/schemas``
и ``ocr_service/app/infrastructure/external/n8n_client.py``), поэтому вход
описан одним разрешающим (``extra="allow"``) конвертом: мок не должен падать
на поле, которое добавит новая версия сервиса.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class IncomingWebhook(BaseModel):
    """Тело любого webhook-запроса к n8n.

    Известные поля вынесены явно, остальные доступны через :meth:`extra`.
    """

    model_config = ConfigDict(extra="allow", populate_by_name=True)

    task_id: str | None = Field(default=None, description="ID задачи из очереди")
    document_id: str | None = Field(default=None, description="ID документа")
    document_type: str | None = Field(default=None, description="Тип документа")
    base64_document: list[str] = Field(
        default_factory=list,
        description="Страницы документа в base64 (OCR-ветка)",
    )
    document_base64: str | None = Field(
        default=None,
        description="Одна страница в base64 (распознавание через /recognize)",
    )
    run_id: str | None = Field(default=None, description="ID прогона отчёта")
    source: str | None = Field(default=None, description="Источник ручного refresh")

    def extra(self) -> dict[str, Any]:
        """Дополнительные поля запроса (для fill_rag это поля ELMA365)."""
        return dict(self.model_extra or {})

    def value(self, key: str, default: Any = None) -> Any:
        """Значение поля: известного или дополнительного."""
        if key in self.__class__.model_fields:
            field_value = getattr(self, key)
            return default if field_value is None else field_value
        return self.extra().get(key, default)


class RecognitionResponse(BaseModel):
    """Ответ на ``POST /webhook/recognize_document``.

    ``ocr_service`` читает ровно поле ``raw_text`` и без него отвечает 400.
    """

    raw_text: str
    document_id: str | None = None
    document_type: str | None = None
    pages: int = 1


class OcrResponse(BaseModel):
    """Ответ на ``POST /webhook/ocr``."""

    status: str
    task_id: str | None = None
    document_id: str | None = None
    pages: int = 0
    raw_text: str
    callback: str = Field(description="Итог callback-а в ocr_service")


class RagResponse(BaseModel):
    """Ответ на ``POST /webhook/fill_rag_*``."""

    status: str
    doc_kind: str
    task_id: str | None = None
    document_id: str | None = None
    chunks_count: int = 0
    summary: str
    callback: str = Field(description="Итог callback-ов в ocr_service")


class CreateDocumentResponse(BaseModel):
    """Ответ на ``POST /webhook/create_elma_document``."""

    status: str
    task_id: str | None = None
    document_id: str | None = None
    created_record_id: str


class ReportResponse(BaseModel):
    """Ответ на webhook-и отчётов аналитики."""

    status: str
    workflow: str
    run_id: str | None = None
    source: str | None = None
