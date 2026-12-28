"""
Unit-тесты VectorizeDocumentUseCase: порядок операций и определение doc_kind.

Проверяют гарантию из services/docs/SYNC_CONTRACT.md §6: удаление прежних
чанков происходит ОДИН раз перед вставкой, а не внутри батчевого save_all.
Если бы удаление стояло внутри save_all, второй батч стирал бы первый.
"""

from unittest.mock import AsyncMock, MagicMock

import pytest

from app.application.dto.requests import VectorizeDocumentRequest
from app.application.use_cases.vectorize_document_use_case import (
    VectorizeDocumentUseCase,
    _resolve_doc_kind,
)


class TestResolveDocKind:
    """Тесты определения типа документа для журнала."""

    def test_explicit_doc_kind_wins(self):
        """Явный doc_kind из метаданных имеет приоритет."""
        assert _resolve_doc_kind({"doc_kind": "outgoing_contract"}) == "outgoing_contract"

    def test_unknown_doc_kind_falls_back_to_field_detection(self):
        """Незнакомое значение doc_kind игнорируется — работает разбор по полям."""
        meta = {"doc_kind": "something_else", "decisionMaker": ["uuid"]}
        assert _resolve_doc_kind(meta) == "incoming_correspondence"

    def test_legacy_incoming_detected_by_decision_maker(self):
        """Старые документы без doc_kind: decisionMaker => входящее письмо."""
        assert _resolve_doc_kind({"decisionMaker": ["uuid"]}) == "incoming_correspondence"

    def test_legacy_outgoing_detected_by_delivery_method(self):
        """Старые документы без doc_kind: deliveryMethod => исходящее письмо."""
        assert _resolve_doc_kind({"deliveryMethod": "email"}) == "outgoing_correspondence"

    def test_contract_without_legacy_fields_gets_fallback(self):
        """Договор без doc_kind и без полей-маркеров получает запасной тип."""
        assert _resolve_doc_kind({"contractNumber": "1-2/3"}) == "incoming_correspondence"

    def test_none_metadata_gets_fallback(self):
        """Отсутствие метаданных не роняет определение типа."""
        assert _resolve_doc_kind(None) == "incoming_correspondence"

    def test_non_dict_metadata_gets_fallback(self):
        """Не-словарь в метаданных не роняет определение типа."""
        assert _resolve_doc_kind("не словарь") == "incoming_correspondence"


class TestVectorizeOrdering:
    """Тесты порядка операций внутри векторизации."""

    def _build_use_case(self, chunks, embeddings):
        """Собирает use case с подменёнными зависимостями."""
        chunking = MagicMock()
        chunking.split_iter = MagicMock(return_value=iter(chunks))

        embedding = AsyncMock()
        embedding.embed_batch = AsyncMock(
            side_effect=[embeddings[i : i + 1] for i in range(0, len(embeddings), 1)]
        )

        repository = AsyncMock()
        repository.save_all = AsyncMock(return_value=1)
        repository.delete_by_document_id = AsyncMock(return_value=0)
        repository.mark_indexed = AsyncMock()

        return VectorizeDocumentUseCase(chunking, embedding, repository), repository

    async def test_delete_happens_once_even_with_many_batches(self):
        """Удаление вызывается ровно один раз, сколько бы батчей ни было."""
        # 25 чанков при EMBED_BATCH_SIZE (>1) даёт несколько батчей
        chunks = [f"chunk-{i}" for i in range(25)]
        embeddings = [[0.1, 0.2] for _ in chunks]
        use_case, repository = self._build_use_case(chunks, embeddings)

        request = VectorizeDocumentRequest(
            document_id="doc-123",
            content="текст",
            metadata={"doc_kind": "incoming_contract"},
        )
        await use_case.execute(request)

        repository.delete_by_document_id.assert_awaited_once_with("doc-123")
        assert repository.save_all.await_count >= 1

    async def test_delete_runs_before_any_insert(self):
        """Удаление предшествует первой вставке — иначе чанки затирались бы."""
        order = []

        chunking = MagicMock()
        chunking.split_iter = MagicMock(return_value=iter(["a", "b", "c"]))

        embedding = AsyncMock()
        embedding.embed_batch = AsyncMock(return_value=[[0.1]])

        repository = AsyncMock()

        async def _delete(document_id):
            order.append("delete")
            return 0

        async def _save(rows, batch_size=100):
            order.append("save")
            return len(rows)

        async def _mark(**kwargs):
            order.append("mark")

        repository.delete_by_document_id = AsyncMock(side_effect=_delete)
        repository.save_all = AsyncMock(side_effect=_save)
        repository.mark_indexed = AsyncMock(side_effect=_mark)

        use_case = VectorizeDocumentUseCase(chunking, embedding, repository)
        await use_case.execute(
            VectorizeDocumentRequest(document_id="doc-1", content="текст")
        )

        assert order[0] == "delete", f"delete должен быть первым, получено {order}"
        assert order[-1] == "mark", f"mark_indexed должен быть последним, получено {order}"

    async def test_journal_marked_with_resolved_kind(self):
        """В журнал уезжает определённый doc_kind и число сохранённых чанков."""
        use_case, repository = self._build_use_case(["a", "b"], [[0.1], [0.2]])

        await use_case.execute(
            VectorizeDocumentRequest(
                document_id="doc-9",
                content="текст",
                metadata={"doc_kind": "outgoing_contract"},
            )
        )

        repository.mark_indexed.assert_awaited_once()
        kwargs = repository.mark_indexed.await_args.kwargs
        assert kwargs["document_id"] == "doc-9"
        assert kwargs["doc_kind"] == "outgoing_contract"

    async def test_empty_document_still_marked_indexed(self):
        """Пустой после чанкинга документ журналируется, чтобы не зациклиться."""
        use_case, repository = self._build_use_case([], [])

        result = await use_case.execute(
            VectorizeDocumentRequest(document_id="doc-empty", content="   ")
        )

        assert result.chunks_count == 0
        repository.mark_indexed.assert_awaited_once()
        kwargs = repository.mark_indexed.await_args.kwargs
        assert kwargs["chunks_count"] == 0

    async def test_too_large_text_raises_before_touching_repository(self):
        """Слишком большой текст отвергается ДО удаления чанков."""
        use_case, repository = self._build_use_case([], [])

        with pytest.raises(ValueError):
            await use_case.execute(
                VectorizeDocumentRequest(
                    document_id="doc-big",
                    content="x" * 1_000_001,
                )
            )

        repository.delete_by_document_id.assert_not_awaited()
