"""
Тесты индексации generic-документов в ocr_service.

Проверяется:
* ``CallType.FILL_RAG_GENERIC_DOCUMENT`` присутствует в доменном и схемном
  перечислениях и равен ``fill_rag_generic_document``;
* ``_resolve_doc_kind`` принимает ``doc_kind="generic_document"`` из metadata
  и пишет его в журнал ``document_index_journal``.
"""

from __future__ import annotations

from app.application.use_cases.vectorize_document_use_case import _resolve_doc_kind
from app.domain.enums.call_type import CallType as DomainCallType
from app.presentation.schemas.schemas import CallType as SchemaCallType


class TestGenericCallType:
    """CallType для generic-документов."""

    def test_generic_call_type_value(self):
        """Значение совпадает с правилом fill_rag_<doc_kind>."""
        assert DomainCallType.FILL_RAG_GENERIC_DOCUMENT == "fill_rag_generic_document"
        assert SchemaCallType.FILL_RAG_GENERIC_DOCUMENT == "fill_rag_generic_document"

    def test_generic_call_type_is_valid_domain_member(self):
        """Строка из БД разбирается доменным перечислением (callback /complete)."""
        assert DomainCallType("fill_rag_generic_document") is (
            DomainCallType.FILL_RAG_GENERIC_DOCUMENT
        )


class TestGenericDocKindResolution:
    """Определение doc_kind для журнала векторизации."""

    def test_explicit_generic_document_is_accepted(self):
        """Явный doc_kind=generic_document сохраняется в журнале."""
        assert _resolve_doc_kind({"doc_kind": "generic_document"}) == "generic_document"

    def test_generic_metadata_with_project_and_deal(self):
        """Привязки project/deal не мешают явному doc_kind."""
        metadata = {
            "doc_kind": "generic_document",
            "__id": "generic-1",
            "__name": "КС-2.xlsx",
            "project": ["project-1"],
            "deal": [],
        }
        assert _resolve_doc_kind(metadata) == "generic_document"
