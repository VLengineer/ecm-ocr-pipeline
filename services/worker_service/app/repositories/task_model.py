"""
SQLAlchemy модель таблицы task.
Идентична модели из ocr_service для совместимости с общей БД.
"""

from sqlalchemy import Column, Integer, String, JSON, DateTime, CheckConstraint
from sqlalchemy.dialects.postgresql import UUID, JSONB
from sqlalchemy.sql import func
from app.repositories.database import Base
from uuid import uuid4
from typing import Optional


class TaskModel(Base):
    """SQLAlchemy модель таблицы task."""

    __tablename__ = "task"

    id = Column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
        server_default=func.gen_random_uuid(),
        comment="ID задачи в очереди",
    )

    document_id = Column(
        String,
        nullable=False,
        comment="ID документа из ELMA365",
    )

    document_type = Column(
        String(50),
        nullable=True,
        comment="Тип документа из ELMA365",
    )

    state = Column(
        String(16),
        nullable=False,
        default="waiting",
        server_default="waiting",
        comment="Состояние задачи: waiting, processing, completed, error",
    )

    retry_count = Column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
        comment="Количество попыток обработки",
    )

    base64_document = Column(
        JSON,
        nullable=True,
        comment='Массив страниц в формате base64: [{"base64": "..."}, ...]',
    )

    call_type = Column(
        String(50),
        nullable=False,
        default="ocr",
        server_default="ocr",
        comment=(
            "Тип задачи: ocr или fill_rag_<doc_kind>, где doc_kind — один из "
            "incoming_correspondence, outgoing_correspondence, "
            "incoming_contract, outgoing_contract, generic_document "
            "(см. SYNC_CONTRACT.md §4)"
        ),
    )

    metadata_ = Column(
        "metadata",
        JSONB,
        nullable=True,
        comment=(
            "Дополнительные данные задачи для fill_rag_* задач "
            "(письма и договоры, см. SYNC_CONTRACT.md §5)"
        ),
    )

    next_retry_at = Column(
        DateTime(timezone=True),
        nullable=True,
        comment="Время следующей повторной попытки для задач в error",
    )

    created_at = Column(
        DateTime(timezone=True),
        nullable=False,
        default=func.now(),
        server_default=func.now(),
        comment="Время создания задачи",
    )

    updated_at = Column(
        DateTime(timezone=True),
        nullable=False,
        default=func.now(),
        server_default=func.now(),
        onupdate=func.now(),
        comment="Время последнего обновления",
    )

    __table_args__ = (
        CheckConstraint(
            "state IN ('waiting', 'processing', 'completed', 'error')",
            name="check_task_state",
        ),
        # Список значений совпадает с миграциями
        # services/init_db/08_expand_call_type_for_contracts.sql и
        # services/init_db/13_add_generic_document_call_type.sql (SYNC_CONTRACT.md §4).
        # Легаси-значение 'fill_rag' сохранено — оно осталось в БД после миграции 05,
        # а миграция 08 снимает и навешивает ограничение, не удаляя старые строки.
        CheckConstraint(
            "call_type IN ("
            "'ocr', "
            "'fill_rag', "
            "'fill_rag_incoming_correspondence', "
            "'fill_rag_outgoing_correspondence', "
            "'fill_rag_incoming_contract', "
            "'fill_rag_outgoing_contract', "
            "'fill_rag_generic_document'"
            ")",
            name="check_task_call_type",
        ),
    )

    def __repr__(self) -> str:
        return f"<Task(id={self.id}, document_id={self.document_id}, state={self.state})>"
