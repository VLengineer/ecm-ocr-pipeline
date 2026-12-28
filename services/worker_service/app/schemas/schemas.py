"""
Pydantic-модели для worker_service.
Скопированы из ocr_service без изменений для совместимости.
"""

from pydantic import Field, BaseModel
from uuid import UUID
from enum import StrEnum
from typing import List, Optional
from datetime import datetime


class State(StrEnum):
    WAITING = "waiting"
    PROCESSING = "processing"
    COMPLETED = "completed"
    ERROR = "error"


class CallType(StrEnum):
    """Типы задач, поддерживаемых воркером."""
    OCR = "ocr"
    FILL_RAG_INCOMING_CORRESPONDENCE = "fill_rag_incoming_correspondence"
    FILL_RAG_OUTGOING_CORRESPONDENCE = "fill_rag_outgoing_correspondence"
    FILL_RAG_INCOMING_CONTRACT = "fill_rag_incoming_contract"
    FILL_RAG_OUTGOING_CONTRACT = "fill_rag_outgoing_contract"
    FILL_RAG_GENERIC_DOCUMENT = "fill_rag_generic_document"


class Task(BaseModel):
    """Очередь задач (соответствует модели БД)."""

    id: UUID = Field(description="ID задачи в очереди")
    document_id: str = Field(description="ID документа из ELMA365")
    document_type: str | None = Field(default=None, description="Тип документа из ELMA365")
    state: State = Field(default=State.WAITING, description="Состояние задачи")
    retry_count: int = Field(default=0, description="Количество попыток обработки")
    base64_document: List[str] = Field(
        default_factory=list,
        description="Массив страниц в формате base64",
    )
    call_type: CallType = Field(default=CallType.OCR, description="Тип задачи")
    metadata: Optional[dict] = Field(default=None, description="Дополнительные данные задачи")
    next_retry_at: Optional[datetime] = Field(
        default=None,
        description="Время следующей повторной попытки для задач в error",
    )
    created_at: datetime = Field(description="Время создания задачи")
    updated_at: datetime = Field(description="Время последнего обновления")

    model_config = {"from_attributes": True}


class OCRRequest(BaseModel):
    """Запрос к n8n webhook/ocr для распознавания текста."""

    task_id: UUID | None = Field(default=None, description="ID задачи")
    document_id: str = Field(description="ID документа из ELMA365")
    base64_document: List[str] = Field(
        default_factory=list,
        description="Массив страниц в формате base64",
    )
    document_type: str | None = Field(default=None, description="Тип документа")


class DocumentRequest(BaseModel):
    """Запрос к n8n webhook/create_document для создания документа."""

    task_id: UUID | None = Field(default=None, description="ID задачи")
    document_id: str = Field(description="ID документа из ELMA365")
    raw_text: str = Field(description="Распознанный текст из документа")
    document_type: str | None = Field(default=None, description="Тип документа")


class FillRagIncomingCorrespondenceRequest(BaseModel):
    """Запрос к n8n webhook/fill_rag_incoming_correspondence для заполнения RAG данными входящей корреспонденции."""

    model_config = {"populate_by_name": True, "extra": "allow"}

    task_id: UUID | None = Field(default=None, description="ID задачи")
    # url необязателен: ELMA365 отдаёт его как null у 229 документов контура
    # (151 входящее письмо, 64 исходящих, 8 + 6 договоров — замер 2026-12-15).
    # Обязательное поле роняло валидацию всей задачи, и документ, у которого
    # есть файл и который полностью индексируется, навсегда застревал в
    # очереди. Ни один процесс в n8n поле url из тела вебхука не читает:
    # карточка запрашивается по __id. Поле сохраняется в metadata для поиска.
    url: Optional[str] = Field(default=None, description="URL документа (в ELMA365 может быть null)")
    id: str = Field(alias="__id", description="ID записи")
    name: str = Field(alias="__name", description="Имя записи")
    subject: Optional[str] = Field(default=None, description="Тема/предмет")
    description: Optional[str] = Field(default=None, description="Описание")
    created_at: str = Field(alias="__createdAt", description="Дата создания записи")
    # ELMA365 возвращает counterparty и decisionMaker как массивы UUID
    counterparty: Optional[list[str] | str] = Field(default=None, description="Контрагент (массив UUID или строка)")
    decision_maker: Optional[list[str] | str] = Field(default=None, alias="decisionMaker", description="Лицо, принимающее решение (массив UUID или строка)")
    register_name: Optional[str] = Field(default=None, alias="__register_name", description="Имя реестра")
    registration_date: Optional[str] = Field(default=None, alias="registrationDate", description="Дата регистрации")


class FillRagOutgoingCorrespondenceRequest(BaseModel):
    """Запрос к n8n webhook/fill_rag_outgoing_correspondence для заполнения RAG данными исходящей корреспонденции."""

    model_config = {"populate_by_name": True, "extra": "allow"}

    task_id: UUID | None = Field(default=None, description="ID задачи")
    url: Optional[str] = Field(default=None, description="URL документа (не используется для исходящих)")
    id: str = Field(alias="__id", description="ID записи")
    name: str = Field(alias="__name", description="Имя записи")
    subject: Optional[str] = Field(default=None, description="Тема/предмет")
    description: Optional[str] = Field(default=None, description="Описание")
    created_at: str = Field(alias="__createdAt", description="Дата создания записи")
    # ELMA365 возвращает поля как массивы UUID
    counterparty: Optional[list[str] | str] = Field(default=None, description="Контрагент (массив UUID или строка)")
    legal_entity: Optional[list[str] | str] = Field(default=None, alias="legalEntity", description="Юридическое лицо (массив UUID или строка)")
    signer: Optional[list[str] | str] = Field(default=None, description="Подписант (массив UUID или строка)")
    contacts: Optional[list[str] | str] = Field(default=None, description="Контакты (массив UUID или строка)")
    approvers: Optional[list[str] | str] = Field(default=None, description="Согласующие (массив UUID или строка)")
    document_content: Optional[str] = Field(default=None, alias="documentContent", description="Содержание документа")
    delivery_method: Optional[list | str] = Field(default=None, alias="deliveryMethod", description="Способ доставки")
    requires_reply: Optional[bool] = Field(default=None, alias="requiresReply", description="Требуется ответ")
    is_approval_required: Optional[bool] = Field(default=None, alias="isApprovalRequired", description="Требуется согласование")


# ELMA365 отдаёт ссылочные поля массивом UUID, текстовые — строкой, а срок
# договора может прийти и строкой, и числом. Для текстовых полей тип узкий,
# для ссылочных и сомнительных — широкий сознательно: объявленное поле с узким
# типом уронило бы валидацию всей задачи, тогда как лишние поля и так проходят
# через extra="allow". Контракт §5 задаёт только имена полей, не типы.


class FillRagIncomingContractRequest(BaseModel):
    """Запрос к n8n webhook/fill_rag_incoming_contract для заполнения RAG данными входящего договора."""

    model_config = {"populate_by_name": True, "extra": "allow"}

    task_id: UUID | None = Field(default=None, description="ID задачи")
    # url необязателен: у договоров ELMA365 отдаёт null (8 входящих + 6 исходящих
    # по замеру 2026-12-15). Процесс n8n читает только __id, поэтому отсутствие
    # url не мешает индексации. Обязательное поле роняло задачу целиком.
    url: Optional[str] = Field(default=None, description="URL карточки документа (в ELMA365 может быть null)")
    id: str = Field(alias="__id", description="ID записи")
    name: str = Field(alias="__name", description="Имя записи")
    subject: Optional[str] = Field(default=None, description="Тема/предмет")
    title: Optional[str] = Field(default=None, description="Заголовок")
    description: Optional[str] = Field(default=None, description="Описание")
    created_at: str = Field(alias="__createdAt", description="Дата создания записи")
    doc_kind: Optional[str] = Field(default=None, description="Тип документа (контракт §1)")
    # Ссылочные поля ELMA365 приходят массивом UUID
    counterparty: Optional[list[str] | str] = Field(default=None, description="Контрагент (массив UUID или строка)")
    contract_number: Optional[str] = Field(default=None, alias="contractNumber", description="Номер договора")
    contract_date: Optional[str] = Field(default=None, alias="contractDate", description="Дата договора")
    contract_duration: Optional[list | str | int | float] = Field(
        default=None, alias="contractDuration", description="Срок действия договора"
    )
    our_company: Optional[list[str] | str] = Field(
        default=None, alias="ourCompany", description="Наша компания (массив UUID или строка)"
    )
    responsible: Optional[list[str] | str] = Field(default=None, description="Ответственный (массив UUID или строка)")


class FillRagOutgoingContractRequest(BaseModel):
    """Запрос к n8n webhook/fill_rag_outgoing_contract для заполнения RAG данными исходящего договора."""

    model_config = {"populate_by_name": True, "extra": "allow"}

    task_id: UUID | None = Field(default=None, description="ID задачи")
    # url необязателен: у договоров ELMA365 отдаёт null (8 входящих + 6 исходящих
    # по замеру 2026-12-15). Процесс n8n читает только __id, поэтому отсутствие
    # url не мешает индексации. Обязательное поле роняло задачу целиком.
    url: Optional[str] = Field(default=None, description="URL карточки документа (в ELMA365 может быть null)")
    id: str = Field(alias="__id", description="ID записи")
    name: str = Field(alias="__name", description="Имя записи")
    subject: Optional[str] = Field(default=None, description="Тема/предмет")
    title: Optional[str] = Field(default=None, description="Заголовок")
    description: Optional[str] = Field(default=None, description="Описание")
    created_at: str = Field(alias="__createdAt", description="Дата создания записи")
    doc_kind: Optional[str] = Field(default=None, description="Тип документа (контракт §1)")
    # Ссылочные поля ELMA365 приходят массивом UUID
    counterparty: Optional[list[str] | str] = Field(default=None, description="Контрагент (массив UUID или строка)")
    contract_number: Optional[str] = Field(default=None, alias="contractNumber", description="Номер договора")
    contract_date: Optional[str] = Field(default=None, alias="contractDate", description="Дата договора")
    contract_duration: Optional[list | str | int | float] = Field(
        default=None, alias="contractDuration", description="Срок действия договора"
    )
    our_company: Optional[list[str] | str] = Field(
        default=None, alias="ourCompany", description="Наша компания (массив UUID или строка)"
    )
    responsible: Optional[list[str] | str] = Field(default=None, description="Ответственный (массив UUID или строка)")
    # project и deal есть только у исходящего договора (контракт §5)
    project: Optional[list[str] | str] = Field(default=None, description="Проект (массив UUID или строка)")
    deal: Optional[list[str] | str] = Field(default=None, description="Сделка (массив UUID или строка)")


class FillRagGenericDocumentRequest(BaseModel):
    """Запрос к n8n webhook/fill_rag_generic_document для заполнения RAG произвольным документом.

    ``contract_management/generic_document`` — произвольные документы договорного
    раздела (сметы, КС-2, КС-3, приложения, письма). У них нет ``__status``,
    ``url`` часто ``null``, но есть ``__file`` (массив id файлов) и привязки
    ``project`` / ``deal``. ``extra="allow"`` сохраняет остальные поля metadata
    без потерь: контракт задаёт имена полей, а не их типы.
    """

    model_config = {"populate_by_name": True, "extra": "allow"}

    task_id: UUID | None = Field(default=None, description="ID задачи")
    url: Optional[str] = Field(default=None, description="URL карточки документа (в ELMA365 может быть null)")
    id: str = Field(alias="__id", description="ID записи")
    name: str = Field(alias="__name", description="Имя записи")
    created_at: str = Field(alias="__createdAt", description="Дата создания записи")
    doc_kind: Optional[str] = Field(default=None, description="Тип документа (контракт §1)")
    # Специфичные поля generic_document (контракт §5)
    short_title: Optional[str] = Field(default=None, alias="shortTitle", description="Краткое название")
    description: Optional[str] = Field(default=None, description="Описание")
    project: Optional[list[str] | str] = Field(default=None, description="Проект (массив UUID или строка)")
    deal: Optional[list[str] | str] = Field(default=None, description="Сделка (массив UUID или строка)")
    counterparty: Optional[list[str] | str] = Field(default=None, description="Контрагент (массив UUID или строка)")
    files: Optional[list[str]] = Field(default=None, alias="__file", description="Список ID файлов документа")
