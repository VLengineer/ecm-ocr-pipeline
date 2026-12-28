"""Причины пропуска документа (доменный enum).

Значения попадают в ``document_index_journal.skip_reason`` и обязаны совпадать
с ``sync_service.app.domain.models.document_ref.SkipReason``: сверка читает эту
же строку, чтобы не ставить документ в очередь повторно.
"""

from enum import StrEnum


class SkipReason(StrEnum):
    """Причина, по которой документ не индексируется."""

    #: В ``__file`` лежит архив (zip, rar, 7z) или медиафайл: это не документ.
    UNSUPPORTED_CONTAINER = "unsupported_container"
