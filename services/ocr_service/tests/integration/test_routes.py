"""
Integration tests for OCR service routes (Clean Architecture).

Tests cover all major endpoints:
- Recognition (POST /api/v1/ocr/recognize)
- Tasks (GET/POST/DELETE /api/v1/tasks/*)
- Documents (POST /api/v1/ocr/documents)
- Convert (POST /api/v1/convert)
- Vectors (POST /api/v1/vectors)
- Direct OCR (POST /api/v1/ocr, /api/v1/ocr/image, /api/v1/ocr/pdf-scan)
- Auth (POST /token)

Dependencies are mocked via FastAPI's app.dependency_overrides.
"""

import pytest
from fastapi.testclient import TestClient
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4
from datetime import datetime, timezone, timedelta

from main import app
from app.presentation.api.deps import (
    get_current_user,
    get_n8n_client,
    get_document_converter,
    get_task_repository,
    get_document_vector_repository,
    get_elma_client,
    get_embedding_client,
    get_chunking_service,
    get_document_type_registry,
)
from app.presentation.schemas.schemas import Task, State, CallType
from app.domain.enums.document_type import DocumentType


# ──────────────────────────────────────────────────────────────────────
# Fixtures
# ──────────────────────────────────────────────────────────────────────

@pytest.fixture(autouse=True)
def _clean_overrides():
    """Ensure dependency_overrides are cleared after each test."""
    yield
    app.dependency_overrides.clear()


@pytest.fixture
def mock_user():
    """Mock user payload returned by get_current_user."""
    return {"sub": "test_user", "role": "admin"}


@pytest.fixture
def client(mock_user):
    """
    FastAPI TestClient with auth overridden.
    All tests using this fixture skip JWT verification.
    """
    async def _override_auth():
        return mock_user
    app.dependency_overrides[get_current_user] = _override_auth
    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture
def client_no_auth():
    """TestClient without auth override (for testing 401/403)."""
    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture
def sample_task():
    """Sample Task model for testing."""
    now = datetime.now(timezone.utc)
    return Task(
        id=uuid4(),
        document_id="doc-123",
        document_type="contract",
        state=State.WAITING,
        retry_count=0,
        base64_document=["page1_base64"],
        call_type=CallType.OCR,
        created_at=now,
        updated_at=now,
    )


def _make_valid_token() -> str:
    """Generate a valid JWT for tests that need real auth header."""
    from app.core.security import create_access_token
    return create_access_token(data={"sub": "test_user"})


# ──────────────────────────────────────────────────────────────────────
# Auth endpoint (POST /token)
# ──────────────────────────────────────────────────────────────────────

class TestAuthRoutes:
    """Tests for authentication endpoint."""

    @pytest.fixture
    def configured_auth(self, monkeypatch):
        """Настраивает OCR_AUTH_USERNAME/PASSWORD для теста."""
        from app.core.config import settings
        monkeypatch.setattr(settings, "ocr_auth_username", "admin")
        monkeypatch.setattr(settings, "ocr_auth_password", "s3cr3t-pass")
        # По умолчанию токены бессрочные; фиксируем явно, чтобы тест не
        # зависел от ACCESS_TOKEN_EXPIRE_MINUTES в .env.
        monkeypatch.setattr(settings, "access_token_expire_minutes", 0)
        return "admin", "s3cr3t-pass"

    def test_login_success(self, configured_auth):
        """POST /token returns бессрочный JWT (без exp) on valid credentials."""
        import jwt
        from app.core.config import settings

        client = TestClient(app, raise_server_exceptions=False)
        response = client.post(
            "/token",
            json={"username": "admin", "password": "s3cr3t-pass"},
        )
        assert response.status_code == 200
        data = response.json()
        assert "access_token" in data
        assert data["token_type"] == "bearer"
        payload = jwt.decode(
            data["access_token"],
            settings.jwt_secret,
            algorithms=[settings.jwt_algorithm],
            options={"require": ["iat", "sub"]},
        )
        assert payload["sub"] == "admin"
        assert "exp" not in payload

    def test_login_issued_token_accepted_by_protected_route(
        self, configured_auth, client_no_auth
    ):
        """Токен из /token проходит verify_token на защищённом эндпоинте."""
        from app.core.security import verify_token

        response = client_no_auth.post(
            "/token",
            json={"username": "admin", "password": "s3cr3t-pass"},
        )
        assert response.status_code == 200
        token = response.json()["access_token"]
        payload = verify_token(token)
        assert payload is not None
        assert payload["sub"] == "admin"

    def test_login_wrong_password_returns_401(self, configured_auth):
        """POST /token returns 401 on wrong password (never 200)."""
        client = TestClient(app, raise_server_exceptions=False)
        response = client.post(
            "/token",
            json={"username": "admin", "password": "wrong-password"},
        )
        assert response.status_code == 401
        assert "access_token" not in response.json()
        assert "s3cr3t-pass" not in response.text

    def test_login_wrong_username_returns_401(self, configured_auth):
        """POST /token returns 401 on wrong username."""
        client = TestClient(app, raise_server_exceptions=False)
        response = client.post(
            "/token",
            json={"username": "not-admin", "password": "s3cr3t-pass"},
        )
        assert response.status_code == 401

    def test_login_any_credentials_are_not_accepted(self, configured_auth):
        """Прежний обход «любые credentials» закрыт: случайные креды — 401."""
        client = TestClient(app, raise_server_exceptions=False)
        for username, password in [
            ("admin", "secret"),
            ("user", "user"),
            ("", ""),
            ("admin ", "s3cr3t-pass"),
        ]:
            response = client.post(
                "/token",
                json={"username": username, "password": password},
            )
            assert response.status_code in (400, 401)
            assert response.status_code != 200

    def test_login_not_configured_returns_503(self, monkeypatch):
        """Если OCR_AUTH_* не заданы, POST /token возвращает 503."""
        from app.core.config import settings
        monkeypatch.setattr(settings, "ocr_auth_username", "")
        monkeypatch.setattr(settings, "ocr_auth_password", "")

        client = TestClient(app, raise_server_exceptions=False)
        response = client.post(
            "/token",
            json={"username": "admin", "password": "secret"},
        )
        assert response.status_code == 503
        assert response.json()["detail"] == "Authentication is not configured"
        assert "access_token" not in response.json()

    @pytest.mark.parametrize(
        ("username", "password"),
        [
            ("admin", ""),
            ("", "s3cr3t-pass"),
        ],
    )
    def test_login_partial_config_returns_503(
        self, monkeypatch, username: str, password: str
    ):
        """Задан только один из OCR_AUTH_* — аутентификация не настроена (503)."""
        from app.core.config import settings
        monkeypatch.setattr(settings, "ocr_auth_username", username)
        monkeypatch.setattr(settings, "ocr_auth_password", password)

        client = TestClient(app, raise_server_exceptions=False)
        response = client.post(
            "/token",
            json={"username": "admin", "password": "s3cr3t-pass"},
        )
        assert response.status_code == 503

    def test_login_empty_username(self, configured_auth):
        """POST /token returns 400 when username is empty."""
        client = TestClient(app, raise_server_exceptions=False)
        response = client.post("/token", json={"username": "", "password": "x"})
        assert response.status_code == 400

    def test_login_empty_password(self, configured_auth):
        """POST /token returns 400 when password is empty."""
        client = TestClient(app, raise_server_exceptions=False)
        response = client.post("/token", json={"username": "admin", "password": ""})
        assert response.status_code == 400

    def test_login_non_ascii_credentials_do_not_crash(self, configured_auth):
        """Не-ASCII логин/пароль не роняют secrets.compare_digest (401, не 500)."""
        client = TestClient(app, raise_server_exceptions=False)
        response = client.post(
            "/token",
            json={"username": "админ", "password": "пароль"},
        )
        assert response.status_code == 401

    def test_login_returns_503_when_jwt_not_configured(
        self, configured_auth, monkeypatch
    ):
        """Верные креды, но невалидный JWT_SECRET — 503 без утечки деталей."""
        from app.core.config import settings
        monkeypatch.setattr(settings, "jwt_secret", "")

        client = TestClient(app, raise_server_exceptions=False)
        response = client.post(
            "/token",
            json={"username": "admin", "password": "s3cr3t-pass"},
        )
        assert response.status_code == 503
        assert "JWT_SECRET" not in response.text


# ──────────────────────────────────────────────────────────────────────
# Auth required (401 when no token)
# ──────────────────────────────────────────────────────────────────────

class TestAuthRequired:
    """Verify that protected endpoints return 401 without valid token."""

    def test_recognize_requires_auth(self, client_no_auth):
        """POST /api/v1/ocr/recognize returns 401 without token."""
        response = client_no_auth.post(
            "/api/v1/ocr/recognize",
            json={"document_base64": "SGVsbG8="},
        )
        assert response.status_code == 401

    def test_get_tasks_requires_auth(self, client_no_auth):
        """GET /api/v1/tasks returns 401 without token."""
        response = client_no_auth.get("/api/v1/tasks")
        assert response.status_code == 401

    def test_convert_requires_auth(self, client_no_auth):
        """POST /api/v1/convert returns 401 without token."""
        response = client_no_auth.post(
            "/api/v1/convert",
            json={"document_base64": "SGVsbG8="},
        )
        assert response.status_code == 401

    def test_vectors_requires_auth(self, client_no_auth):
        """POST /api/v1/vectors returns 401 without token."""
        response = client_no_auth.post(
            "/api/v1/vectors",
            json={"document_id": "doc-1", "content": "text"},
        )
        assert response.status_code == 401

    def test_documents_requires_auth(self, client_no_auth):
        """POST /api/v1/ocr/documents returns 401 without token."""
        response = client_no_auth.post(
            "/api/v1/ocr/documents",
            json={"document_id": "doc-1", "document_base64": "SGVsbG8="},
        )
        assert response.status_code == 401

    def test_complete_task_requires_auth(self, client_no_auth):
        """POST /api/v1/tasks/{task_id}/complete returns 401 without token."""
        response = client_no_auth.post(f"/api/v1/tasks/{uuid4()}/complete")
        assert response.status_code == 401

    def test_complete_task_with_valid_token_reaches_endpoint(
        self, client_no_auth, monkeypatch
    ):
        """Валидный JWT из /token (как у n8n) пропускается на /complete."""
        from app.core.config import settings

        monkeypatch.setattr(settings, "ocr_auth_username", "admin")
        monkeypatch.setattr(settings, "ocr_auth_password", "pass")
        response = client_no_auth.post(
            "/token",
            json={"username": "admin", "password": "pass"},
        )
        assert response.status_code == 200
        token = response.json()["access_token"]

        mock_repo = AsyncMock()
        mock_repo.get_task_by_id = AsyncMock(return_value=None)

        async def _override_repo():
            return mock_repo

        app.dependency_overrides[get_task_repository] = _override_repo
        response = client_no_auth.post(
            f"/api/v1/tasks/{uuid4()}/complete",
            headers={"Authorization": f"Bearer {token}"},
        )
        # Авторизация пройдена, задача не найдена → 404 (а не 401).
        assert response.status_code == 404

    def test_common_token_accepted_on_protected_route(
        self, client_no_auth, monkeypatch
    ):
        """Общий COMMON_API_TOKEN (ELMA) проходит на защищённый маршрут."""
        from app.core.config import settings

        common_token = "c" * 64
        monkeypatch.setattr(settings, "common_api_token", common_token)

        mock_repo = AsyncMock()
        mock_repo.get_tasks_by_state = AsyncMock(return_value=[])

        async def _override_repo():
            return mock_repo

        app.dependency_overrides[get_task_repository] = _override_repo
        response = client_no_auth.get(
            "/api/v1/tasks",
            headers={"Authorization": f"Bearer {common_token}"},
        )
        assert response.status_code == 200
        assert response.json() == []

    def test_common_token_does_not_break_jwt(self, client_no_auth, monkeypatch):
        """JWT продолжает работать, когда задан и COMMON_API_TOKEN."""
        from app.core.config import settings

        monkeypatch.setattr(settings, "common_api_token", "c" * 64)
        token = _make_valid_token()

        mock_repo = AsyncMock()
        mock_repo.get_tasks_by_state = AsyncMock(return_value=[])

        async def _override_repo():
            return mock_repo

        app.dependency_overrides[get_task_repository] = _override_repo
        response = client_no_auth.get(
            "/api/v1/tasks",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert response.status_code == 200


# ──────────────────────────────────────────────────────────────────────
# Recognition (POST /api/v1/ocr/recognize)
# ──────────────────────────────────────────────────────────────────────

class TestRecognitionRoutes:
    """Tests for recognition endpoint."""

    def test_recognize_document_success(self, client):
        """POST /api/v1/ocr/recognize returns extracted text."""
        mock_n8n = AsyncMock()
        mock_n8n.recognize_document = AsyncMock(
            return_value={"raw_text": "Распознанный текст документа"}
        )
        mock_converter = MagicMock()
        mock_converter.detect_document_type.return_value = MagicMock(value="pdf")

        async def _override_n8n():
            return mock_n8n

        async def _override_converter():
            return mock_converter

        app.dependency_overrides[get_n8n_client] = _override_n8n
        app.dependency_overrides[get_document_converter] = _override_converter

        response = client.post(
            "/api/v1/ocr/recognize",
            json={"document_base64": "SGVsbG8gV29ybGQ="},
        )
        assert response.status_code == 200
        data = response.json()
        assert "extracted_text" in data
        assert data["extracted_text"] == "Распознанный текст документа"

    def test_recognize_document_invalid_request(self, client):
        """POST /api/v1/ocr/recognize returns 422 on missing required field."""
        response = client.post(
            "/api/v1/ocr/recognize",
            json={"invalid_field": "value"},
        )
        assert response.status_code == 422

    def test_recognize_document_empty_base64(self, client):
        """POST /api/v1/ocr/recognize returns 422 on empty base64."""
        response = client.post(
            "/api/v1/ocr/recognize",
            json={"document_base64": ""},
        )
        assert response.status_code == 422

    def test_recognize_document_internal_error(self, client):
        """POST /api/v1/ocr/recognize returns 500 on use case failure."""
        mock_n8n = AsyncMock()
        mock_n8n.recognize_document = AsyncMock(side_effect=RuntimeError("n8n down"))
        mock_converter = MagicMock()
        mock_converter.detect_document_type.return_value = MagicMock(value="pdf")

        async def _override_n8n():
            return mock_n8n

        async def _override_converter():
            return mock_converter

        app.dependency_overrides[get_n8n_client] = _override_n8n
        app.dependency_overrides[get_document_converter] = _override_converter

        response = client.post(
            "/api/v1/ocr/recognize",
            json={"document_base64": "SGVsbG8gV29ybGQ="},
        )
        assert response.status_code == 500
        detail = response.json()["detail"]
        assert "Recognition failed" in detail
        # Внутренний текст исключения не должен утекать в ответ.
        assert "n8n down" not in response.text
        assert "RuntimeError" not in response.text


# ──────────────────────────────────────────────────────────────────────
# Tasks (GET/POST/DELETE /api/v1/tasks/*)
# ──────────────────────────────────────────────────────────────────────

class TestTaskRoutes:
    """Tests for task management endpoints."""

    def test_get_tasks_success(self, client, sample_task):
        """GET /api/v1/tasks returns list of tasks."""
        mock_repo = AsyncMock()
        mock_repo.get_tasks_by_state = AsyncMock(return_value=[sample_task])

        async def _override_repo():
            return mock_repo

        app.dependency_overrides[get_task_repository] = _override_repo

        response = client.get("/api/v1/tasks?state=waiting")
        assert response.status_code == 200
        data = response.json()
        assert isinstance(data, list)
        assert len(data) == 1
        assert data[0]["id"] == str(sample_task.id)

    def test_get_tasks_no_filter(self, client, sample_task):
        """GET /api/v1/tasks without state filter returns tasks from all states."""
        mock_repo = AsyncMock()
        mock_repo.get_tasks_by_state = AsyncMock(return_value=[sample_task])

        async def _override_repo():
            return mock_repo

        app.dependency_overrides[get_task_repository] = _override_repo

        response = client.get("/api/v1/tasks")
        assert response.status_code == 200
        data = response.json()
        assert isinstance(data, list)

    def test_get_task_by_id_success(self, client, sample_task):
        """GET /api/v1/tasks/{task_id} returns task by ID."""
        mock_repo = AsyncMock()
        mock_repo.get_task_by_id = AsyncMock(return_value=sample_task)

        async def _override_repo():
            return mock_repo

        app.dependency_overrides[get_task_repository] = _override_repo

        response = client.get(f"/api/v1/tasks/{sample_task.id}")
        assert response.status_code == 200
        data = response.json()
        assert data["id"] == str(sample_task.id)
        assert data["document_id"] == "doc-123"

    def test_get_task_by_id_not_found(self, client):
        """GET /api/v1/tasks/{task_id} returns 404 when task doesn't exist."""
        mock_repo = AsyncMock()
        mock_repo.get_task_by_id = AsyncMock(return_value=None)

        async def _override_repo():
            return mock_repo

        app.dependency_overrides[get_task_repository] = _override_repo

        response = client.get(f"/api/v1/tasks/{uuid4()}")
        assert response.status_code == 404

    def test_get_next_waiting_task_success(self, client, sample_task):
        """GET /api/v1/tasks/queue returns next waiting task."""
        mock_repo = AsyncMock()
        mock_repo.get_next_waiting_task = AsyncMock(return_value=sample_task)

        async def _override_repo():
            return mock_repo

        app.dependency_overrides[get_task_repository] = _override_repo

        response = client.get("/api/v1/tasks/queue")
        assert response.status_code == 200
        data = response.json()
        assert data["id"] == str(sample_task.id)

    def test_get_next_waiting_task_empty_queue(self, client):
        """GET /api/v1/tasks/queue returns 404 when queue is empty."""
        mock_repo = AsyncMock()
        mock_repo.get_next_waiting_task = AsyncMock(return_value=None)

        async def _override_repo():
            return mock_repo

        app.dependency_overrides[get_task_repository] = _override_repo

        response = client.get("/api/v1/tasks/queue")
        assert response.status_code == 404

    def test_process_task_success(self, client, sample_task):
        """POST /api/v1/tasks/{task_id}/process starts OCR processing."""
        updated_task = sample_task.model_copy(update={
            "state": State.COMPLETED,
            "updated_at": datetime.now(timezone.utc),
        })
        mock_repo = AsyncMock()
        mock_repo.get_task_by_id = AsyncMock(return_value=sample_task)
        mock_repo.update_task_state = AsyncMock(return_value=updated_task)

        mock_n8n = AsyncMock()
        mock_n8n.ocr_request = AsyncMock(return_value={"status": "ok"})

        async def _override_repo():
            return mock_repo

        async def _override_n8n():
            return mock_n8n

        app.dependency_overrides[get_task_repository] = _override_repo
        app.dependency_overrides[get_n8n_client] = _override_n8n

        response = client.post(f"/api/v1/tasks/{sample_task.id}/process")
        assert response.status_code == 200
        data = response.json()
        assert data["task_id"] == str(sample_task.id)
        assert data["state"] == State.COMPLETED

    def test_process_task_not_found(self, client):
        """POST /api/v1/tasks/{task_id}/process returns 404 when task doesn't exist."""
        mock_repo = AsyncMock()
        mock_repo.get_task_by_id = AsyncMock(return_value=None)

        async def _override_repo():
            return mock_repo

        app.dependency_overrides[get_task_repository] = _override_repo

        response = client.post(f"/api/v1/tasks/{uuid4()}/process")
        assert response.status_code == 404

    def test_complete_task_success(self, client, sample_task):
        """POST /api/v1/tasks/{task_id}/complete marks task as completed (auth required)."""
        updated_task = sample_task.model_copy(update={
            "state": State.COMPLETED,
            "updated_at": datetime.now(timezone.utc),
        })
        mock_repo = AsyncMock()
        mock_repo.get_task_by_id = AsyncMock(return_value=sample_task)
        mock_repo.update_task_state = AsyncMock(return_value=updated_task)

        async def _override_repo():
            return mock_repo

        app.dependency_overrides[get_task_repository] = _override_repo

        # Эндпоинт требует JWT: клиент с override авторизации (как n8n с Bearer).
        response = client.post(f"/api/v1/tasks/{sample_task.id}/complete")
        assert response.status_code == 200
        data = response.json()
        assert data["state"] == State.COMPLETED

    def test_complete_task_not_found(self, client):
        """POST /api/v1/tasks/{task_id}/complete returns 404 when task doesn't exist."""
        mock_repo = AsyncMock()
        mock_repo.get_task_by_id = AsyncMock(return_value=None)

        async def _override_repo():
            return mock_repo

        app.dependency_overrides[get_task_repository] = _override_repo

        response = client.post(f"/api/v1/tasks/{uuid4()}/complete")
        assert response.status_code == 404

    def test_delete_task_success(self, client):
        """DELETE /api/v1/tasks/{task_id} deletes task and returns status."""
        mock_repo = AsyncMock()
        mock_repo.remove_task = AsyncMock(return_value=True)
        task_id = uuid4()

        async def _override_repo():
            return mock_repo

        app.dependency_overrides[get_task_repository] = _override_repo

        response = client.delete(f"/api/v1/tasks/{task_id}")
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "deleted"
        assert data["task_id"] == str(task_id)

    def test_delete_task_not_found(self, client):
        """DELETE /api/v1/tasks/{task_id} returns 404 when task doesn't exist."""
        mock_repo = AsyncMock()
        mock_repo.remove_task = AsyncMock(return_value=False)
        task_id = uuid4()

        async def _override_repo():
            return mock_repo

        app.dependency_overrides[get_task_repository] = _override_repo

        response = client.delete(f"/api/v1/tasks/{task_id}")
        assert response.status_code == 404


# ──────────────────────────────────────────────────────────────────────
# Documents (POST /api/v1/ocr/documents)
# ──────────────────────────────────────────────────────────────────────

class TestDocumentRoutes:
    """Tests for document processing endpoint."""

    def test_process_document_success(self, client):
        """POST /api/v1/ocr/documents accepts document for processing."""
        mock_repo = AsyncMock()
        mock_repo.add_task = AsyncMock()
        mock_converter = MagicMock()
        mock_converter.detect_document_type.return_value = MagicMock(value="image")
        mock_registry = MagicMock()
        mock_registry.is_valid.return_value = True

        async def _override_repo():
            return mock_repo

        async def _override_converter():
            return mock_converter

        def _override_registry():
            return mock_registry

        app.dependency_overrides[get_task_repository] = _override_repo
        app.dependency_overrides[get_document_converter] = _override_converter
        app.dependency_overrides[get_document_type_registry] = _override_registry

        response = client.post(
            "/api/v1/ocr/documents",
            json={
                "document_id": "doc-123",
                "document_base64": "SGVsbG8gV29ybGQ=",
                "document_type": "contract",
            },
        )
        assert response.status_code == 202
        data = response.json()
        assert data["status"] == "accepted"
        assert data["document_id"] == "doc-123"

    def test_process_document_invalid_type(self, client):
        """POST /api/v1/ocr/documents returns 400 for invalid document type."""
        mock_registry = MagicMock()
        mock_registry.is_valid.return_value = False

        def _override_registry():
            return mock_registry

        app.dependency_overrides[get_document_type_registry] = _override_registry

        response = client.post(
            "/api/v1/ocr/documents",
            json={
                "document_id": "doc-123",
                "document_base64": "SGVsbG8gV29ybGQ=",
                "document_type": "invalid_type",
            },
        )
        assert response.status_code == 400
        assert "Invalid document_type" in response.json()["detail"]

    def test_process_document_missing_base64(self, client):
        """POST /api/v1/ocr/documents returns 422 when base64 is missing."""
        response = client.post(
            "/api/v1/ocr/documents",
            json={"document_id": "doc-123"},
        )
        assert response.status_code == 422

    def test_process_document_null_type_is_valid(self, client):
        """POST /api/v1/ocr/documents accepts None document_type (auto-detect)."""
        mock_repo = AsyncMock()
        mock_repo.add_task = AsyncMock()
        mock_converter = MagicMock()
        mock_converter.detect_document_type.return_value = MagicMock(value="pdf")
        mock_registry = MagicMock()
        mock_registry.is_valid.return_value = True  # None is always valid

        async def _override_repo():
            return mock_repo

        async def _override_converter():
            return mock_converter

        def _override_registry():
            return mock_registry

        app.dependency_overrides[get_task_repository] = _override_repo
        app.dependency_overrides[get_document_converter] = _override_converter
        app.dependency_overrides[get_document_type_registry] = _override_registry

        response = client.post(
            "/api/v1/ocr/documents",
            json={
                "document_id": "doc-123",
                "document_base64": "SGVsbG8gV29ybGQ=",
            },
        )
        assert response.status_code == 202


# ──────────────────────────────────────────────────────────────────────
# Convert (POST /api/v1/convert)
# ──────────────────────────────────────────────────────────────────────

class TestConvertRoutes:
    """Tests for document conversion endpoint."""

    def test_convert_document_success(self, client):
        """POST /api/v1/convert converts document and returns pages."""
        from app.infrastructure.converters.document_converter import DocumentType
        mock_converter = MagicMock()
        mock_converter.detect_document_type.return_value = DocumentType.PDF
        mock_converter.convert_pdf_to_images.return_value = ["page1_base64", "page2_base64"]

        async def _override_converter():
            return mock_converter

        app.dependency_overrides[get_document_converter] = _override_converter

        response = client.post(
            "/api/v1/convert",
            json={"document_base64": "SGVsbG8gV29ybGQ="},
        )
        assert response.status_code == 200
        data = response.json()
        assert data["document_type"] == "pdf"
        assert len(data["document_sheets"]) == 2

    def test_convert_document_invalid(self, client):
        """POST /api/v1/convert returns 400 for unsupported document type."""
        mock_converter = MagicMock()
        mock_converter.detect_document_type.side_effect = ValueError("Unsupported format")

        async def _override_converter():
            return mock_converter

        app.dependency_overrides[get_document_converter] = _override_converter

        response = client.post(
            "/api/v1/convert",
            json={"document_base64": "SGVsbG8gV29ybGQ="},
        )
        assert response.status_code == 400
        # Безопасное сообщение: внутренний текст ValueError не раскрывается.
        assert response.json()["detail"] == "Invalid document"
        assert "Unsupported format" not in response.text

    def test_convert_unsupported_container_returns_415(self, client):
        """Архив или медиафайл — 415 (пропуск), а не 500 (сбой конвертации).

        По этому коду n8n помечает документ пропущенным вместо лестницы
        повторов; текст детали служит маркером ветвления в analyzis_corr_errors.
        """
        mock_converter = MagicMock()
        mock_converter.detect_document_type.return_value = DocumentType.UNSUPPORTED

        async def _override_converter():
            return mock_converter

        app.dependency_overrides[get_document_converter] = _override_converter

        response = client.post(
            "/api/v1/convert",
            json={"document_base64": "UEsDBAoAAAAAAAEAAAAAAAAAAAAAAAA="},
        )
        assert response.status_code == 415
        assert response.json()["detail"] == "Unsupported container"

    def test_convert_document_empty_base64(self, client):
        """POST /api/v1/convert returns 422 on empty base64."""
        response = client.post(
            "/api/v1/convert",
            json={"document_base64": ""},
        )
        assert response.status_code == 422

    def test_convert_document_internal_error(self, client):
        """POST /api/v1/convert returns 500 on unexpected error."""
        mock_converter = MagicMock()
        mock_converter.detect_document_type.side_effect = RuntimeError("LibreOffice crashed")

        async def _override_converter():
            return mock_converter

        app.dependency_overrides[get_document_converter] = _override_converter

        response = client.post(
            "/api/v1/convert",
            json={"document_base64": "SGVsbG8gV29ybGQ="},
        )
        assert response.status_code == 500
        assert "conversion failed" in response.json()["detail"].lower()
        assert "LibreOffice crashed" not in response.text
        assert "RuntimeError" not in response.text


# ──────────────────────────────────────────────────────────────────────
# Vectors (POST /api/v1/vectors)
# ──────────────────────────────────────────────────────────────────────

class TestVectorRoutes:
    """Tests for document vectorization endpoint."""

    def test_vectorize_document_success(self, client):
        """POST /api/v1/vectors vectorizes text and returns chunks count."""
        mock_chunking = MagicMock()
        mock_chunking.split_iter = MagicMock(return_value=iter(["chunk1", "chunk2", "chunk3"]))

        mock_embedding = AsyncMock()
        mock_embedding.embed_batch = AsyncMock(
            return_value=[[0.1, 0.2], [0.3, 0.4], [0.5, 0.6]]
        )

        mock_repo = AsyncMock()
        mock_repo.save_all = AsyncMock(return_value=3)

        async def _override_chunking():
            return mock_chunking

        async def _override_embedding():
            return mock_embedding

        async def _override_repo():
            return mock_repo

        app.dependency_overrides[get_chunking_service] = _override_chunking
        app.dependency_overrides[get_embedding_client] = _override_embedding
        app.dependency_overrides[get_document_vector_repository] = _override_repo

        response = client.post(
            "/api/v1/vectors",
            json={
                "document_id": "doc-123",
                "content": "Текст документа для векторизации",
            },
        )
        assert response.status_code == 200
        data = response.json()
        assert data["document_id"] == "doc-123"
        assert data["chunks_count"] == 3

    def test_vectorize_document_missing_content(self, client):
        """POST /api/v1/vectors returns 422 when content is missing."""
        response = client.post(
            "/api/v1/vectors",
            json={"document_id": "doc-123"},
        )
        assert response.status_code == 422

    def test_vectorize_document_empty_content(self, client):
        """POST /api/v1/vectors returns 422 when content is empty."""
        response = client.post(
            "/api/v1/vectors",
            json={"document_id": "doc-123", "content": ""},
        )
        assert response.status_code == 422

    def test_vectorize_document_with_metadata(self, client):
        """POST /api/v1/vectors accepts optional metadata fields."""
        mock_chunking = MagicMock()
        mock_chunking.split_iter = MagicMock(return_value=iter(["chunk1"]))

        mock_embedding = AsyncMock()
        mock_embedding.embed_batch = AsyncMock(return_value=[[0.1, 0.2]])

        mock_repo = AsyncMock()
        mock_repo.save_all = AsyncMock(return_value=1)

        async def _override_chunking():
            return mock_chunking

        async def _override_embedding():
            return mock_embedding

        async def _override_repo():
            return mock_repo

        app.dependency_overrides[get_chunking_service] = _override_chunking
        app.dependency_overrides[get_embedding_client] = _override_embedding
        app.dependency_overrides[get_document_vector_repository] = _override_repo

        response = client.post(
            "/api/v1/vectors",
            json={
                "document_id": "doc-123",
                "content": "Текст документа",
                "response_id": "resp-1",
                "counterparty_id": "cp-1",
                "metadata": {"source": "elma"},
            },
        )
        assert response.status_code == 200
        data = response.json()
        assert data["chunks_count"] == 1

    def test_vectorize_document_internal_error(self, client):
        """POST /api/v1/vectors returns 500 on unexpected error."""
        mock_chunking = MagicMock()
        mock_chunking.split_iter = MagicMock(side_effect=RuntimeError("OOM"))

        mock_embedding = AsyncMock()
        mock_repo = AsyncMock()

        async def _override_chunking():
            return mock_chunking

        async def _override_embedding():
            return mock_embedding

        async def _override_repo():
            return mock_repo

        app.dependency_overrides[get_chunking_service] = _override_chunking
        app.dependency_overrides[get_embedding_client] = _override_embedding
        app.dependency_overrides[get_document_vector_repository] = _override_repo

        response = client.post(
            "/api/v1/vectors",
            json={
                "document_id": "doc-123",
                "content": "Текст документа",
            },
        )
        assert response.status_code == 500


# ──────────────────────────────────────────────────────────────────────
# Direct OCR (POST /api/v1/ocr, /api/v1/ocr/image, /api/v1/ocr/pdf-scan)
# ──────────────────────────────────────────────────────────────────────

class TestDirectOCRRoutes:
    """Tests for direct OCR endpoints."""

    def _setup_direct_ocr_deps(self, use_case_result=None):
        """Helper to set up dependencies for direct OCR tests."""
        mock_n8n = AsyncMock()
        mock_converter = MagicMock()
        mock_converter.detect_document_type.return_value = MagicMock(value="image")
        mock_registry = MagicMock()
        mock_registry.is_valid.return_value = True

        async def _override_n8n():
            return mock_n8n

        async def _override_converter():
            return mock_converter

        def _override_registry():
            return mock_registry

        app.dependency_overrides[get_n8n_client] = _override_n8n
        app.dependency_overrides[get_document_converter] = _override_converter
        app.dependency_overrides[get_document_type_registry] = _override_registry

        return mock_n8n, mock_converter, mock_registry

    def test_direct_ocr_success(self, client):
        """POST /api/v1/ocr performs universal direct OCR."""
        self._setup_direct_ocr_deps()

        # Patch the DirectOCRUseCase.execute to return a controlled result
        with patch(
            "app.presentation.api.routes.direct_ocr_routes.DirectOCRUseCase"
        ) as MockUseCase:
            instance = MockUseCase.return_value
            instance.execute = AsyncMock(return_value={"raw_text": "Текст", "status": "ok"})

            response = client.post(
                "/api/v1/ocr",
                json={
                    "document_id": "doc-123",
                    "document_base64": "SGVsbG8gV29ybGQ=",
                    "document_type": "contract",
                },
            )
            assert response.status_code == 200
            data = response.json()
            assert data["raw_text"] == "Текст"

    def test_direct_ocr_image_success(self, client):
        """POST /api/v1/ocr/image performs direct image OCR."""
        self._setup_direct_ocr_deps()

        with patch(
            "app.presentation.api.routes.direct_ocr_routes.DirectOCRUseCase"
        ) as MockUseCase:
            instance = MockUseCase.return_value
            instance.execute = AsyncMock(return_value={"raw_text": "Текст изображения"})

            response = client.post(
                "/api/v1/ocr/image",
                json={
                    "document_id": "doc-123",
                    "document_base64": "SGVsbG8gV29ybGQ=",
                    "document_type": "contract",
                },
            )
            assert response.status_code == 200
            data = response.json()
            assert data["raw_text"] == "Текст изображения"

    def test_direct_ocr_pdf_scan_success(self, client):
        """POST /api/v1/ocr/pdf-scan performs direct PDF scan OCR."""
        self._setup_direct_ocr_deps()

        with patch(
            "app.presentation.api.routes.direct_ocr_routes.DirectOCRUseCase"
        ) as MockUseCase:
            instance = MockUseCase.return_value
            instance.execute = AsyncMock(return_value={"raw_text": "Текст PDF"})

            response = client.post(
                "/api/v1/ocr/pdf-scan",
                json={
                    "document_id": "doc-123",
                    "document_base64": "SGVsbG8gV29ybGQ=",
                    "document_type": "contract",
                },
            )
            assert response.status_code == 200
            data = response.json()
            assert data["raw_text"] == "Текст PDF"

    def test_direct_ocr_invalid_type(self, client):
        """POST /api/v1/ocr returns 400 for invalid document type."""
        mock_registry = MagicMock()
        mock_registry.is_valid.return_value = False

        def _override_registry():
            return mock_registry

        app.dependency_overrides[get_document_type_registry] = _override_registry

        response = client.post(
            "/api/v1/ocr",
            json={
                "document_id": "doc-123",
                "document_base64": "SGVsbG8gV29ybGQ=",
                "document_type": "invalid_type",
            },
        )
        assert response.status_code == 400
        assert "Invalid document_type" in response.json()["detail"]

    def test_direct_ocr_internal_error(self, client):
        """POST /api/v1/ocr returns 500 on use case failure."""
        self._setup_direct_ocr_deps()

        with patch(
            "app.presentation.api.routes.direct_ocr_routes.DirectOCRUseCase"
        ) as MockUseCase:
            instance = MockUseCase.return_value
            instance.execute = AsyncMock(side_effect=RuntimeError("n8n unreachable"))

            response = client.post(
                "/api/v1/ocr",
                json={
                    "document_id": "doc-123",
                    "document_base64": "SGVsbG8gV29ybGQ=",
                    "document_type": "contract",
                },
            )
            assert response.status_code == 500
            assert "Direct OCR processing failed" in response.json()["detail"]
            assert "n8n unreachable" not in response.text

    def test_direct_ocr_missing_document_id(self, client):
        """POST /api/v1/ocr returns 422 when document_id is missing."""
        self._setup_direct_ocr_deps()

        response = client.post(
            "/api/v1/ocr",
            json={"document_base64": "SGVsbG8gV29ybGQ="},
        )
        assert response.status_code == 422


# ──────────────────────────────────────────────────────────────────────
# Health check
# ──────────────────────────────────────────────────────────────────────

class TestHealthCheck:
    """Tests for the health check endpoint."""

    def test_health_check(self):
        """GET / returns service status."""
        client = TestClient(app, raise_server_exceptions=False)
        response = client.get("/")
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "ok"
        assert data["service"] == "OCR Service"
