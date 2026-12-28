"""Тесты fail-callback'а POST /api/v1/tasks/fail-processing.

Эндпоинт вызывается из n8n при падении workflow и снимает задачи из
processing. Репозиторий подменяется AsyncMock: реальная БД не нужна.
"""

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from main import app
from app.core.config import settings
from app.presentation.api.deps import get_current_user, get_task_repository

FAIL_URL = "/api/v1/tasks/fail-processing"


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


def _override_repo(mock_repo: AsyncMock) -> None:
    """Подменяет репозиторий задач на переданный мок."""
    async def _provider():
        return mock_repo

    app.dependency_overrides[get_task_repository] = _provider


def _repo_returning(tasks: list[dict]) -> AsyncMock:
    """Мок репозитория, возвращающий заданный список снятых задач."""
    mock_repo = AsyncMock()
    mock_repo.fail_processing_tasks = AsyncMock(return_value=tasks)
    return mock_repo


class TestFailProcessingRoutes:
    """Тесты POST /api/v1/tasks/fail-processing."""

    def test_schedules_retry_when_attempts_left(self, client):
        """Малая попытка → error, next_retry_at выставлен, permanent=false."""
        task_id = uuid4()
        next_retry_at = datetime(2025, 1, 15, 12, 2, 0, tzinfo=timezone.utc)
        _override_repo(_repo_returning([
            {
                "task_id": task_id,
                "retry_count": 1,
                "permanent": False,
                "next_retry_at": next_retry_at,
            }
        ]))

        response = client.post(
            FAIL_URL,
            json={
                "workflow_name": "OCR Workflow",
                "execution_id": "exec-42",
                "failed_node": "OCR node",
                "reason": "timeout",
            },
        )

        assert response.status_code == 200
        data = response.json()
        assert data["failed_count"] == 1
        assert len(data["tasks"]) == 1
        task = data["tasks"][0]
        assert task["task_id"] == str(task_id)
        assert task["retry_count"] == 1
        assert task["permanent"] is False
        # datetime сверяется значением, а не строкой: сериализация UTC
        # допускает и «Z», и «+00:00».
        assert datetime.fromisoformat(
            task["next_retry_at"].replace("Z", "+00:00")
        ) == next_retry_at

    def test_permanent_when_attempts_exhausted(self, client):
        """Попытки исчерпаны → error, next_retry_at=NULL, permanent=true."""
        task_id = uuid4()
        _override_repo(_repo_returning([
            {
                "task_id": task_id,
                "retry_count": 3,
                "permanent": True,
                "next_retry_at": None,
            }
        ]))

        response = client.post(FAIL_URL, json={"workflow_name": "OCR Workflow"})

        assert response.status_code == 200
        data = response.json()
        assert data["failed_count"] == 1
        assert data["tasks"][0]["permanent"] is True
        assert data["tasks"][0]["next_retry_at"] is None

    def test_empty_processing_returns_200_and_zero(self, client):
        """Пустой processing — 200, failed_count=0, без падения (идемпотентность)."""
        _override_repo(_repo_returning([]))

        response = client.post(FAIL_URL, json={})

        assert response.status_code == 200
        assert response.json() == {"failed_count": 0, "tasks": []}

    def test_no_body_is_accepted(self, client):
        """Отсутствие тела не мешает снять задачу (n8n может не прислать поля)."""
        task_id = uuid4()
        _override_repo(_repo_returning([
            {
                "task_id": task_id,
                "retry_count": 1,
                "permanent": False,
                "next_retry_at": datetime.now(timezone.utc) + timedelta(seconds=120),
            }
        ]))

        response = client.post(FAIL_URL)

        assert response.status_code == 200
        assert response.json()["failed_count"] == 1

    def test_only_repository_result_is_reported(self, client):
        """В ответ попадают только задачи, снятые репозиторием.

        Задачи в других состояниях репозиторий не возвращает, поэтому
        эндпоинт не может их «придумать».
        """
        reported_id = uuid4()
        _override_repo(_repo_returning([
            {
                "task_id": reported_id,
                "retry_count": 2,
                "permanent": False,
                "next_retry_at": datetime(2025, 1, 15, 12, 2, 0, tzinfo=timezone.utc),
            }
        ]))

        response = client.post(FAIL_URL, json={})

        assert response.status_code == 200
        data = response.json()
        assert [task["task_id"] for task in data["tasks"]] == [str(reported_id)]
        assert data["failed_count"] == len(data["tasks"])

    def test_passes_configured_attempt_ladder(self, client, monkeypatch):
        """В репозиторий уходят порог и задержка из настроек."""
        monkeypatch.setattr(settings, "task_fail_max_attempts", 5)
        monkeypatch.setattr(settings, "task_fail_retry_delay_sec", 90)
        mock_repo = _repo_returning([])
        _override_repo(mock_repo)

        response = client.post(FAIL_URL, json={})

        assert response.status_code == 200
        assert mock_repo.fail_processing_tasks.await_args.kwargs == {
            "max_attempts": 5,
            "retry_delay_sec": 90,
            "task_id": None,
        }

    def test_task_id_processes_only_given_task(self, client):
        """С task_id снимается только указанная задача, остальные не тронуты."""
        target_id = uuid4()
        untouched_id = uuid4()
        mock_repo = _repo_returning([
            {
                "task_id": target_id,
                "retry_count": 1,
                "permanent": False,
                "next_retry_at": datetime(2025, 1, 15, 12, 2, 0, tzinfo=timezone.utc),
            }
        ])
        _override_repo(mock_repo)

        response = client.post(
            FAIL_URL,
            json={"task_id": str(target_id), "workflow_name": "OCR Workflow"},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["failed_count"] == 1
        assert [task["task_id"] for task in data["tasks"]] == [str(target_id)]
        # Точечный режим доходит до репозитория и не затрагивает другие задачи.
        assert mock_repo.fail_processing_tasks.await_args.kwargs["task_id"] == target_id
        assert str(untouched_id) not in response.text

    def test_unknown_task_id_returns_zero(self, client):
        """Неизвестный task_id (или задача не в processing) → 200, failed_count=0."""
        mock_repo = _repo_returning([])
        _override_repo(mock_repo)
        unknown_id = uuid4()

        response = client.post(FAIL_URL, json={"task_id": str(unknown_id)})

        assert response.status_code == 200
        assert response.json() == {"failed_count": 0, "tasks": []}
        assert mock_repo.fail_processing_tasks.await_args.kwargs["task_id"] == unknown_id

    def test_malformed_task_id_returns_422(self, client):
        """Не-UUID task_id отклоняется схемой — задача при этом не меняется."""
        mock_repo = _repo_returning([])
        _override_repo(mock_repo)

        response = client.post(FAIL_URL, json={"task_id": "not-a-uuid"})

        assert response.status_code == 422
        mock_repo.fail_processing_tasks.assert_not_awaited()

    def test_requires_auth(self, client_no_auth):
        """POST /api/v1/tasks/fail-processing без токена возвращает 401."""
        response = client_no_auth.post(FAIL_URL, json={})

        assert response.status_code == 401

    def test_fail_reason_not_logged(self, client, caplog):
        """reason не попадает в логи; workflow_name/execution_id/failed_node — да."""
        _override_repo(_repo_returning([]))
        secret_reason = "secret-document-fragment-10.0.0.5"

        with caplog.at_level("INFO"):
            response = client.post(
                FAIL_URL,
                json={
                    "workflow_name": "OCR Workflow",
                    "execution_id": "exec-42",
                    "failed_node": "OCR node",
                    "reason": secret_reason,
                },
            )

        assert response.status_code == 200
        assert secret_reason not in caplog.text
        assert "OCR Workflow" in caplog.text
        assert "exec-42" in caplog.text
        assert "OCR node" in caplog.text

    def test_logs_warning_per_failed_task(self, client, caplog):
        """По каждой снятой задаче пишется warning с task_id/retry_count/permanent."""
        task_id = uuid4()
        _override_repo(_repo_returning([
            {
                "task_id": task_id,
                "retry_count": 3,
                "permanent": True,
                "next_retry_at": None,
            }
        ]))

        with caplog.at_level("WARNING"):
            response = client.post(FAIL_URL, json={})

        assert response.status_code == 200
        assert str(task_id) in caplog.text
        assert "permanent=True" in caplog.text
