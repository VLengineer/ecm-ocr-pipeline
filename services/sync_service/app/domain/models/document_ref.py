"""
Доменные модели sync_service.

Домен не знает про SQLAlchemy, httpx и FastAPI: здесь только данные и правила.
См. services/docs/SYNC_CONTRACT.md, §1, §3, §5.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Mapping


class DocKind(StrEnum):
    """Тип документа ELMA365.

    Значение совпадает с суффиксом call_type (``fill_rag_<doc_kind>``)
    и с ``document_index_journal.doc_kind`` — см. контракт §1 и §4.
    """

    INCOMING_CORRESPONDENCE = "incoming_correspondence"
    OUTGOING_CORRESPONDENCE = "outgoing_correspondence"
    INCOMING_CONTRACT = "incoming_contract"
    OUTGOING_CONTRACT = "outgoing_contract"
    GENERIC_DOCUMENT = "generic_document"


class JournalStatus(StrEnum):
    """Статус строки журнала ``document_index_journal`` (контракт §3)."""

    PENDING = "pending"
    INDEXED = "indexed"
    SKIPPED = "skipped"
    FAILED = "failed"


class SkipReason(StrEnum):
    """Причина пропуска индексации (контракт §3)."""

    NO_FILE = "no_file"
    #: В ``__file`` документа лежит архив (zip, rar, 7z) или медиафайл:
    #: индексировать нечего. Ставит ocr_service, когда ``/convert`` вернул 415.
    UNSUPPORTED_CONTAINER = "unsupported_container"


@dataclass(frozen=True, slots=True)
class AppLocation:
    """Приложение ELMA365, которое обходит сверка."""

    namespace: str
    code: str

    @property
    def list_path(self) -> str:
        """Путь публичного API для получения списка элементов приложения."""
        return f"/pub/v1/app/{self.namespace}/{self.code}/list"


@dataclass(frozen=True, slots=True)
class ElmaApp:
    """Описание одного из приложений контура (контракт §1).

    ``specific_fields`` — поля, которые дополнительно запрашиваются у ELMA365
    и попадают в ``task.metadata`` (контракт §5).
    """

    doc_kind: DocKind
    location: AppLocation
    specific_fields: tuple[str, ...]

    @property
    def call_type(self) -> str:
        """Значение ``task.call_type``: ``'fill_rag_' || doc_kind`` (контракт §4)."""
        return f"{CALL_TYPE_PREFIX}{self.doc_kind.value}"


@dataclass(frozen=True, slots=True)
class ElmaDocument:
    """Документ, полученный из ELMA365.

    ``raw`` — исходный словарь ответа ELMA365: metadata собирается из него,
    чтобы не терять поля, которые контракт не перечисляет.
    """

    document_id: str
    app: ElmaApp
    raw: Mapping[str, Any]

    @property
    def has_file(self) -> bool:
        """Есть ли у документа файл: без ``__file`` индексировать нечего (§3)."""
        return bool(self.raw.get("__file"))


# ──────────────────────────────────────────────
# Константы домена (без магических значений в коде)
# ──────────────────────────────────────────────

CALL_TYPE_PREFIX = "fill_rag_"

#: Поле-идентификатор элемента в ELMA365.
ELMA_ID_FIELD = "__id"

#: Ключ ``doc_kind`` в ``task.metadata`` (контракт §5, «Общие поля»).
DOC_KIND_METADATA_KEY = "doc_kind"

#: Начальное состояние задачи в очереди ``task``.
TASK_STATE_WAITING = "waiting"

#: Поля ELMA365, запрашиваемые у всех приложений (контракт §5, «Общие поля»).
COMMON_ELMA_FIELDS: tuple[str, ...] = ("__id", "__name", "__createdAt", "__file", "url")

#: Специфичные поля по типам документов (контракт §5, «Специфичные поля»).
SPECIFIC_ELMA_FIELDS: dict[DocKind, tuple[str, ...]] = {
    DocKind.INCOMING_CORRESPONDENCE: (
        "subject",
        "description",
        "counterparty",
        "decisionMaker",
        "__register_name",
        "registrationDate",
        "outgoingCorrespondence",
    ),
    DocKind.OUTGOING_CORRESPONDENCE: (
        "subject",
        "description",
        "counterparty",
        "legalEntity",
        "signer",
        "contacts",
        "approvers",
        "documentContent",
        "deliveryMethod",
        "requiresReply",
        "isApprovalRequired",
    ),
    DocKind.INCOMING_CONTRACT: (
        "subject",
        "title",
        "description",
        "counterparty",
        "contractNumber",
        "contractDate",
        "contractDuration",
        "ourCompany",
        "responsible",
    ),
    DocKind.OUTGOING_CONTRACT: (
        "subject",
        "title",
        "description",
        "counterparty",
        "contractNumber",
        "contractDate",
        "contractDuration",
        "ourCompany",
        "responsible",
        "project",
        "deal",
    ),
    # Произвольные документы договорного раздела (сметы, КС-2, КС-3, письма,
    # приложения к договорам). ``__status`` намеренно не запрашивается: у
    # generic-документов его может не быть (``null``), а фильтрация по статусу
    # сверке не нужна — она идёт по ``active: true``. Поле ``url`` у них
    # обычно ``null``, но присутствует в схеме приложения и запрашивается
    # как общее поле.
    DocKind.GENERIC_DOCUMENT: (
        "shortTitle",
        "description",
        "project",
        "deal",
        "counterparty",
    ),
}

#: Приложения, участвующие в полной сверке (контракт §1). Порядок фиксирован.
def build_elma_apps() -> tuple[ElmaApp, ...]:
    """Собирает неизменяемый список приложений сверки.

    ``namespace`` и ``code`` берутся из контракта §1 дословно.
    """
    return (
        ElmaApp(
            doc_kind=DocKind.INCOMING_CORRESPONDENCE,
            location=AppLocation(namespace="chancellery", code="incoming_correspondence"),
            specific_fields=SPECIFIC_ELMA_FIELDS[DocKind.INCOMING_CORRESPONDENCE],
        ),
        ElmaApp(
            doc_kind=DocKind.OUTGOING_CORRESPONDENCE,
            location=AppLocation(namespace="chancellery", code="outgoing_correspondence"),
            specific_fields=SPECIFIC_ELMA_FIELDS[DocKind.OUTGOING_CORRESPONDENCE],
        ),
        ElmaApp(
            doc_kind=DocKind.INCOMING_CONTRACT,
            location=AppLocation(namespace="contract_management", code="incoming_contract"),
            specific_fields=SPECIFIC_ELMA_FIELDS[DocKind.INCOMING_CONTRACT],
        ),
        ElmaApp(
            doc_kind=DocKind.OUTGOING_CONTRACT,
            location=AppLocation(namespace="contract_management", code="outgoing_contract"),
            specific_fields=SPECIFIC_ELMA_FIELDS[DocKind.OUTGOING_CONTRACT],
        ),
        ElmaApp(
            doc_kind=DocKind.GENERIC_DOCUMENT,
            location=AppLocation(namespace="contract_management", code="generic_document"),
            specific_fields=SPECIFIC_ELMA_FIELDS[DocKind.GENERIC_DOCUMENT],
        ),
    )


@dataclass(frozen=True, slots=True)
class JournalEntry:
    """Состояние документа в журнале ``document_index_journal``."""

    document_id: str
    status: JournalStatus
    attempts: int = 0
    doc_kind: str | None = None

    @property
    def is_indexed(self) -> bool:
        """Документ считается проиндексированным только при ``status='indexed'`` (§3)."""
        return self.status is JournalStatus.INDEXED

    def is_exhausted(self, max_attempts: int) -> bool:
        """``status='failed'`` и ``attempts >= max_attempts`` → ручной разбор (§7)."""
        return self.status is JournalStatus.FAILED and self.attempts >= max_attempts


@dataclass(frozen=True, slots=True)
class TaskDraft:
    """Задача, готовая к вставке в таблицу ``task`` (контракт §2, §4, §5)."""

    document_id: str
    call_type: str
    document_type: str
    state: str
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class SkipDecision:
    """Решение не ставить задачу: журнал получит ``skipped`` (§3, §7)."""

    document_id: str
    doc_kind: str
    reason: SkipReason = SkipReason.NO_FILE


@dataclass(slots=True)
class SyncResult:
    """Итог одного цикла сверки. Используется для логов и ответа ``POST /run``."""

    scanned: dict[str, int] = field(default_factory=dict)
    already_indexed: int = 0
    enqueued: int = 0
    already_in_progress: int = 0
    skipped_no_file: int = 0
    excluded_failed: int = 0
    truncated_skips: int = 0
    limit_reached: bool = False
    errors: list[str] = field(default_factory=list)
    duration_ms: float = 0.0
    skipped_no_file_total: int = 0
    excluded_failed_total: int = 0

    def as_dict(self) -> dict[str, Any]:
        """Представление для JSON-ответа и структурного лога."""
        return {
            "scanned": dict(self.scanned),
            "scanned_total": sum(self.scanned.values()),
            "already_indexed": self.already_indexed,
            "enqueued": self.enqueued,
            "already_in_progress": self.already_in_progress,
            "skipped_no_file": self.skipped_no_file,
            "skipped_no_file_total": self.skipped_no_file_total,
            "excluded_failed": self.excluded_failed,
            "excluded_failed_total": self.excluded_failed_total,
            "truncated_skips": self.truncated_skips,
            "limit_reached": self.limit_reached,
            "errors": list(self.errors),
            "duration_ms": round(self.duration_ms, 2),
        }
