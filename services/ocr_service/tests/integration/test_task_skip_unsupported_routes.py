"""Тесты callback'а POST /api/v1/tasks/skip-unsupported.

Эндпоинт вызывается из n8n, когда ``/api/v1/convert`` ответил 415: документ
оказался архивом или медиафайлом. Репозитории подменяются AsyncMock: реальная
БД не нужна.
"""

from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from main import app
from app.presentation.api.deps import (
    get_current_user,
    get_document_vector_repository,
    get_task_repository,
)

SKIP_URL = "/api/v1/tasks/skip-unsupported"
DOCUMENT_ID = "01981323-718c-7683-86fb-a347ea3cc3cf"


@pytest.fixture(autouse=True)
def _clean_overrides():
    """Сбрасывает dependency_overrides после каждого теста."""
    yield
    app.dependency_overrides.clear()


@pytest.fixture
def client():
    """TestClient с пройденной авторизацией (как n8n с Bearer-токеном)."""
    async def _override_auth():
        return {"sub": "n8n"}

    app.dependency_overrides[get_current_user] = _override_auth
    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture
def client_no_auth():
    """TestClient без override авторизации — для проверки 401."""
    return TestClient(app, raise_server_exceptions=False)


def _override_repositories(tasks: list[dict], journal_updated: bool = True) -> None:
    """Подменяет оба репозитория на моки с заданным поведением."""
    mock_tasks = AsyncMock()
    mock_tasks.skip_processing_tasks = AsyncMock(return_value=tasks)
    mock_journal = AsyncMock()
    mock_journal.mark_skipped = AsyncMock(return_value=journal_updated)

    async def _task_provider():
        return mock_tasks

    async def _journal_provider():
        return mock_journal

    app.dependency_overrides[get_task_repository] = _task_provider
    app.dependency_overrides[get_document_vector_repository] = _journal_provider


class TestSkipUnsupportedRoutes:
    """Тесты POST /api/v1/tasks/skip-unsupported."""

    def test_skips_task_and_reports_journal(self, client):
        """Задача снята, документ помечен пропущенным — 200 и счётчик."""
        task_id = uuid4()
        _override_repositories([
            {"task_id": task_id, "document_id": DOCUMENT_ID, "call_type": "fill_rag_generic_document"}
        ])

        response = client.post(SKIP_URL, json={})

        assert response.status_code == 200
        data = response.json()
        assert data["skipped_count"] == 1
        assert data["tasks"][0]["task_id"] == str(task_id)
        assert data["tasks"][0]["document_id"] == DOCUMENT_ID
        assert data["tasks"][0]["journal_skipped"] is True

    def test_empty_processing_is_idempotent(self, client):
        """Пустой processing — 200 и skipped_count=0, без ошибок."""
        _override_repositories([])

        response = client.post(SKIP_URL, json={})

        assert response.status_code == 200
        assert response.json() == {"skipped_count": 0, "tasks": []}

    def test_reports_missing_journal_row(self, client):
        """Если строки журнала нет, эндпоинт это не скрывает."""
        _override_repositories(
            [{"task_id": uuid4(), "document_id": DOCUMENT_ID, "call_type": "ocr"}],
            journal_updated=False,
        )

        response = client.post(SKIP_URL, json={})

        assert response.status_code == 200
        assert response.json()["tasks"][0]["journal_skipped"] is False

    def test_point_mode_passes_task_id(self, client):
        """Точечный режим принимает task_id из тела."""
        task_id = uuid4()
        _override_repositories([])

        response = client.post(SKIP_URL, json={"task_id": str(task_id)})

        assert response.status_code == 200

    def test_requires_auth(self, client_no_auth):
        """Без токена эндпоинт недоступен."""
        response = client_no_auth.post(SKIP_URL, json={})
        assert response.status_code == 401
