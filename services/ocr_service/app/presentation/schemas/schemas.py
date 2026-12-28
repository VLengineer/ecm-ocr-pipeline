"""
Pydantic schemas for API requests and responses.

Presentation layer: DTOs для HTTP API.
"""

from pydantic import Field, BaseModel
from uuid import uuid4, UUID
from enum import StrEnum
from typing import List, Optional
from datetime import datetime

# Максимальный размер одного документа в base64 (~64 МБ после кодирования).
# Ограничение защищает сервис от неограниченного потребления памяти
# при приёме больших документов: каждая base64-строка удерживается
# в памяти минимум дважды (JSON-тело + Pydantic-модель), а при отправке
# в n8n создаётся ещё одна копия через model_dump.
MAX_BASE64_DOCUMENT_LENGTH = 70_000_000

# Максимальное число страниц в массиве base64_document.
# Страницы изображений после конвертации PDF занимают значительный объём
# памяти; ограничение предотвращает OOM при приёме документов
# с аномально большим числом страниц.
MAX_BASE64_DOCUMENT_PAGES = 200

class State(StrEnum):
    WAITING = "waiting"
    PROCESSING = "processing"
    COMPLETED = "completed"
    ERROR = "error"

class CallType(StrEnum):
    """Типы вызовов. Значения обязаны совпадать с доменным ``CallType``.

    Второй экземпляр этого перечисления — источник расхождения: доменный
    ``app/domain/enums/call_type.py`` используется в ``TaskRepository``, а этот —
    в схемах Pydantic. Когда значения разъезжаются, callback ``/complete``
    принимает строку задачи договора, но не может её разобрать.
    Держать значения синхронными (см. тест ``test_call_type_values_match``).
    """

    OCR = "ocr"
    FILL_RAG_INCOMING_CORRESPONDENCE = "fill_rag_incoming_correspondence"
    FILL_RAG_OUTGOING_CORRESPONDENCE = "fill_rag_outgoing_correspondence"
    FILL_RAG_INCOMING_CONTRACT = "fill_rag_incoming_contract"
    FILL_RAG_OUTGOING_CONTRACT = "fill_rag_outgoing_contract"
    FILL_RAG_GENERIC_DOCUMENT = "fill_rag_generic_document"

class ElmaDocument(BaseModel):
    """
    Модель документа, полученного из ELMA365.
    Pydantic v2 не поддерживает поля с leading underscores,
    поэтому Python-имена отличаются от JSON-ключей (aliases).
    """
    url: str | None = Field(default=None, description="URL документа в ELMA365")
    id_: str | None = Field(default=None, alias="__id", description="ID документа в ELMA365")
    name_: str | None = Field(default=None, alias="__name", description="Имя документа")
    subject: str | None = Field(default=None, description="Тема документа")
    description: str | None = Field(default=None, description="Описание документа")
    created_at: str | None = Field(default=None, alias="__createdAt", description="Дата создания")
    counterparty: list[str] | str | None = Field(default=None, description="Контрагент")
    decision_maker: list[str] | str | None = Field(default=None, alias="decisionMaker", description="Ответственный")
    register_name_: str | None = Field(default=None, alias="__register_name", description="Имя реестра")
    type_id_: str | None = Field(default=None, alias="__type_id", description="ID типа документа")
    type_name_: str | None = Field(default=None, alias="__type_name", description="Имя типа документа")
    version_: int | str | None = Field(default=None, alias="__version", description="Версия документа")
    registration_date: str | None = Field(default=None, alias="registrationDate", description="Дата регистрации")
    file_: list[str] | None = Field(default=None, alias="__file", description="Список ID файлов документа")
    outgoing_correspondence: list | None = Field(default=None, alias="outgoingCorrespondence", description="Связанные исходящие документы")
    # Поля для исходящей корреспонденции
    signer: list[str] | str | None = Field(default=None, description="Подписант")
    contacts: list[str] | str | None = Field(default=None, description="Контакты")
    approvers: list[str] | str | None = Field(default=None, description="Согласующие")
    legal_entity: list[str] | str | None = Field(default=None, alias="legalEntity", description="Юридическое лицо")
    document_content: str | None = Field(default=None, alias="documentContent", description="Содержание документа")
    delivery_method: list | str | None = Field(default=None, alias="deliveryMethod", description="Способ доставки")
    requires_reply: bool | None = Field(default=None, alias="requiresReply", description="Требуется ответ")
    is_approval_required: bool | None = Field(default=None, alias="isApprovalRequired", description="Требуется согласование")

    model_config = {"populate_by_name": True}

class Task(BaseModel):
    """
    Очередь задач (соответствует модели БД)
    """
    id: UUID = Field(description="ID задачи в очереди")
    document_id: str = Field(description="ID документа из ELMA365")
    document_type: str | None = Field(default=None, description="Тип документа из ELMA365")
    state: State = Field(default=State.WAITING, description="Состояние задачи")
    retry_count: int = Field(default=0, description="Количество попыток обработки")
    base64_document: List[str] = Field(
        default_factory=list,
        max_length=MAX_BASE64_DOCUMENT_PAGES,
        description="Массив страниц в формате base64",
    )
    call_type: CallType = Field(default=CallType.OCR, description="Тип вызова: ocr или fill_rag_<doc_kind>")
    metadata: Optional[dict] = Field(default=None, description="Дополнительные метаданные задачи")
    created_at: datetime = Field(description="Время создания задачи")
    updated_at: datetime = Field(description="Время последнего обновления")

    model_config = {"from_attributes": True}

class Document(BaseModel):
    """
    Тело запроса полученное из ELMA365
    """
    document_id: str = Field(description="ID документа из ELMA365")
    document_base64: str = Field(
        min_length=1,
        max_length=MAX_BASE64_DOCUMENT_LENGTH,
        description="Документ в формате base64",
    )
    document_type: str | None = Field(default=None, description="Тип документа")

class CallbackResponse(BaseModel):
    """
    Ответ для callback (например, в ELMA365)
    """
    task_id: UUID = Field(description="ID задачи")
    state: State = Field(description="Текущее состояние задачи")
    updated_at: datetime = Field(description="Время обновления состояния")


class TaskFailProcessingRequest(BaseModel):
    """
    Тело fail-callback из n8n при падении workflow.

    Все поля опциональны и носят информационный характер: эндпоинт снимает
    задачи из processing независимо от того, что именно прислал n8n. Поле
    ``reason`` не логируется и не сохраняется, чтобы текст ошибки не утёк
    в логи вместе с возможными секретами.
    """
    workflow_name: str | None = Field(
        default=None,
        description="Имя упавшего workflow n8n",
    )
    execution_id: str | None = Field(
        default=None,
        description="ID исполнения n8n",
    )
    failed_node: str | None = Field(
        default=None,
        description="Имя узла, на котором упал workflow",
    )
    reason: str | None = Field(
        default=None,
        description="Текст ошибки (не логируется и не сохраняется)",
    )
    task_id: UUID | None = Field(
        default=None,
        description=(
            "Точечный режим: снять с очереди только эту задачу. Если не "
            "передано — обрабатываются все задачи в state='processing'. "
            "Задача не в processing или не найдена — не ошибка: failed_count=0"
        ),
    )


class FailedTaskInfo(BaseModel):
    """Задача, снятая с очереди fail-callback'ом."""
    task_id: UUID = Field(description="ID задачи")
    retry_count: int = Field(description="Новое значение счётчика попыток")
    permanent: bool = Field(
        description=(
            "True — попытки исчерпаны, задача окончательно провалена и "
            "повторно запускаться не будет"
        ),
    )
    next_retry_at: datetime | None = Field(
        default=None,
        description="Время следующей попытки; NULL — повтор не назначен",
    )


class TaskFailProcessingResponse(BaseModel):
    """Ответ fail-callback'а: сколько задач снято с очереди и их состояние."""
    failed_count: int = Field(description="Количество снятых с очереди задач")
    tasks: List[FailedTaskInfo] = Field(
        default_factory=list,
        description="Снятые с очереди задачи",
    )


class TaskSkipUnsupportedRequest(BaseModel):
    """
    Тело callback'а из n8n, когда документ оказался архивом или медиафайлом.

    Такой файл не станет документом ни при какой попытке, поэтому задача
    снимается окончательно, а строка журнала переводится в ``skipped``.
    """
    task_id: UUID | None = Field(
        default=None,
        description=(
            "Точечный режим: пропустить только эту задачу. Если не передано — "
            "обрабатываются все задачи в state='processing'. Задача не в "
            "processing или не найдена — не ошибка: skipped_count=0"
        ),
    )


class SkippedTaskInfo(BaseModel):
    """Задача, снятая как неподдерживаемый контейнер."""
    task_id: UUID = Field(description="ID задачи")
    document_id: str = Field(description="ID документа в ELMA365")
    journal_skipped: bool = Field(
        description=(
            "True — строка журнала переведена в skipped, сверка документ больше "
            "не поставит. False — строки журнала не было (аномалия)"
        ),
    )


class TaskSkipUnsupportedResponse(BaseModel):
    """Ответ callback'а о пропуске: сколько задач снято и что с журналом."""
    skipped_count: int = Field(description="Количество снятых задач")
    tasks: List[SkippedTaskInfo] = Field(
        default_factory=list,
        description="Снятые задачи",
    )


class OCRRequest(BaseModel):
    """
    Запрос к n8n webhook/ocr для распознавания текста
    """
    task_id: UUID | None = Field(default=None, description="ID задачи")
    document_id: str = Field(description="ID документа из ELMA365")
    base64_document: List[str] = Field(
        default_factory=list,
        max_length=MAX_BASE64_DOCUMENT_PAGES,
        description="Массив страниц в формате base64",
    )
    document_type: str | None = Field(default=None, description="Тип документа")

class DocumentRequest(BaseModel):
    """
    Запрос к n8n webhook/create_document для создания документа с распознанным текстом
    """
    task_id: UUID | None = Field(default=None, description="ID задачи")
    document_id: str = Field(description="ID документа из ELMA365")
    raw_text: str = Field(description="Распознанный текст из документа")
    document_type: str | None = Field(default=None, description="Тип документа")


class DocumentVectorizeRequest(BaseModel):
    """Запрос на векторизацию текста документа."""
    document_id: str = Field(..., max_length=50, description="ID документа")
    response_id: str | None = Field(default=None, max_length=50, description="ID ответа")
    counterparty_id: str | None = Field(default=None, max_length=50, description="ID контрагента")
    content: str = Field(..., min_length=1, max_length=5_000_000, description="Текст документа для векторизации")
    metadata: dict | None = Field(default=None, description="Метаданные документа")


class DocumentVectorizeResponse(BaseModel):
    """Ответ после векторизации документа."""
    document_id: str = Field(description="ID документа")
    chunks_count: int = Field(description="Количество созданных чанков/векторов")


class DocumentConvertRequest(BaseModel):
    """Запрос на конвертацию документа."""
    document_base64: str = Field(
        min_length=1,
        max_length=MAX_BASE64_DOCUMENT_LENGTH,
        description="Документ в формате base64",
    )


class DocumentConvertResponse(BaseModel):
    """Ответ после конвертации документа."""
    document_type: str = Field(description="Тип документа: word, pdf, image, xlsx")
    document_sheets: List[str] = Field(description="Массив страниц/листов в base64")


class RecognitionRequest(BaseModel):
    """Запрос на распознавание документа. Принимает только base64, тип определяется внутри."""
    document_base64: str = Field(
        ...,
        min_length=1,
        max_length=MAX_BASE64_DOCUMENT_LENGTH,
        description="Документ в формате base64",
    )


class RecognitionResponse(BaseModel):
    """Ответ распознавания. Содержит только распознанный текст."""
    extracted_text: str = Field(description="Распознанный текст из документа")
