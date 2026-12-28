"""Интеграционные тесты: ответы об ошибках не раскрывают внутренние детали.

Проверяется, что во всех маршрутах при 500/400 в JSON-ответе нет
``str(exception)``/трейсбеков/адресов и что используются безопасные общие
сообщения. Дополнительно покрыты маршруты ELMA (incoming/outgoing), которые
раньше не имели тестов.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient

from main import app
from app.presentation.api.deps import (
    get_current_user,
    get_document_converter,
    get_document_type_registry,
    get_elma_client,
    get_load_from_elma_use_case,
    get_n8n_client,
    get_task_repository,
)
from app.presentation.schemas.schemas import CallType, State, Task

SECRET_LEAK = "internal-secret-10.0.0.5-token"


@pytest.fixture(autouse=True)
def _clean_overrides():
    yield
    app.dependency_overrides.clear()


@pytest.fixture
def client():
    async def _override_auth():
        return {"sub": "test_user"}

    app.dependency_overrides[get_current_user] = _override_auth
    return TestClient(app, raise_server_exceptions=False)


def _override(dependency, value):
    async def _provider():
        return value

    app.dependency_overrides[dependency] = _provider


def _assert_no_leak(response, *forbidden: str):
    """В ответе нет ни одного из запрещённых внутренних фрагментов."""
    text = response.text
    for fragment in forbidden:
        assert fragment not in text, f"Утечка {fragment!r} в ответе: {text}"


# ──────────────────────────────────────────────────────────────────────
# POST /api/v1/ocr/documents
# ──────────────────────────────────────────────────────────────────────


class TestDocumentRouteErrors:
    """Ошибки асинхронного приёма документа."""

    def _setup(self, converter):
        _override(get_document_converter, converter)
        _override(get_task_repository, AsyncMock())
        registry = MagicMock()
        registry.is_valid.return_value = True
        _override(get_document_type_registry, registry)

    def test_internal_error_safe_detail(self, client):
        """Неожиданное исключение use case → 500 с безопасным detail без утечки."""
        from unittest.mock import patch

        self._setup(MagicMock())
        with patch(
            "app.presentation.api.routes.document_routes.ProcessDocumentUseCase"
        ) as use_case_cls:
            use_case_cls.return_value.execute = AsyncMock(
                side_effect=RuntimeError(SECRET_LEAK)
            )
            response = client.post(
                "/api/v1/ocr/documents",
                json={"document_id": "doc-1", "document_base64": "SGVsbG8="},
            )
        assert response.status_code == 500
        assert response.json()["detail"] == "Document processing failed"
        _assert_no_leak(response, SECRET_LEAK, "RuntimeError", "Traceback")

    def test_value_error_returns_400_safe_detail(self, client):
        """ValueError из use case → 400 с безопасным сообщением (не str(e))."""
        from unittest.mock import patch

        self._setup(MagicMock())
        with patch(
            "app.presentation.api.routes.document_routes.ProcessDocumentUseCase"
        ) as use_case_cls:
            use_case_cls.return_value.execute = AsyncMock(
                side_effect=ValueError(SECRET_LEAK)
            )
            response = client.post(
                "/api/v1/ocr/documents",
                json={"document_id": "doc-1", "document_base64": "SGVsbG8="},
            )
        assert response.status_code == 400
        assert response.json()["detail"] == "Invalid document"
        _assert_no_leak(response, SECRET_LEAK)

    def test_invalid_type_detail_does_not_echo_value(self, client):
        """Недопустимый document_type не эхом возвращается клиенту."""
        registry = MagicMock()
        registry.is_valid.return_value = False
        _override(get_document_type_registry, registry)

        response = client.post(
            "/api/v1/ocr/documents",
            json={
                "document_id": "doc-1",
                "document_base64": "SGVsbG8=",
                "document_type": "evil_type",
            },
        )
        assert response.status_code == 400
        assert response.json()["detail"] == "Invalid document_type"
        _assert_no_leak(response, "evil_type")


# ──────────────────────────────────────────────────────────────────────
# POST /api/v1/tasks/{task_id}/process
# ──────────────────────────────────────────────────────────────────────


class TestTaskRouteErrors:
    """Ошибка обработки задачи не раскрывает детали n8n."""

    def test_internal_error_safe_detail(self, client, sample_task):
        repo = AsyncMock()
        repo.get_task_by_id = AsyncMock(return_value=sample_task)
        repo.update_task_state = AsyncMock(return_value=sample_task)
        n8n = AsyncMock()
        n8n.ocr_request = AsyncMock(side_effect=RuntimeError(SECRET_LEAK))
        _override(get_task_repository, repo)
        _override(get_n8n_client, n8n)

        response = client.post(f"/api/v1/tasks/{sample_task.id}/process")
        assert response.status_code == 500
        assert response.json()["detail"] == "Task processing failed"
        _assert_no_leak(response, SECRET_LEAK, "RuntimeError")

    def test_task_set_to_error_state(self, client, sample_task):
        """При ошибке задача переводится в state=error."""
        repo = AsyncMock()
        repo.get_task_by_id = AsyncMock(return_value=sample_task)
        repo.update_task_state = AsyncMock(return_value=sample_task)
        n8n = AsyncMock()
        n8n.ocr_request = AsyncMock(side_effect=RuntimeError("boom"))
        _override(get_task_repository, repo)
        _override(get_n8n_client, n8n)

        client.post(f"/api/v1/tasks/{sample_task.id}/process")
        states = [call.args[1] for call in repo.update_task_state.await_args_list]
        assert states == [State.PROCESSING, State.ERROR]


# ──────────────────────────────────────────────────────────────────────
# Incoming / Outgoing ELMA routes
# ──────────────────────────────────────────────────────────────────────


class TestElmaRoutesErrors:
    """Маршруты ELMA: безопасные ошибки и базовый функционал."""

    @pytest.mark.parametrize(
        ("path", "client_method", "expected_detail"),
        [
            (
                "/api/v1/incoming/documents",
                "get_documents_list",
                "Ошибка при получении списка входящих документов",
            ),
            (
                "/api/v1/outgoing/documents",
                "get_outgoing_documents_list",
                "Ошибка при получении списка исходящих документов",
            ),
        ],
    )
    def test_list_error_safe_detail(
        self, client, path, client_method, expected_detail
    ):
        elma = AsyncMock()
        setattr(elma, client_method, AsyncMock(side_effect=RuntimeError(SECRET_LEAK)))
        _override(get_elma_client, elma)

        response = client.post(path)
        assert response.status_code == 500
        assert response.json()["detail"] == expected_detail
        _assert_no_leak(response, SECRET_LEAK, "RuntimeError", "Traceback")

    def test_incoming_list_success(self, client):
        """Успешный список входящих документов валидируется в ElmaDocument."""
        elma = AsyncMock()
        elma.get_documents_list = AsyncMock(
            return_value=[
                {"__id": "doc-1", "__name": "Письмо", "url": "https://elma.example.com/file"},
                {"__id": "doc-2", "__name": "Без URL"},
            ]
        )
        _override(get_elma_client, elma)

        response = client.post("/api/v1/incoming/documents")
        assert response.status_code == 200
        data = response.json()
        assert [item["__id"] for item in data] == ["doc-1", "doc-2"]

    def test_outgoing_list_success(self, client):
        """Успешный список исходящих документов."""
        elma = AsyncMock()
        elma.get_outgoing_documents_list = AsyncMock(
            return_value=[{"__id": "out-1", "__name": "Исходящее", "signer": ["Иванов"]}]
        )
        _override(get_elma_client, elma)

        response = client.post("/api/v1/outgoing/documents")
        assert response.status_code == 200
        data = response.json()
        assert data[0]["__id"] == "out-1"

    def test_incoming_process_creates_task(self, client, sample_task):
        """Входящий документ с URL создаёт задачу с типом входящей корреспонденции."""
        elma = AsyncMock()
        elma.get_documents_list = AsyncMock(
            return_value=[
                {
                    "__id": "doc-1",
                    "__name": "Письмо",
                    "url": "https://elma.example.com/file/1",
                    "subject": "Тема",
                }
            ]
        )
        repo = AsyncMock()
        repo.add_task = AsyncMock(return_value=sample_task)
        _override(get_elma_client, elma)
        _override(get_task_repository, repo)

        response = client.post("/api/v1/incoming/doc-1/process")
        assert response.status_code == 200
        kwargs = repo.add_task.await_args.kwargs
        assert kwargs["document_id"] == "doc-1"
        assert kwargs["document_type"] == "incoming_correspondence"
        assert kwargs["call_type"] == CallType.FILL_RAG_INCOMING_CORRESPONDENCE
        assert kwargs["metadata"]["url"] == "https://elma.example.com/file/1"

    def test_outgoing_process_creates_task(self, client, sample_task):
        """Исходящий документ создаёт задачу с типом исходящей корреспонденции."""
        elma = AsyncMock()
        elma.get_outgoing_documents_list = AsyncMock(
            return_value=[{"__id": "out-1", "__name": "Исходящее", "signer": ["Иванов"]}]
        )
        repo = AsyncMock()
        repo.add_task = AsyncMock(return_value=sample_task)
        _override(get_elma_client, elma)
        _override(get_task_repository, repo)

        response = client.post("/api/v1/outgoing/out-1/process")
        assert response.status_code == 200
        kwargs = repo.add_task.await_args.kwargs
        assert kwargs["document_type"] == "outgoing_correspondence"
        assert kwargs["call_type"] == CallType.FILL_RAG_OUTGOING_CORRESPONDENCE
        assert kwargs["metadata"]["signer"] == ["Иванов"]

    def test_incoming_process_not_found(self, client):
        """Отсутствующий документ — 404."""
        elma = AsyncMock()
        elma.get_documents_list = AsyncMock(return_value=[])
        _override(get_elma_client, elma)
        _override(get_task_repository, AsyncMock())

        response = client.post("/api/v1/incoming/missing/process")
        assert response.status_code == 404

    def test_incoming_process_without_url(self, client):
        """Входящий документ без URL — 400."""
        elma = AsyncMock()
        elma.get_documents_list = AsyncMock(return_value=[{"__id": "doc-1"}])
        _override(get_elma_client, elma)
        _override(get_task_repository, AsyncMock())

        response = client.post("/api/v1/incoming/doc-1/process")
        assert response.status_code == 400

    def test_incoming_process_list_error_safe_detail(self, client):
        """Ошибка получения списка при /process — 500 без утечки."""
        elma = AsyncMock()
        elma.get_documents_list = AsyncMock(side_effect=RuntimeError(SECRET_LEAK))
        _override(get_elma_client, elma)
        _override(get_task_repository, AsyncMock())

        response = client.post("/api/v1/incoming/doc-1/process")
        assert response.status_code == 500
        _assert_no_leak(response, SECRET_LEAK)

    @pytest.mark.parametrize(
        ("path", "outgoing"),
        [("/api/v1/incoming/load", False), ("/api/v1/outgoing/load", True)],
    )
    def test_load_endpoints_delegate_to_use_case(self, client, path, outgoing):
        """Эндпоинты /load делегируют в LoadFromElmaUseCase с верным is_outgoing."""
        use_case = AsyncMock()
        use_case.execute = AsyncMock(
            return_value={"created_count": 1, "total_documents": 1, "errors_count": 0}
        )
        _override(get_load_from_elma_use_case, use_case)

        response = client.post(path)
        assert response.status_code == 200
        request = use_case.execute.await_args.args[0]
        assert request.is_outgoing is outgoing
        assert request.call_type == (
            "fill_rag_outgoing_correspondence"
            if outgoing
            else "fill_rag_incoming_correspondence"
        )


# ──────────────────────────────────────────────────────────────────────
# Direct OCR: /image, /pdf-scan, ""
# ──────────────────────────────────────────────────────────────────────


class TestDirectOcrErrorLeaks:
    """Все три эндпоинта прямой OCR используют общий helper и безопасные ошибки."""

    @pytest.mark.parametrize("path", ["/api/v1/ocr", "/api/v1/ocr/image", "/api/v1/ocr/pdf-scan"])
    def test_internal_error_safe_on_all_endpoints(self, client, path):
        from unittest.mock import patch

        n8n = AsyncMock()
        converter = MagicMock()
        registry = MagicMock()
        registry.is_valid.return_value = True
        _override(get_n8n_client, n8n)
        _override(get_document_converter, converter)
        _override(get_document_type_registry, registry)

        with patch(
            "app.presentation.api.routes.direct_ocr_routes.DirectOCRUseCase"
        ) as use_case_cls:
            use_case_cls.return_value.execute = AsyncMock(
                side_effect=RuntimeError(SECRET_LEAK)
            )
            response = client.post(
                path,
                json={
                    "document_id": "doc-1",
                    "document_base64": "SGVsbG8=",
                    "document_type": "contract",
                },
            )
        assert response.status_code == 500
        assert response.json()["detail"] == "Direct OCR processing failed"
        _assert_no_leak(response, SECRET_LEAK, "RuntimeError")

    @pytest.mark.parametrize("path", ["/api/v1/ocr", "/api/v1/ocr/image", "/api/v1/ocr/pdf-scan"])
    def test_value_error_safe_on_all_endpoints(self, client, path):
        from unittest.mock import patch

        n8n = AsyncMock()
        converter = MagicMock()
        registry = MagicMock()
        registry.is_valid.return_value = True
        _override(get_n8n_client, n8n)
        _override(get_document_converter, converter)
        _override(get_document_type_registry, registry)

        with patch(
            "app.presentation.api.routes.direct_ocr_routes.DirectOCRUseCase"
        ) as use_case_cls:
            use_case_cls.return_value.execute = AsyncMock(
                side_effect=ValueError(SECRET_LEAK)
            )
            response = client.post(
                path,
                json={
                    "document_id": "doc-1",
                    "document_base64": "SGVsbG8=",
                    "document_type": "contract",
                },
            )
        assert response.status_code == 400
        assert response.json()["detail"] == "Invalid document"
        _assert_no_leak(response, SECRET_LEAK)

    @pytest.mark.parametrize("path", ["/api/v1/ocr/image", "/api/v1/ocr/pdf-scan"])
    def test_use_case_called_with_document_fields(self, client, path):
        """Общий helper передаёт document_id/base64/type в DirectOCRUseCase."""
        from unittest.mock import patch

        n8n = AsyncMock()
        converter = MagicMock()
        registry = MagicMock()
        registry.is_valid.return_value = True
        _override(get_n8n_client, n8n)
        _override(get_document_converter, converter)
        _override(get_document_type_registry, registry)

        with patch(
            "app.presentation.api.routes.direct_ocr_routes.DirectOCRUseCase"
        ) as use_case_cls:
            use_case_cls.return_value.execute = AsyncMock(return_value={"ok": True})
            response = client.post(
                path,
                json={
                    "document_id": "doc-42",
                    "document_base64": "SGVsbG8=",
                    "document_type": "contract",
                },
            )
        assert response.status_code == 200
        assert response.json() == {"ok": True}
        use_case_cls.assert_called_once_with(n8n, converter)
        use_case_cls.return_value.execute.assert_awaited_once_with(
            document_id="doc-42",
            document_base64="SGVsbG8=",
            document_type="contract",
        )


# ──────────────────────────────────────────────────────────────────────
# Recognition: ValueError не раскрывает текст
# ──────────────────────────────────────────────────────────────────────


class TestRecognitionErrorLeaks:
    """Recognition: 400/500 без внутреннего текста."""

    def test_value_error_safe_detail(self, client):
        n8n = AsyncMock()
        n8n.recognize_document = AsyncMock(return_value={})  # нет raw_text → ValueError
        converter = MagicMock()
        converter.detect_document_type.return_value = MagicMock(value="pdf")
        _override(get_n8n_client, n8n)
        _override(get_document_converter, converter)

        response = client.post(
            "/api/v1/ocr/recognize",
            json={"document_base64": "SGVsbG8="},
        )
        assert response.status_code == 400
        assert response.json()["detail"] == "Invalid document"
        _assert_no_leak(response, "raw_text")


# ──────────────────────────────────────────────────────────────────────
# Vectorize: ValueError → 400, прочие → 500 без утечки
# ──────────────────────────────────────────────────────────────────────


class TestVectorizeErrorLeaks:
    """POST /api/v1/vectors: безопасные 400/500."""

    def _setup(self, chunking):
        from app.presentation.api.deps import (
            get_chunking_service,
            get_document_vector_repository,
            get_embedding_client,
        )

        _override(get_chunking_service, chunking)
        _override(get_embedding_client, AsyncMock())
        _override(get_document_vector_repository, AsyncMock())

    def test_value_error_returns_400_safe(self, client):
        chunking = MagicMock()
        chunking.split_iter = MagicMock(side_effect=ValueError(SECRET_LEAK))
        self._setup(chunking)

        response = client.post(
            "/api/v1/vectors",
            json={"document_id": "doc-1", "content": "текст"},
        )
        assert response.status_code == 400
        assert response.json()["detail"] == "Invalid document"
        _assert_no_leak(response, SECRET_LEAK)

    def test_internal_error_safe_detail(self, client):
        chunking = MagicMock()
        chunking.split_iter = MagicMock(side_effect=RuntimeError(SECRET_LEAK))
        self._setup(chunking)

        response = client.post(
            "/api/v1/vectors",
            json={"document_id": "doc-1", "content": "текст"},
        )
        assert response.status_code == 500
        assert response.json()["detail"] == "Ошибка при векторизации документа"
        _assert_no_leak(response, SECRET_LEAK, "RuntimeError")
