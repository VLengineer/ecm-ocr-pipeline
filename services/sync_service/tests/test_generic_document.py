"""
Тесты индексации произвольных документов ELMA (``generic_document``).

Проверяется контракт §1, §5, §9 для пятого приложения
``contract_management/generic_document``:

* приложение и ``doc_kind`` присутствуют в сверке, namespace/code верные;
* ``__status`` у generic-документов не запрашивается (у части записей его нет);
* ``__file`` и остальные поля доезжают до ``task.metadata`` вместе с ``doc_kind``
  и привязками ``project`` / ``deal``;
* при лимите меньше числа приложений generic-документы не голодают за счёт
  ротации порядка обхода;
* документы без ``__file`` уходят в ``skipped``, как и остальные типы.
"""

from __future__ import annotations

from app.application.services.metadata_builder import build_metadata
from app.application.use_cases.sync_documents_use_case import SyncDocumentsUseCase
from app.domain.models.document_ref import (
    DocKind,
    ElmaDocument,
    JournalStatus,
    build_elma_apps,
)
from app.infrastructure.external.elma_client import ElmaClient
from app.core.config import Settings
from tests.doubles import (
    FakeConfig,
    FakeElma,
    FakeUnitOfWorkFactory,
    RecordingLogger,
    build_document,
    build_journal_entry,
)


def _apps() -> dict[str, object]:
    """Приложения сверки по типу документа."""
    return {app.doc_kind.value: app for app in build_elma_apps()}


def _generic_app():
    """Приложение ``generic_document`` из списка сверки."""
    return _apps()[DocKind.GENERIC_DOCUMENT.value]


class TestGenericDocumentApp:
    """Описание приложения и полей generic_document."""

    def test_app_is_registered(self):
        """generic_document входит в список приложений сверки."""
        app = _generic_app()

        assert app.doc_kind is DocKind.GENERIC_DOCUMENT
        assert app.location.namespace == "contract_management"
        assert app.location.code == "generic_document"
        assert app.location.list_path == (
            "/pub/v1/app/contract_management/generic_document/list"
        )

    def test_call_type_follows_prefix_rule(self):
        """call_type = 'fill_rag_' || doc_kind (контракт §4)."""
        assert _generic_app().call_type == "fill_rag_generic_document"

    def test_specific_fields_include_project_and_deal(self):
        """Специфичные поля: привязки к проекту/сделке и описание."""
        fields = _generic_app().specific_fields

        assert "project" in fields
        assert "deal" in fields
        assert "shortTitle" in fields
        assert "description" in fields
        assert "counterparty" in fields

    def test_status_is_not_requested(self):
        """``__status`` не запрашивается: у generic-документов его может не быть."""
        assert "__status" not in _generic_app().specific_fields

    async def test_elma_payload_requests_only_existing_fields(self):
        """Тело list-запроса содержит общие и специфичные поля без ``__status``."""
        client = ElmaClient(Settings(elma_token="test-token"))
        try:
            payload = client._build_payload(_generic_app(), offset=0)
        finally:
            await client.aclose()

        assert payload["active"] is True
        requested = set(payload["fields"])
        assert {"__id", "__name", "__createdAt", "__file", "url"} <= requested
        assert {"shortTitle", "description", "project", "deal", "counterparty"} <= requested
        assert "__status" not in requested


class TestGenericDocumentMetadata:
    """metadata задачи для generic-документа."""

    def test_metadata_has_doc_kind_and_project_bindings(self):
        """В metadata есть doc_kind, project, deal и общие поля."""
        app = _generic_app()
        raw = {
            "__id": "generic-1",
            "__name": "КС-2 Шипилова.xlsx",
            "__createdAt": "2025-06-26T05:53:52Z",
            "__file": ["file-1"],
            "url": None,
            "shortTitle": "КС-2 Шипилова",
            "description": None,
            "project": ["project-1"],
            "deal": [],
            "counterparty": [],
        }
        document = ElmaDocument(document_id="generic-1", app=app, raw=raw)

        metadata = build_metadata(document, app)

        assert metadata["doc_kind"] == "generic_document"
        assert metadata["__id"] == "generic-1"
        assert metadata["__name"] == "КС-2 Шипилова.xlsx"
        assert metadata["__file"] == ["file-1"]
        assert metadata["project"] == ["project-1"]
        assert metadata["deal"] == []
        assert metadata["shortTitle"] == "КС-2 Шипилова"
        assert "__status" not in metadata

    def test_document_without_status_is_indexable(self):
        """Отсутствие ``__status`` не мешает постановке задачи."""
        app = _generic_app()
        raw = {
            "__id": "generic-2",
            "__name": "КС-3.xlsx",
            "__createdAt": "2025-06-26T05:50:56Z",
            "__file": ["file-2"],
            "url": None,
            "project": ["project-1"],
            "deal": [],
        }
        document = ElmaDocument(document_id="generic-2", app=app, raw=raw)

        assert document.has_file is True
        assert "__status" not in raw


class TestGenericDocumentSync:
    """Сверка и постановка generic-документов в очередь."""

    async def test_generic_document_enqueued_with_file(self):
        """Документ с ``__file`` ставится в очередь с call_type generic."""
        app = _generic_app()
        document = build_document(app, "generic-1", has_file=True)
        factory = FakeUnitOfWorkFactory()
        use_case = SyncDocumentsUseCase(
            elma=FakeElma({"generic_document": [document]}),
            uow_factory=factory,
            config=FakeConfig(max_tasks_per_cycle=100),
            logger=RecordingLogger(),
        )

        result = await use_case.execute()

        assert result.enqueued == 1
        draft = factory.tasks.enqueued[0]
        assert draft.call_type == "fill_rag_generic_document"
        assert draft.document_type == "generic_document"
        assert draft.metadata["doc_kind"] == "generic_document"
        assert draft.metadata["__id"] == "generic-1"
        assert draft.metadata["__file"] == ["file-generic-1"]

    async def test_generic_document_without_file_goes_to_skipped(self):
        """Документ без ``__file`` помечается ``skipped``/``no_file``."""
        app = _generic_app()
        document = build_document(app, "generic-no-file", has_file=False)
        factory = FakeUnitOfWorkFactory()
        use_case = SyncDocumentsUseCase(
            elma=FakeElma({"generic_document": [document]}),
            uow_factory=factory,
            config=FakeConfig(max_tasks_per_cycle=100),
            logger=RecordingLogger(),
        )

        result = await use_case.execute()

        assert result.skipped_no_file == 1
        assert result.enqueued == 0
        skipped = factory.journal_write.skipped
        assert len(skipped) == 1
        document_id, doc_kind, reason = skipped[0]
        assert (document_id, doc_kind) == ("generic-no-file", "generic_document")
        assert reason.value == "no_file"

    async def test_indexed_generic_document_is_not_requeued(self):
        """``status='indexed'`` в журнале исключает повторную постановку."""
        app = _generic_app()
        document = build_document(app, "generic-indexed", has_file=True)
        entries = {
            "generic-indexed": build_journal_entry(
                "generic-indexed",
                "generic_document",
                JournalStatus.INDEXED,
            )
        }
        factory = FakeUnitOfWorkFactory(entries)
        use_case = SyncDocumentsUseCase(
            elma=FakeElma({"generic_document": [document]}),
            uow_factory=factory,
            config=FakeConfig(),
            logger=RecordingLogger(),
        )

        result = await use_case.execute()

        assert result.already_indexed == 1
        assert result.enqueued == 0


class TestGenericDocumentFairness:
    """При малом лимите generic-документы не должны голодать."""

    async def test_generic_reaches_queue_when_limit_below_app_count(self):
        """Лимит 1 (меньше числа приложений) с ротацией обхода отдаёт слот каждому.

        Без ротации ``FairShareSelector`` при лимите меньше числа непустых групп
        всегда брал бы первый проход, и последнее приложение (generic) не
        получало бы ни одного слота.
        """
        documents = {
            app.doc_kind.value: [
                build_document(app, f"{app.doc_kind.value}-0"),
            ]
            for app in build_elma_apps()
        }
        factory = FakeUnitOfWorkFactory()
        use_case = SyncDocumentsUseCase(
            elma=FakeElma(documents),
            uow_factory=factory,
            config=FakeConfig(max_tasks_per_cycle=1),
            logger=RecordingLogger(),
        )

        for _ in range(len(documents)):
            await use_case.execute()

        enqueued_kinds = [draft.document_type for draft in factory.tasks.enqueued]
        assert "generic_document" in enqueued_kinds
        assert set(enqueued_kinds) == set(documents)

    async def test_app_order_rotates_between_cycles(self):
        """Порядок обхода приложений сдвигается на единицу каждый цикл."""
        apps = build_elma_apps()
        factory = FakeUnitOfWorkFactory()
        elma = FakeElma({})
        use_case = SyncDocumentsUseCase(
            elma=elma,
            uow_factory=factory,
            config=FakeConfig(),
            logger=RecordingLogger(),
        )

        await use_case.execute()
        first = list(elma.fetched)
        await use_case.execute()
        second = list(elma.fetched[len(first):])

        assert set(first) == set(second) == {app.doc_kind.value for app in apps}
        assert second == first[1:] + first[:1]
        assert first == [app.doc_kind.value for app in apps]
