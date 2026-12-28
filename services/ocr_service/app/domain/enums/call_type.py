"""CallType enum for task processing types."""

from enum import StrEnum


class CallType(StrEnum):
    """Типы вызовов для обработки документов.

    Значения обязаны совпадать с ``task.call_type`` и с
    ``worker_service.app.schemas.schemas.CallType``: задачи договоров
    (``fill_rag_incoming_contract`` / ``fill_rag_outgoing_contract``) ставит
    sync_service через worker_service, и **callback ``/complete`` читает эту же
    строку обратно**.

    Без двух последних значений ``TaskRepository._to_domain`` падает с
    ``ValueError: '<call_type>' is not a valid CallType`` — задача
    векторизуется, но навсегда остаётся в ``processing`` и блокирует
    последовательную очередь воркера до срабатывания реапера.
    Проверено на живом контуре 2026-12-15.
    """

    OCR = "ocr"
    FILL_RAG_INCOMING_CORRESPONDENCE = "fill_rag_incoming_correspondence"
    FILL_RAG_OUTGOING_CORRESPONDENCE = "fill_rag_outgoing_correspondence"
    FILL_RAG_INCOMING_CONTRACT = "fill_rag_incoming_contract"
    FILL_RAG_OUTGOING_CONTRACT = "fill_rag_outgoing_contract"
    FILL_RAG_GENERIC_DOCUMENT = "fill_rag_generic_document"
