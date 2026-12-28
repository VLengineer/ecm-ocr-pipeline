"""
Unit-тесты для Pydantic schemas (domain layer).
"""

import pytest
from uuid import uuid4
from datetime import datetime, timezone
from pydantic import ValidationError

from app.presentation.schemas.schemas import (
    State,
    CallType,
    Task,
    Document,
    ElmaDocument,
    OCRRequest,
    DocumentRequest,
    CallbackResponse,
    DocumentVectorizeRequest,
    DocumentVectorizeResponse,
    DocumentConvertRequest,
    DocumentConvertResponse,
    RecognitionRequest,
    RecognitionResponse,
    MAX_BASE64_DOCUMENT_LENGTH,
    MAX_BASE64_DOCUMENT_PAGES,
)


class TestStateEnum:
    """Тесты для enum State."""

    def test_state_values(self):
        """Проверка значений enum State."""
        assert State.WAITING == "waiting"
        assert State.PROCESSING == "processing"
        assert State.COMPLETED == "completed"
        assert State.ERROR == "error"

    @pytest.mark.parametrize("state_value", ["waiting", "processing", "completed", "error"])
    def test_state_from_string(self, state_value):
        """Проверка создания State из строки."""
        state = State(state_value)
        assert state.value == state_value


class TestCallTypeEnum:
    """Тесты для enum CallType."""

    def test_call_type_values(self):
        """Проверка значений enum CallType."""
        assert CallType.OCR == "ocr"
        assert CallType.FILL_RAG_INCOMING_CORRESPONDENCE == "fill_rag_incoming_correspondence"
        assert CallType.FILL_RAG_OUTGOING_CORRESPONDENCE == "fill_rag_outgoing_correspondence"


class TestTaskSchema:
    """Тесты для схемы Task."""

    def test_task_creation_with_minimal_fields(self):
        """Создание Task с минимальным набором полей."""
        task_id = uuid4()
        now = datetime.now(timezone.utc)
        
        task = Task(
            id=task_id,
            document_id="doc-123",
            created_at=now,
            updated_at=now,
        )
        
        assert task.id == task_id
        assert task.document_id == "doc-123"
        assert task.state == State.WAITING
        assert task.retry_count == 0
        assert task.base64_document == []
        assert task.call_type == CallType.OCR
        assert task.metadata is None

    def test_task_creation_with_all_fields(self):
        """Создание Task со всеми полями."""
        task_id = uuid4()
        now = datetime.now(timezone.utc)
        pages = ["base64_page1", "base64_page2"]
        
        task = Task(
            id=task_id,
            document_id="doc-123",
            document_type="contract",
            state=State.PROCESSING,
            retry_count=2,
            base64_document=pages,
            call_type=CallType.FILL_RAG_INCOMING_CORRESPONDENCE,
            metadata={"key": "value"},
            created_at=now,
            updated_at=now,
        )
        
        assert task.document_type == "contract"
        assert task.state == State.PROCESSING
        assert task.retry_count == 2
        assert task.base64_document == pages
        assert task.call_type == CallType.FILL_RAG_INCOMING_CORRESPONDENCE
        assert task.metadata == {"key": "value"}

    def test_task_missing_required_fields_raises_error(self):
        """Task без обязательных полей вызывает ValidationError."""
        with pytest.raises(ValidationError):
            Task()

    def test_task_base64_document_max_pages_limit(self):
        """Превышение лимита страниц вызывает ValidationError."""
        task_id = uuid4()
        now = datetime.now(timezone.utc)
        pages = ["base64"] * (MAX_BASE64_DOCUMENT_PAGES + 1)
        
        with pytest.raises(ValidationError):
            Task(
                id=task_id,
                document_id="doc-123",
                base64_document=pages,
                created_at=now,
                updated_at=now,
            )


class TestDocumentSchema:
    """Тесты для схемы Document."""

    def test_document_creation_minimal(self):
        """Создание Document с минимальными полями."""
        doc = Document(
            document_id="doc-123",
            document_base64="SGVsbG8gV29ybGQ=",  # "Hello World" in base64
        )
        
        assert doc.document_id == "doc-123"
        assert doc.document_base64 == "SGVsbG8gV29ybGQ="
        assert doc.document_type is None

    def test_document_creation_with_type(self):
        """Создание Document с типом."""
        doc = Document(
            document_id="doc-123",
            document_base64="SGVsbG8gV29ybGQ=",
            document_type="contract",
        )
        
        assert doc.document_type == "contract"

    def test_document_empty_base64_raises_error(self):
        """Пустой base64 вызывает ValidationError."""
        with pytest.raises(ValidationError):
            Document(
                document_id="doc-123",
                document_base64="",
            )

    def test_document_missing_document_id_raises_error(self):
        """Отсутствие document_id вызывает ValidationError."""
        with pytest.raises(ValidationError):
            Document(document_base64="SGVsbG8gV29ybGQ=")


class TestElmaDocumentSchema:
    """Тесты для схемы ElmaDocument."""

    def test_elma_document_with_aliases(self):
        """Создание ElmaDocument с alias полями."""
        doc = ElmaDocument(
            __id="elma-123",
            __name="Test Document",
            __createdAt="2025-01-15T12:00:00Z",
            url="https://elma.example.com/doc/123",
        )
        
        assert doc.id_ == "elma-123"
        assert doc.name_ == "Test Document"
        assert doc.created_at == "2025-01-15T12:00:00Z"
        assert doc.url == "https://elma.example.com/doc/123"

    def test_elma_document_from_dict_with_aliases(self):
        """Создание ElmaDocument из dict с alias ключами."""
        data = {
            "__id": "elma-123",
            "__name": "Test Document",
            "__createdAt": "2025-01-15T12:00:00Z",
            "decisionMaker": ["user1", "user2"],
        }
        
        doc = ElmaDocument.model_validate(data)
        
        assert doc.id_ == "elma-123"
        assert doc.name_ == "Test Document"
        assert doc.decision_maker == ["user1", "user2"]

    def test_elma_document_all_fields_optional(self):
        """Все поля ElmaDocument опциональны."""
        doc = ElmaDocument()
        
        assert doc.id_ is None
        assert doc.name_ is None
        assert doc.url is None


class TestOCRRequestSchema:
    """Тесты для схемы OCRRequest."""

    def test_ocr_request_minimal(self):
        """Создание OCRRequest с минимальными полями."""
        request = OCRRequest(document_id="doc-123")
        
        assert request.document_id == "doc-123"
        assert request.task_id is None
        assert request.base64_document == []
        assert request.document_type is None

    def test_ocr_request_with_all_fields(self):
        """Создание OCRRequest со всеми полями."""
        task_id = uuid4()
        request = OCRRequest(
            task_id=task_id,
            document_id="doc-123",
            base64_document=["page1", "page2"],
            document_type="contract",
        )
        
        assert request.task_id == task_id
        assert len(request.base64_document) == 2
        assert request.document_type == "contract"


class TestDocumentRequestSchema:
    """Тесты для схемы DocumentRequest."""

    def test_document_request_creation(self):
        """Создание DocumentRequest."""
        request = DocumentRequest(
            document_id="doc-123",
            raw_text="Распознанный текст документа",
        )
        
        assert request.document_id == "doc-123"
        assert request.raw_text == "Распознанный текст документа"

    def test_document_request_missing_raw_text_raises_error(self):
        """Отсутствие raw_text вызывает ValidationError."""
        with pytest.raises(ValidationError):
            DocumentRequest(document_id="doc-123")


class TestCallbackResponseSchema:
    """Тесты для схемы CallbackResponse."""

    def test_callback_response_creation(self):
        """Создание CallbackResponse."""
        task_id = uuid4()
        now = datetime.now(timezone.utc)
        
        response = CallbackResponse(
            task_id=task_id,
            state=State.COMPLETED,
            updated_at=now,
        )
        
        assert response.task_id == task_id
        assert response.state == State.COMPLETED
        assert response.updated_at == now


class TestDocumentVectorizeRequestSchema:
    """Тесты для схемы DocumentVectorizeRequest."""

    def test_vectorize_request_minimal(self):
        """Создание DocumentVectorizeRequest с минимальными полями."""
        request = DocumentVectorizeRequest(
            document_id="doc-123",
            content="Текст документа для векторизации",
        )
        
        assert request.document_id == "doc-123"
        assert request.content == "Текст документа для векторизации"
        assert request.response_id is None
        assert request.counterparty_id is None
        assert request.metadata is None

    def test_vectorize_request_empty_content_raises_error(self):
        """Пустой content вызывает ValidationError."""
        with pytest.raises(ValidationError):
            DocumentVectorizeRequest(
                document_id="doc-123",
                content="",
            )

    def test_vectorize_request_missing_document_id_raises_error(self):
        """Отсутствие document_id вызывает ValidationError."""
        with pytest.raises(ValidationError):
            DocumentVectorizeRequest(content="Текст")


class TestDocumentVectorizeResponseSchema:
    """Тесты для схемы DocumentVectorizeResponse."""

    def test_vectorize_response_creation(self):
        """Создание DocumentVectorizeResponse."""
        response = DocumentVectorizeResponse(
            document_id="doc-123",
            chunks_count=10,
        )
        
        assert response.document_id == "doc-123"
        assert response.chunks_count == 10


class TestDocumentConvertRequestSchema:
    """Тесты для схемы DocumentConvertRequest."""

    def test_convert_request_creation(self):
        """Создание DocumentConvertRequest."""
        request = DocumentConvertRequest(
            document_base64="SGVsbG8gV29ybGQ=",
        )
        
        assert request.document_base64 == "SGVsbG8gV29ybGQ="

    def test_convert_request_empty_base64_raises_error(self):
        """Пустой base64 вызывает ValidationError."""
        with pytest.raises(ValidationError):
            DocumentConvertRequest(document_base64="")


class TestDocumentConvertResponseSchema:
    """Тесты для схемы DocumentConvertResponse."""

    def test_convert_response_creation(self):
        """Создание DocumentConvertResponse."""
        response = DocumentConvertResponse(
            document_type="pdf",
            document_sheets=["page1_base64", "page2_base64"],
        )
        
        assert response.document_type == "pdf"
        assert len(response.document_sheets) == 2


class TestRecognitionRequestSchema:
    """Тесты для схемы RecognitionRequest."""

    def test_recognition_request_creation(self):
        """Создание RecognitionRequest."""
        request = RecognitionRequest(
            document_base64="SGVsbG8gV29ybGQ=",
        )
        
        assert request.document_base64 == "SGVsbG8gV29ybGQ="

    def test_recognition_request_empty_base64_raises_error(self):
        """Пустой base64 вызывает ValidationError."""
        with pytest.raises(ValidationError):
            RecognitionRequest(document_base64="")


class TestRecognitionResponseSchema:
    """Тесты для схемы RecognitionResponse."""

    def test_recognition_response_creation(self):
        """Создание RecognitionResponse."""
        response = RecognitionResponse(
            extracted_text="Распознанный текст",
        )
        
        assert response.extracted_text == "Распознанный текст"
