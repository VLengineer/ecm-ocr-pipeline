"""
Тесты предохранителя цикла на уровне use case.

Проверяется, что использование справедливого отбора видно снаружи: договоры
попадают в очередь, лимит соблюдается, а метрики цикла остаются правдивыми.
"""

from __future__ import annotations

from app.application.use_cases.sync_documents_use_case import SyncDocumentsUseCase
from app.domain.models.document_ref import (
    JournalStatus,
    build_elma_apps,
)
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


def _documents(counts: dict[str, int]) -> dict[str, list]:
    """Документы по приложениям: ``{doc_kind: количество}``."""
    apps = _apps()
    return {
        kind: [build_document(apps[kind], f"{kind}-{i}") for i in range(count)]
        for kind, count in counts.items()
    }


class TestGuardFairness:
    """Предохранитель не должен морить голодом приложения в хвосте обхода."""

    async def test_contracts_reach_the_queue_under_tight_limit(self):
        """Регрессия наблюдаемого дефекта: при лимите 500 договоры попадают в цикл.

        На контуре отбор срезом давал 500 входящих писем и 0 договоров.
        """
        documents = _documents(
            {
                "incoming_correspondence": 1580,
                "outgoing_correspondence": 1089,
                "incoming_contract": 265,
                "outgoing_contract": 231,
            }
        )
        factory = FakeUnitOfWorkFactory()
        use_case = SyncDocumentsUseCase(
            elma=FakeElma(documents),
            uow_factory=factory,
            config=FakeConfig(max_tasks_per_cycle=500),
            logger=RecordingLogger(),
        )

        result = await use_case.execute()

        enqueued_kinds = {draft.document_type for draft in factory.tasks.enqueued}
        assert "incoming_contract" in enqueued_kinds
        assert "outgoing_contract" in enqueued_kinds
        assert result.enqueued == 500
        assert result.limit_reached is True

    async def test_limit_is_not_exceeded(self):
        """Предохранитель остаётся жёстким: больше лимита задач не ставится."""
        documents = _documents(
            {"incoming_correspondence": 100, "incoming_contract": 100}
        )
        factory = FakeUnitOfWorkFactory()
        use_case = SyncDocumentsUseCase(
            elma=FakeElma(documents),
            uow_factory=factory,
            config=FakeConfig(max_tasks_per_cycle=7),
            logger=RecordingLogger(),
        )

        result = await use_case.execute()

        assert result.enqueued == 7
        assert len(factory.tasks.enqueued) == 7

    async def test_no_guard_when_under_limit(self):
        """Если документов меньше лимита, отбор не вмешивается."""
        documents = _documents(
            {"incoming_correspondence": 3, "incoming_contract": 2}
        )
        factory = FakeUnitOfWorkFactory()
        use_case = SyncDocumentsUseCase(
            elma=FakeElma(documents),
            uow_factory=factory,
            config=FakeConfig(max_tasks_per_cycle=100),
            logger=RecordingLogger(),
        )

        result = await use_case.execute()

        assert result.enqueued == 5
        assert result.limit_reached is False

    async def test_nothing_is_lost_between_cycles(self):
        """Отложенные документы возвращаются в следующем цикле.

        Справедливый отбор не должен «съедать» документы: со временем очередь
        отдаёт все документы без пропусков и дублей.

        Между циклами эмулируется полный проход воркера: задача завершается,
        а документ помечается ``indexed`` в журнале (так делает ``ocr_service``
        после записи чанков). Без второй части документ законно возвращался бы
        в очередь повторно — не потому, что его потеряли, а потому, что он ещё
        не проиндексирован.
        """
        counts = {"incoming_correspondence": 30, "incoming_contract": 10}
        documents = _documents(counts)
        total = sum(counts.values())
        kinds = {kind: [f"{kind}-{i}" for i in range(n)] for kind, n in counts.items()}

        factory = FakeUnitOfWorkFactory()
        config = FakeConfig(max_tasks_per_cycle=12)
        use_case = SyncDocumentsUseCase(
            elma=FakeElma(documents),
            uow_factory=factory,
            config=config,
            logger=RecordingLogger(),
        )

        produced: list[str] = []
        for _ in range(10):
            already = len(factory.tasks.enqueued)
            await use_case.execute()
            fresh = factory.tasks.enqueued[already:]
            produced.extend(d.document_id for d in fresh)

            # Воркер разобрал очередь и проиндексировал документы.
            for draft in fresh:
                factory.tasks.complete(draft.document_id)
                factory.journal_read.put(
                    build_journal_entry(
                        draft.document_id,
                        draft.document_type,
                        JournalStatus.INDEXED,
                    )
                )
            if len(produced) >= total:
                break

        assert len(produced) == len(set(produced)), "дубликаты между циклами"
        assert len(produced) == total, "часть документов потеряна между циклами"
        assert set(produced) == set().union(*kinds.values())


class TestGuardMetrics:
    """Метрики цикла описывают произошедшее."""

    async def test_limit_reached_flag_and_sample_are_reported(self):
        """Флаг лимита выставлен, а в логе есть выборка отложенных."""
        documents = _documents(
            {"incoming_correspondence": 50, "incoming_contract": 50}
        )
        logger = RecordingLogger()
        use_case = SyncDocumentsUseCase(
            elma=FakeElma(documents),
            uow_factory=FakeUnitOfWorkFactory(),
            config=FakeConfig(max_tasks_per_cycle=10),
            logger=logger,
        )

        result = await use_case.execute()

        assert result.limit_reached is True
        warned = logger.find("sync_limit_reached")
        assert warned is not None
        assert warned["limit"] == 10
        assert warned["pending"] == 100
        assert warned["deferred"] == 90
        assert len(warned["deferred_sample"]) == 20

    async def test_deferred_are_not_marked_in_journal(self):
        """Отложенные документы не получают строку в журнале.

        Если бы они получали ``pending``, следующий цикл счёл бы их
        «уже в работе» (см. ``insert_task_statement``) и документ завис бы
        навсегда, не попав ни в очередь, ни в вектор.
        """
        documents = _documents(
            {"incoming_correspondence": 50, "incoming_contract": 50}
        )
        factory = FakeUnitOfWorkFactory()
        use_case = SyncDocumentsUseCase(
            elma=FakeElma(documents),
            uow_factory=factory,
            config=FakeConfig(max_tasks_per_cycle=10),
            logger=RecordingLogger(),
        )

        await use_case.execute()

        assert len(factory.journal_write.pending) == 10


class TestClassification:
    """Классификация относительно журнала (контракт §3, §7)."""

    async def test_indexed_documents_are_skipped(self):
        """Документ со ``status='indexed'`` повторно не ставится."""
        documents = _documents({"incoming_correspondence": 3})
        entries = {
            "incoming_correspondence-0": build_journal_entry(
                "incoming_correspondence-0",
                "incoming_correspondence",
                JournalStatus.INDEXED,
            )
        }
        factory = FakeUnitOfWorkFactory(entries)
        use_case = SyncDocumentsUseCase(
            elma=FakeElma(documents),
            uow_factory=factory,
            config=FakeConfig(),
            logger=RecordingLogger(),
        )

        result = await use_case.execute()

        assert result.already_indexed == 1
        assert result.enqueued == 2
        assert "incoming_correspondence-0" not in {
            d.document_id for d in factory.tasks.enqueued
        }

    async def test_exhausted_failed_documents_are_excluded(self):
        """``failed`` с исчерпанными attempts исключается из сверки."""
        documents = _documents({"incoming_contract": 2})
        entries = {
            "incoming_contract-0": build_journal_entry(
                "incoming_contract-0",
                "incoming_contract",
                JournalStatus.FAILED,
                attempts=3,
            )
        }
        factory = FakeUnitOfWorkFactory(entries)
        use_case = SyncDocumentsUseCase(
            elma=FakeElma(documents),
            uow_factory=factory,
            config=FakeConfig(max_attempts=3),
            logger=RecordingLogger(),
        )

        result = await use_case.execute()

        assert result.excluded_failed == 1
        assert result.enqueued == 1

    async def test_document_without_file_goes_to_skipped(self):
        """Документ без ``__file`` помечается ``skipped``, задача не ставится."""
        app = _apps()["outgoing_contract"]
        documents = {"outgoing_contract": [build_document(app, "no-file", has_file=False)]}
        factory = FakeUnitOfWorkFactory()
        use_case = SyncDocumentsUseCase(
            elma=FakeElma(documents),
            uow_factory=factory,
            config=FakeConfig(),
            logger=RecordingLogger(),
        )

        result = await use_case.execute()

        assert result.skipped_no_file == 1
        assert result.enqueued == 0
        assert len(factory.journal_write.skipped) == 1

    async def test_skipped_document_with_file_is_not_enqueued(self):
        """``skipped`` при наличии файла — тоже решение: архив или медиафайл.

        Регрессия: пропуск учитывался только для документов без ``__file``,
        поэтому неподдерживаемый контейнер (в ELMA у него есть файл) каждую
        ночь возвращался в очередь и снова падал.
        """
        documents = _documents({"generic_document": 2})
        entries = {
            "generic_document-0": build_journal_entry(
                "generic_document-0",
                "generic_document",
                JournalStatus.SKIPPED,
            )
        }
        factory = FakeUnitOfWorkFactory(entries)
        use_case = SyncDocumentsUseCase(
            elma=FakeElma(documents),
            uow_factory=factory,
            config=FakeConfig(),
            logger=RecordingLogger(),
        )

        result = await use_case.execute()

        assert result.enqueued == 1
        assert "generic_document-0" not in {
            document.document_id for document in factory.tasks.enqueued
        }
