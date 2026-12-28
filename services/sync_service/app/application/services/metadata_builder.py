"""
Сборка ``task.metadata`` по контракту §5.

Чистая функция без побочных эффектов: её удобно тестировать без БД и сети.
"""

from __future__ import annotations

from typing import Any, Mapping

from app.domain.models.document_ref import (
    COMMON_ELMA_FIELDS,
    DOC_KIND_METADATA_KEY,
    ElmaApp,
    ElmaDocument,
    TaskDraft,
)

def build_metadata(document: ElmaDocument, app: ElmaApp) -> dict[str, Any]:
    """Собирает ``metadata`` задачи для документа.

    Правила контракта §5:
      * общие поля — ``__id``, ``__name``, ``__createdAt``, ``__file``, ``url``;
      * ``doc_kind`` пишется ВСЕМ документам (без него договоры неотличимы
        от исходящих писем в поиске);
      * специфичные поля приложения добавляются поверх.
        У ``generic_document`` это ``shortTitle``, ``description``, ``project``,
        ``deal``, ``counterparty``: привязки к проекту и сделке нужны отчёту по
        проектам, чтобы найти документ в векторе по ``document_id = __id``.
        Поле ``__status`` у generic-документов не запрашивается и в metadata не
        попадает: у части записей его нет (``null``), а сверке оно не нужно.

    Значения берутся из ``document.raw`` как есть: ELMA365 возвращает и
    скаляры, и массивы UUID (см. ``app/schemas/schemas.py`` worker_service,
    который принимает оба варианта). Нормализация — не задача сверки, иначе
    метаданные новых задач отличались бы от уже проиндексированных.
    """
    metadata: dict[str, Any] = {}
    for field_name in COMMON_ELMA_FIELDS:
        metadata[field_name] = document.raw.get(field_name)
    metadata[DOC_KIND_METADATA_KEY] = app.doc_kind.value
    for field_name in app.specific_fields:
        metadata[field_name] = document.raw.get(field_name)
    return metadata


def build_task_draft(
    document: ElmaDocument,
    app: ElmaApp,
    state: str,
) -> TaskDraft:
    """Собирает черновик задачи для очереди ``task`` (контракт §4).

    ``call_type`` формируется правилом ``'fill_rag_' || doc_kind``;
    ``document_type`` = тот же ``doc_kind`` (прямое указание задания).
    """
    return TaskDraft(
        document_id=document.document_id,
        call_type=app.call_type,
        document_type=app.doc_kind.value,
        state=state,
        metadata=build_metadata(document, app),
    )


def missing_common_fields(raw: Mapping[str, Any]) -> tuple[str, ...]:
    """Возвращает общие поля, которых нет в ответе ELMA365.

    Поле может отсутствовать, если в ``fields`` попало несуществующее имя:
    ELMA365 в этом случае отвечает ``success: true`` и пустой выдачей
    (см. документацию ELMA365 API). Используется для диагностического лога.
    """
    return tuple(field for field in COMMON_ELMA_FIELDS if field not in raw)
