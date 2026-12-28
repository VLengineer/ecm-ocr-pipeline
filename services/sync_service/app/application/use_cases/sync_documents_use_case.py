"""
Use case полной сверки документов ELMA365 с журналом индексации.

Оркестрация одного цикла (контракт §2, §3, §7, §9):

    1. Для каждого приложения (контракт §1) получить ПОЛНЫЙ список ``__id``.
       Порядок обхода приложений ротируется между циклами: при лимите меньше
       числа приложений один и тот же хвост списка иначе голодал бы (см. §9).
    2. Вычесть документы со ``status='indexed'``.
    3. Документы без ``__file`` → журнал ``skipped``/``no_file``, задача не ставится.
    4. Остальные → в одной транзакции на документ: INSERT в ``task`` и
       UPSERT журнала со ``status='pending'``.
    5. Предохранитель ``SYNC_MAX_TASKS_PER_CYCLE``.

Транзакция открывается здесь, на уровне use case. Внешние вызовы (ELMA365)
выполняются ДО открытия транзакций — сети внутри транзакции нет.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from app.application.services.metadata_builder import (
    build_task_draft,
    missing_common_fields,
)
from app.domain.errors import ElmaApiError, PersistenceError, SyncServiceError
from app.domain.models.document_ref import (
    TASK_STATE_WAITING,
    ElmaApp,
    ElmaDocument,
    JournalEntry,
    JournalStatus,
    SkipDecision,
    SkipReason,
    SyncResult,
    build_elma_apps,
)
from app.domain.services.fair_share import FairShareSelector
from app.domain.ports.sync_ports import (
    ElmaDocumentsPort,
    JsonLoggerPort,
    SettingsPort,
    SyncUnitOfWorkFactoryPort,
    SyncUnitOfWorkPort,
)

#: Сколько документов обрабатывается между логами прогресса и коммитами.
BATCH_SIZE = 100

#: Сколько id отложенных предохранителем документов приводится в логе.
TRUNCATED_SAMPLE_SIZE = 20

#: Предел длины текста ошибки в структурном логе.
MAX_ERROR_TEXT_LEN = 500


@dataclass(slots=True)
class _PendingDocument:
    """Решение по документу: поставить задачу либо пометить ``skipped``."""

    document: ElmaDocument
    app: ElmaApp
    skip: SkipDecision | None = None

    @property
    def document_id(self) -> str:
        """ID документа в ELMA365."""
        return self.document.document_id


@dataclass(slots=True)
class _Decisions:
    """Результат классификации документов относительно журнала."""

    pending: list[_PendingDocument]
    already_indexed: int = 0
    already_skipped: int = 0
    excluded_failed: int = 0


@dataclass(slots=True)
class _BatchDelta:
    """Счётчики одного коммита. Применяются к итогу только после успешного commit."""

    enqueued: int = 0
    skipped: int = 0
    already_in_progress: int = 0
    errors: list[str] = field(default_factory=list)


class SyncDocumentsUseCase:
    """Полная сверка ELMA365 → журнал ``document_index_journal`` → очередь ``task``."""

    def __init__(
        self,
        elma: ElmaDocumentsPort,
        uow_factory: SyncUnitOfWorkFactoryPort,
        config: SettingsPort,
        logger: JsonLoggerPort,
        apps: tuple[ElmaApp, ...] | None = None,
    ) -> None:
        """
        Args:
            elma: Адаптер ELMA365 (порт домена).
            uow_factory: Фабрика единиц работы — владеет соединениями с БД.
            config: Параметры цикла (лимит за цикл, порог attempts).
            logger: Структурный логгер.
            apps: Приложения сверки; по умолчанию все из контракта §1.
        """
        self._elma = elma
        self._uow_factory = uow_factory
        self._config = config
        self._logger = logger
        self._apps = apps if apps is not None else build_elma_apps()
        #: Номер цикла: задаёт сдвиг порядка обхода приложений.
        self._cycle_number = 0

    async def execute(self) -> SyncResult:
        """Выполняет один цикл сверки.

        Ошибки внешней системы (``ElmaApiError``) и БД (``PersistenceError``)
        наружу не выбрасываются: они накапливаются в ``SyncResult.errors``,
        чтобы сбой одного приложения или документа не отменял остальные.
        Неожиданное исключение (дефект кода) пробрасывается наверх, где его
        ловит раннер и не даёт фоновому циклу умереть.
        """
        started_at = time.monotonic()
        result = SyncResult()

        apps = self._apps_for_cycle()
        self._cycle_number += 1
        documents = await self._collect_documents(apps, result)
        if not documents:
            self._logger.info("sync_cycle_empty", scanned=dict(result.scanned))
            result.duration_ms = (time.monotonic() - started_at) * 1000
            return result

        journal = await self._read_journal(result)
        if journal is None:
            # Без снимка журнала сверка невозможна: слепая постановка задач
            # породила бы дубли в очереди на неограниченное время.
            self._logger.error("sync_cycle_aborted", reason="journal_unavailable")
            result.duration_ms = (time.monotonic() - started_at) * 1000
            return result

        decisions = self._classify(documents, journal, result)
        result.already_indexed = decisions.already_indexed
        result.excluded_failed = decisions.excluded_failed
        result.excluded_failed_total = decisions.excluded_failed
        result.skipped_no_file_total = sum(
            1 for item in decisions.pending if item.skip is not None
        )

        pending = self._apply_guard(decisions.pending, result)
        await self._apply(pending, result)

        result.duration_ms = (time.monotonic() - started_at) * 1000
        self._logger.info("sync_cycle_finished", **result.as_dict())
        return result

    # ──────────────────────────────────────────────
    # Фаза 1: полный обход ELMA365
    # ──────────────────────────────────────────────

    def _apps_for_cycle(self) -> tuple[ElmaApp, ...]:
        """Порядок обхода приложений для текущего цикла.

        При ``SYNC_MAX_TASKS_PER_CYCLE`` меньше числа приложений
        ``FairShareSelector`` за один проход раздаёт по одному слоту в порядке
        групп, поэтому последнее приложение рискует не попасть в очередь
        никогда. Сдвиг стартовой позиции на единицу каждый цикл гарантирует,
        что за число приложений циклов каждый тип получит слот первым.
        """
        apps = self._apps
        if len(apps) < 2:
            return apps
        shift = self._cycle_number % len(apps)
        return apps[shift:] + apps[:shift]

    async def _collect_documents(
        self,
        apps: tuple[ElmaApp, ...],
        result: SyncResult,
    ) -> list[ElmaDocument]:
        """Обходит все приложения. Сбой одного приложения не отменяет остальные."""
        collected: list[ElmaDocument] = []
        for app in apps:
            try:
                documents = await self._elma.fetch_documents(app)
            except ElmaApiError as error:
                result.scanned[app.doc_kind.value] = 0
                result.errors.append(f"fetch {app.doc_kind.value}: {error}")
                self._logger.error(
                    "sync_elma_fetch_failed",
                    doc_kind=app.doc_kind.value,
                    namespace=app.location.namespace,
                    app_code=app.location.code,
                    error=str(error),
                    status_code=error.status_code,
                )
                continue
            result.scanned[app.doc_kind.value] = len(documents)
            collected.extend(documents)
            self._log_fetch(app, documents)
        return collected

    def _log_fetch(self, app: ElmaApp, documents: list[ElmaDocument]) -> None:
        """Логирует обход приложения и предупреждает о подозрительно пустом ответе."""
        self._logger.info(
            "sync_elma_fetch_done",
            doc_kind=app.doc_kind.value,
            app_code=app.location.code,
            documents=len(documents),
        )
        if not documents:
            # ELMA365 отвечает success:true и пустой выдачей, если в fields
            # попало несуществующее имя — это выглядит как «данных нет».
            self._logger.warning(
                "sync_elma_fetch_empty",
                doc_kind=app.doc_kind.value,
                app_code=app.location.code,
                hint="проверь имена полей fields: неизвестное поле обнуляет выборку",
            )
            return
        missing = missing_common_fields(documents[0].raw)
        if missing:
            self._logger.warning(
                "sync_elma_fields_missing",
                doc_kind=app.doc_kind.value,
                app_code=app.location.code,
                missing_fields=list(missing),
            )

    # ──────────────────────────────────────────────
    # Фаза 2: сверка с журналом
    # ──────────────────────────────────────────────

    async def _read_journal(self, result: SyncResult) -> dict[str, JournalEntry] | None:
        """Читает журнал целиком в отдельной короткой сессии.

        Полная выборка дешевле, чем передача нескольких тысяч id в SQL, и не требует
        параметризации списка: журнал ограничен числом документов контура.
        Возвращает ``None``, если журнал недоступен.
        """
        try:
            async with self._uow_factory.create() as uow:
                entries = list(await uow.journal_read.list_entries())
        except PersistenceError as error:
            result.errors.append(f"journal_read: {error}")
            self._logger.error("sync_journal_read_failed", error=str(error))
            return None

        self._logger.info("sync_journal_loaded", journal_rows=len(entries))
        return {entry.document_id: entry for entry in entries}

    def _classify(
        self,
        documents: list[ElmaDocument],
        journal: dict[str, JournalEntry],
        result: SyncResult,
    ) -> _Decisions:
        """Делит документы на «в очередь» и «skipped», считая отсеянные.

        Правила (контракт §3, §7):

        * ``status='indexed'`` → документ уже в RAG, не трогаем;
        * ``status='skipped'`` → пропуск зафиксирован (нет файла или
          неподдерживаемый контейнер), повторно не ставим;
        * ``status='failed'`` и ``attempts >= max_attempts`` → исключается
          из сверки до ручного разбора;
        * нет ``__file`` → ``skipped``/``no_file``;
        * всё остальное (включая ``pending`` и ``failed`` с attempts < 3) →
          задача в ``task`` + журнал ``pending``.
        """
        decisions = _Decisions(pending=[])
        exclude_attempts = self._config.max_attempts

        for document in documents:
            entry = journal.get(document.document_id)
            if entry is None:
                decisions.pending.append(self._decide(document, None))
                continue
            if entry.is_indexed:
                decisions.already_indexed += 1
                continue
            if entry.status is JournalStatus.SKIPPED:
                # Пропуск — это решение, а не признак отсутствия файла: так
                # помечают и неподдерживаемый контейнер (архив, медиафайл).
                # Повторная постановка вернула бы в очередь то, что
                # индексировать нечем.
                decisions.already_skipped += 1
                continue
            if not document.has_file:
                decisions.pending.append(self._decide(document, entry))
                continue
            if entry.is_exhausted(exclude_attempts):
                decisions.excluded_failed += 1
                continue
            decisions.pending.append(self._decide(document, entry))

        self._logger.info(
            "sync_classified",
            candidates=len(documents),
            already_indexed=decisions.already_indexed,
            already_skipped=decisions.already_skipped,
            excluded_failed=decisions.excluded_failed,
            pending=len(decisions.pending),
        )
        return decisions

    @staticmethod
    def _decide(
        document: ElmaDocument,
        entry: JournalEntry | None,
    ) -> _PendingDocument:
        """Решение по одному документу: задача либо ``skipped``."""
        if document.has_file:
            return _PendingDocument(document=document, app=document.app)
        doc_kind = entry.doc_kind if entry and entry.doc_kind else document.app.doc_kind.value
        skip = SkipDecision(
            document_id=document.document_id,
            doc_kind=doc_kind,
            reason=SkipReason.NO_FILE,
        )
        return _PendingDocument(document=document, app=document.app, skip=skip)

    # ──────────────────────────────────────────────
    # Фаза 3: предохранитель
    # ──────────────────────────────────────────────

    def _apply_guard(
        self,
        pending: list[_PendingDocument],
        result: SyncResult,
    ) -> list[_PendingDocument]:
        """Ограничивает число документов, обрабатываемых за один цикл.

        Лимит раздаётся приложениям по кругу (``FairShareSelector``), а не
        срезом ``pending[:limit]``. Простой срез отбирал бы документы в порядке
        обхода приложений: массовый тип документов заполнял бы очередь каждую
        итерацию, и редкий тип не попадал бы в цикл никогда.
        См. ``app/domain/services/fair_share.py``.

        Отложенные документы не теряются: их строки в журнале не создаются,
        поэтому следующий цикл снова увидит их как отсутствующие.
        """
        limit = self._config.max_tasks_per_cycle
        if len(pending) <= limit:
            return pending

        selected = FairShareSelector.select(pending, limit, key=_doc_kind_key)
        selected_ids = {item.document_id for item in selected}
        deferred = [item for item in pending if item.document_id not in selected_ids]

        result.limit_reached = True
        result.truncated_skips = sum(1 for item in deferred if item.skip is not None)
        self._logger.warning(
            "sync_limit_reached",
            limit=limit,
            pending=len(pending),
            deferred=len(deferred),
            deferred_sample=[
                item.document_id for item in deferred[:TRUNCATED_SAMPLE_SIZE]
            ],
        )
        return selected

    # ──────────────────────────────────────────────
    # Фаза 4: запись
    # ──────────────────────────────────────────────

    async def _apply(
        self,
        pending: list[_PendingDocument],
        result: SyncResult,
    ) -> None:
        """Применяет решения пачками и логирует прогресс."""
        self._logger.info("sync_apply_started", documents=len(pending))
        for offset in range(0, len(pending), BATCH_SIZE):
            batch = pending[offset : offset + BATCH_SIZE]
            delta = await self._apply_batch(batch)
            result.enqueued += delta.enqueued
            result.skipped_no_file += delta.skipped
            result.already_in_progress += delta.already_in_progress
            result.errors.extend(delta.errors)

    async def _apply_batch(self, batch: list[_PendingDocument]) -> _BatchDelta:
        """Записывает пачку одной транзакцией; каждый документ — свой savepoint.

        Транзакция нужна на документ по контракту (task и журнал меняются
        вместе). Пачка сохраняет это свойство и снижает число commit'ов
        с нескольких тысяч до десятков. Savepoint изолирует документ: его ошибка не откатывает
        остальные документы пачки.
        """
        delta = _BatchDelta()
        try:
            async with self._uow_factory.create() as uow:
                async with uow.transaction():
                    for item in batch:
                        await self._apply_item(uow, item, delta)
        except PersistenceError as error:
            message = f"batch commit: {error}"
            delta.errors.append(message)
            self._logger.error(
                "sync_batch_commit_failed",
                batch_size=len(batch),
                error=str(error),
            )
        return delta

    async def _apply_item(
        self,
        uow: SyncUnitOfWorkPort,
        item: _PendingDocument,
        delta: _BatchDelta,
    ) -> None:
        """Записывает один документ; ошибка БД по нему не отменяет пачку."""
        try:
            async with uow.savepoint():
                if item.skip is not None:
                    await self._write_skip(uow, item)
                    delta.skipped += 1
                    return
                if await self._write_document(uow, item):
                    delta.enqueued += 1
                else:
                    # Документ уже в работе у воркера — задача не дублируется.
                    delta.already_in_progress += 1
        except PersistenceError as error:
            delta.errors.append(f"{item.document_id}: {error}")
            self._logger.error(
                "sync_document_write_failed",
                document_id=item.document_id,
                doc_kind=item.app.doc_kind.value,
                skipped=item.skip is not None,
                error=_shorten(str(error)),
            )

    @staticmethod
    async def _write_skip(uow: SyncUnitOfWorkPort, item: _PendingDocument) -> None:
        """Журнал: ``skipped``/``no_file``. Задача не ставится (контракт §3)."""
        skip = item.skip
        if skip is None:
            raise SyncServiceError("skip-item без решения SkipDecision")
        await uow.journal_write.upsert_skipped(
            skip.document_id,
            skip.doc_kind,
            skip.reason,
        )

    @staticmethod
    async def _write_document(uow: SyncUnitOfWorkPort, item: _PendingDocument) -> bool:
        """Ставит задачу в ``task`` и переводит журнал в ``pending``.

        Порядок важен: строка журнала пишется ТОЛЬКО если задача действительно
        вставлена. Иначе пропущенная постановка (документ уже в работе у
        воркера) оставила бы ложную запись ``pending``.

        Returns:
            ``True``, если задача вставлена.
        """
        draft = build_task_draft(item.document, item.app, TASK_STATE_WAITING)
        inserted = await uow.tasks.enqueue(draft)
        if not inserted:
            return False
        await uow.journal_write.upsert_pending(
            item.document.document_id,
            item.app.doc_kind.value,
        )
        return True


def _doc_kind_key(item: _PendingDocument) -> str:
    """Ключ группировки для справедливого распределения лимита.

    Группировка по типу документа ELMA365: именно он определяет, в какое
    приложение уйдёт задача, и именно по нему одно приложение не должно
    вытеснять остальные.
    """
    return item.app.doc_kind.value


def _shorten(text: str) -> str:
    """Обрезает текст ошибки для лога."""
    return text if len(text) <= MAX_ERROR_TEXT_LEN else f"{text[:MAX_ERROR_TEXT_LEN]}…"
